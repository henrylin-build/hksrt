//! Dual-mode backend launcher, unified Application Support paths,
//! process-group teardown, HTTP health probe, and backend log tailing.

use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
#[cfg(unix)]
use std::os::unix::process::CommandExt;

/// Unified macOS Application Support & Downloads paths aligned with PR #7 integration plan §3.3.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AppPaths {
    pub app_support_dir: PathBuf,
    pub data_dir: PathBuf,
    pub models_dir: PathBuf,
    pub logs_dir: PathBuf,
    pub backend_log: PathBuf,
    pub downloads_dir: PathBuf,
}

impl AppPaths {
    pub fn from_home(home: &Path) -> Self {
        let app_support_dir = home
            .join("Library")
            .join("Application Support")
            .join("HKSRT");
        let data_dir = app_support_dir.join("data");
        let models_dir = app_support_dir.join("models");
        let logs_dir = app_support_dir.join("logs");
        let backend_log = logs_dir.join("backend.log");
        let downloads_dir = home.join("Downloads");

        Self {
            app_support_dir,
            data_dir,
            models_dir,
            logs_dir,
            backend_log,
            downloads_dir,
        }
    }

    pub fn from_env() -> Result<Self, String> {
        let home = std::env::var_os("HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .ok_or_else(|| "HOME environment variable is not set".to_string())?;
        Ok(Self::from_home(&home))
    }

    pub fn ensure_dirs(&self) -> io::Result<()> {
        fs::create_dir_all(&self.data_dir)?;
        fs::create_dir_all(&self.models_dir)?;
        fs::create_dir_all(&self.logs_dir)?;
        Ok(())
    }
}

/// Resolved backend execution target: packaged PyInstaller `--onedir` sidecar (priority)
/// or local development `.venv` Python fallback (`tauri:dev`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LaunchTarget {
    PackagedSidecar {
        executable: PathBuf,
        working_dir: PathBuf,
    },
    DevPython {
        python: PathBuf,
        repo_root: PathBuf,
    },
}

impl LaunchTarget {
    pub fn mode_name(&self) -> &'static str {
        match self {
            LaunchTarget::PackagedSidecar { .. } => "packaged",
            LaunchTarget::DevPython { .. } => "dev",
        }
    }

    pub fn display_executable(&self) -> String {
        match self {
            LaunchTarget::PackagedSidecar { executable, .. } => executable.display().to_string(),
            LaunchTarget::DevPython { python, .. } => python.display().to_string(),
        }
    }
}

/// Allocate an ephemeral free localhost TCP port by binding `127.0.0.1:0`.
pub fn allocate_free_port() -> io::Result<u16> {
    let listener = TcpListener::bind(("127.0.0.1", 0))?;
    Ok(listener.local_addr()?.port())
}

fn is_executable_file(path: &Path) -> bool {
    let Ok(meta) = fs::metadata(path) else {
        return false;
    };
    if !meta.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        meta.permissions().mode() & 0o111 != 0
    }
    #[cfg(not(unix))]
    {
        true
    }
}

fn find_repo_root_from(start: &Path) -> Option<PathBuf> {
    let mut current = if start.is_file() {
        start.parent()?.to_path_buf()
    } else {
        start.to_path_buf()
    };

    for _ in 0..8 {
        if current.join("backend").join("main.py").is_file() {
            return Some(current);
        }
        if !current.pop() {
            break;
        }
    }
    None
}

/// Pure, testable backend target resolution.
///
/// Resolution priority:
/// 1. Packaged sidecar at `<resource_dir>/hksrt-backend/HKSRT` or
///    `<App>/Contents/Resources/hksrt-backend/HKSRT` derived from `current_exe`.
/// 2. Dev mode fallback: locate repo root containing `backend/main.py` and prefer
///    `<repo_root>/.venv/bin/python` (or `python3`).
pub fn resolve_launch_target(
    resource_dir: Option<&Path>,
    current_exe: Option<&Path>,
    dev_search_roots: &[PathBuf],
) -> Result<LaunchTarget, String> {
    let mut sidecar_candidates: Vec<PathBuf> = Vec::new();
    if let Some(res_dir) = resource_dir {
        sidecar_candidates.push(res_dir.join("hksrt-backend").join("HKSRT"));
    }
    if let Some(exe) = current_exe {
        if let Some(contents_dir) = exe.parent().and_then(|p| p.parent()) {
            let candidate = contents_dir
                .join("Resources")
                .join("hksrt-backend")
                .join("HKSRT");
            if !sidecar_candidates.contains(&candidate) {
                sidecar_candidates.push(candidate);
            }
        }
    }

    for candidate in &sidecar_candidates {
        if is_executable_file(candidate) {
            let working_dir = candidate
                .parent()
                .map(Path::to_path_buf)
                .unwrap_or_else(|| PathBuf::from("."));
            return Ok(LaunchTarget::PackagedSidecar {
                executable: candidate.clone(),
                working_dir,
            });
        }
    }

    for root in dev_search_roots {
        if let Some(repo_root) = find_repo_root_from(root) {
            let venv_python = repo_root.join(".venv").join("bin").join("python");
            let venv_python3 = repo_root.join(".venv").join("bin").join("python3");
            let python = if is_executable_file(&venv_python) {
                venv_python
            } else if is_executable_file(&venv_python3) {
                venv_python3
            } else {
                PathBuf::from("python3")
            };
            return Ok(LaunchTarget::DevPython { python, repo_root });
        }
    }

    let checked_sidecars = if sidecar_candidates.is_empty() {
        "(none)".to_string()
    } else {
        sidecar_candidates
            .iter()
            .map(|p| p.display().to_string())
            .collect::<Vec<_>>()
            .join(", ")
    };

    Err(format!(
        "Unable to locate packaged sidecar ({checked_sidecars}) or development backend/main.py"
    ))
}

/// Runtime wrapper for `resolve_launch_target` using current process metadata and optional override.
pub fn resolve_launch_target_runtime(resource_dir: Option<&Path>) -> Result<LaunchTarget, String> {
    if let Some(override_bin) = std::env::var_os("HKSRT_SIDECAR_BIN").filter(|v| !v.is_empty()) {
        let executable = PathBuf::from(override_bin);
        if is_executable_file(&executable) {
            let working_dir = executable
                .parent()
                .map(Path::to_path_buf)
                .unwrap_or_else(|| PathBuf::from("."));
            return Ok(LaunchTarget::PackagedSidecar {
                executable,
                working_dir,
            });
        }
    }

    let current_exe = std::env::current_exe().ok();
    let mut dev_search_roots: Vec<PathBuf> = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        dev_search_roots.push(cwd);
    }
    if let Some(exe) = &current_exe {
        if let Some(parent) = exe.parent() {
            dev_search_roots.push(parent.to_path_buf());
        }
    }
    if let Some(manifest_parent) = Path::new(env!("CARGO_MANIFEST_DIR")).parent() {
        dev_search_roots.push(manifest_parent.to_path_buf());
    }

    resolve_launch_target(resource_dir, current_exe.as_deref(), &dev_search_roots)
}

/// Build the backend `Command` with strict Gate 1 isolation for packaged sidecar mode.
pub fn build_backend_command(target: &LaunchTarget, port: u16, paths: &AppPaths) -> Command {
    let has_data_override = std::env::var_os("HKSRT_DATA_DIR")
        .filter(|v| !v.is_empty())
        .is_some();
    let has_hf_override = std::env::var_os("HF_HOME")
        .filter(|v| !v.is_empty())
        .is_some()
        || std::env::var_os("HF_HUB_CACHE")
            .filter(|v| !v.is_empty())
            .is_some();
    build_backend_command_with_overrides(target, port, paths, has_data_override, has_hf_override)
}

/// Pure, testable helper for `build_backend_command` with explicit env override flags.
pub fn build_backend_command_with_overrides(
    target: &LaunchTarget,
    port: u16,
    paths: &AppPaths,
    has_data_override: bool,
    has_hf_override: bool,
) -> Command {
    let port_str = port.to_string();
    let mut cmd = match target {
        LaunchTarget::PackagedSidecar {
            executable,
            working_dir,
        } => {
            let mut c = Command::new(executable);
            c.args(["--host", "127.0.0.1", "--port", &port_str, "--no-browser"]);
            c.current_dir(working_dir);
            // Gate 1 isolation: NEVER inject /opt/homebrew/bin or host HKSRT_FFMPEG_BIN.
            c.env_remove("HKSRT_FFMPEG_BIN");
            c.env_remove("HKSRT_FFPROBE_BIN");
            c
        }
        LaunchTarget::DevPython { python, repo_root } => {
            let mut c = Command::new(python);
            c.args([
                "-m",
                "uvicorn",
                "backend.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                &port_str,
            ]);
            c.current_dir(repo_root);
            c
        }
    };

    // Unified paths per PR #7 integration plan §3.3 (preserving explicit HKSRT_DATA_DIR / HF_HOME / HF_HUB_CACHE overrides).
    if !has_data_override {
        cmd.env("HKSRT_DATA_DIR", &paths.data_dir);
    }
    if !has_hf_override {
        cmd.env("HF_HOME", &paths.models_dir);
    }

    cmd.env("PYTHONUNBUFFERED", "1");
    cmd.env("HKSRT_LOG_STDERR_ONLY", "1");
    cmd
}

/// Managed backend process running in its own Unix session/process group (`setsid`).
pub struct BackendProcess {
    child: Child,
    pub port: u16,
    pub mode: &'static str,
}

impl BackendProcess {
    pub fn spawn(target: &LaunchTarget, port: u16, paths: &AppPaths) -> io::Result<Self> {
        paths.ensure_dirs()?;

        let mut log_file = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(&paths.backend_log)?;

        let epoch_secs = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let _ = writeln!(
            log_file,
            "=== HKSRT Desktop Backend Launch (epoch={epoch_secs}, mode={}, port={port}) ===",
            target.mode_name()
        );
        let _ = writeln!(log_file, "executable={}", target.display_executable());
        let _ = writeln!(log_file, "HKSRT_DATA_DIR={}", paths.data_dir.display());
        let _ = writeln!(log_file, "HF_HOME={}", paths.models_dir.display());
        let _ = log_file.flush();

        let stdout_log = log_file.try_clone()?;
        let stderr_log = log_file;

        let mut cmd = build_backend_command(target, port, paths);
        cmd.stdin(Stdio::null())
            .stdout(Stdio::from(stdout_log))
            .stderr(Stdio::from(stderr_log));

        #[cfg(unix)]
        {
            // Spawn in a new session so child PID == PGID; killing `-pid` reaps python + ffmpeg.
            // SAFETY: `libc::setsid` is async-signal-safe per POSIX.1-2008.
            unsafe {
                cmd.pre_exec(|| {
                    if libc::setsid() == -1 {
                        return Err(io::Error::last_os_error());
                    }
                    Ok(())
                });
            }
        }

        let child = cmd.spawn()?;
        Ok(Self {
            child,
            port,
            mode: target.mode_name(),
        })
    }

    pub fn try_wait(&mut self) -> io::Result<Option<ExitStatus>> {
        self.child.try_wait()
    }

    pub fn shutdown(&mut self, grace_timeout: Duration) {
        terminate_process_group(&mut self.child, grace_timeout);
    }
}

impl Drop for BackendProcess {
    fn drop(&mut self) {
        self.shutdown(Duration::from_secs(3));
    }
}

/// Terminate the backend and every child in its process group (`-pid`):
/// `SIGTERM` → wait up to `grace_timeout` (3s) → `SIGKILL` to `-pid`.
pub fn terminate_process_group(child: &mut Child, grace_timeout: Duration) {
    #[cfg(unix)]
    {
        let pgid = child.id() as libc::pid_t;
        let already_exited = matches!(child.try_wait(), Ok(Some(_)));

        if pgid > 0 {
            if !already_exited {
                // SAFETY: sending SIGTERM to the isolated session process group `-pgid`.
                unsafe {
                    libc::kill(-pgid, libc::SIGTERM);
                }
                let deadline = Instant::now() + grace_timeout;
                loop {
                    match child.try_wait() {
                        Ok(Some(_)) => break,
                        Ok(None) => {
                            if Instant::now() >= deadline {
                                break;
                            }
                            std::thread::sleep(Duration::from_millis(50));
                        }
                        Err(_) => break,
                    }
                }
            }

            let still_running = !matches!(child.try_wait(), Ok(Some(_)));
            // Also sweep any lingering grandchildren (e.g., ffmpeg burn-in) in the process group.
            // SAFETY: signal 0 only checks if any process remains in group `-pgid`.
            let group_alive = unsafe { libc::kill(-pgid, 0) } == 0;
            if still_running || group_alive {
                // SAFETY: force-terminate remaining members of the isolated process group.
                unsafe {
                    libc::kill(-pgid, libc::SIGKILL);
                }
                let _ = child.wait();
            }
        } else if !already_exited {
            let _ = child.kill();
            let _ = child.wait();
        }
    }

    #[cfg(not(unix))]
    {
        let _ = grace_timeout;
        if !matches!(child.try_wait(), Ok(Some(_))) {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

/// Check whether a raw HTTP response buffer starts with an HTTP 200 status line.
pub fn is_http_200_response(bytes: &[u8]) -> bool {
    if bytes.is_empty() {
        return false;
    }
    let head = String::from_utf8_lossy(bytes);
    let status_line = head.lines().next().unwrap_or("");
    status_line.starts_with("HTTP/1.1 200") || status_line.starts_with("HTTP/1.0 200")
}

/// Perform a single lightweight HTTP/1.1 `GET /api/health` check against `127.0.0.1:<port>`.
pub fn check_health_once(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(300)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));

    let request =
        format!("GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }

    let mut buf = [0u8; 256];
    let Ok(n) = stream.read(&mut buf) else {
        return false;
    };
    is_http_200_response(&buf[..n])
}

/// Read the last `max_lines` lines from a backend log file (UTF-8 lossy safe).
pub fn read_log_tail(path: &Path, max_lines: usize) -> String {
    if max_lines == 0 {
        return String::new();
    }
    let Ok(bytes) = fs::read(path) else {
        return String::new();
    };
    let text = String::from_utf8_lossy(&bytes);
    let lines: Vec<&str> = text.lines().collect();
    let start = lines.len().saturating_sub(max_lines);
    lines[start..].join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsStr;
    use std::sync::atomic::{AtomicU64, Ordering};

    static TEST_COUNTER: AtomicU64 = AtomicU64::new(0);

    fn temp_test_dir(prefix: &str) -> PathBuf {
        let id = TEST_COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "hksrt_backend_test_{prefix}_{}_{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("create temp test dir");
        dir
    }

    fn make_executable(path: &Path) {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).expect("create parent dirs");
        }
        fs::write(path, b"#!/bin/sh\nexit 0\n").expect("write dummy executable");
        #[cfg(unix)]
        {
            let mut perms = fs::metadata(path).expect("metadata").permissions();
            perms.set_mode(0o755);
            fs::set_permissions(path, perms).expect("chmod +x");
        }
    }

    #[test]
    fn allocates_usable_ephemeral_free_port() {
        let port = allocate_free_port().expect("allocate free port");
        assert!(port > 0, "ephemeral port must be non-zero");

        let listener = TcpListener::bind(("127.0.0.1", port))
            .expect("allocated port should be immediately bindable");
        assert_eq!(listener.local_addr().unwrap().port(), port);
    }

    #[test]
    fn unified_paths_match_application_support_layout() {
        let home = Path::new("/Users/example");
        let paths = AppPaths::from_home(home);
        assert_eq!(
            paths.data_dir,
            PathBuf::from("/Users/example/Library/Application Support/HKSRT/data")
        );
        assert_eq!(
            paths.models_dir,
            PathBuf::from("/Users/example/Library/Application Support/HKSRT/models")
        );
        assert_eq!(
            paths.backend_log,
            PathBuf::from("/Users/example/Library/Application Support/HKSRT/logs/backend.log")
        );
        assert_eq!(paths.downloads_dir, PathBuf::from("/Users/example/Downloads"));
    }

    #[test]
    fn read_log_tail_returns_last_30_lines() {
        let dir = temp_test_dir("log_tail");
        let log_path = dir.join("backend.log");
        let content: String = (1..=50).map(|i| format!("line-{i}\n")).collect();
        fs::write(&log_path, content).unwrap();

        let tail = read_log_tail(&log_path, 30);
        let tail_lines: Vec<&str> = tail.lines().collect();
        assert_eq!(tail_lines.len(), 30);
        assert_eq!(tail_lines.first().copied(), Some("line-21"));
        assert_eq!(tail_lines.last().copied(), Some("line-50"));

        let short_path = dir.join("short.log");
        fs::write(&short_path, "alpha\nbeta\n").unwrap();
        assert_eq!(read_log_tail(&short_path, 30), "alpha\nbeta");

        assert_eq!(read_log_tail(&dir.join("missing.log"), 30), "");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn resolve_launch_target_prefers_packaged_sidecar_over_dev_repo() {
        let dir = temp_test_dir("packaged_priority");
        let res_dir = dir.join("HKSRT.app/Contents/Resources");
        let sidecar = res_dir.join("hksrt-backend/HKSRT");
        make_executable(&sidecar);

        let dev_repo = dir.join("repo");
        fs::create_dir_all(dev_repo.join("backend")).unwrap();
        fs::write(dev_repo.join("backend/main.py"), b"").unwrap();
        make_executable(&dev_repo.join(".venv/bin/python"));

        let target = resolve_launch_target(Some(&res_dir), None, &[dev_repo]).unwrap();
        assert_eq!(
            target,
            LaunchTarget::PackagedSidecar {
                executable: sidecar.clone(),
                working_dir: sidecar.parent().unwrap().to_path_buf(),
            }
        );

        let paths = AppPaths::from_home(&dir.join("home"));
        let cmd = build_backend_command(&target, 18766, &paths);
        assert_eq!(cmd.get_program(), sidecar.as_os_str());
        let args: Vec<&OsStr> = cmd.get_args().collect();
        assert_eq!(
            args,
            vec![
                OsStr::new("--host"),
                OsStr::new("127.0.0.1"),
                OsStr::new("--port"),
                OsStr::new("18766"),
                OsStr::new("--no-browser"),
            ]
        );
        // Gate 1 check: packaged mode explicitly removes host FFmpeg env overrides and never adds PATH.
        let envs: Vec<(&OsStr, Option<&OsStr>)> = cmd.get_envs().collect();
        assert!(envs.contains(&(OsStr::new("HKSRT_FFMPEG_BIN"), None)));
        assert!(envs.contains(&(OsStr::new("HKSRT_FFPROBE_BIN"), None)));
        assert!(!envs.iter().any(|(k, _)| *k == OsStr::new("PATH")));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn resolve_launch_target_falls_back_to_dev_venv_then_python3() {
        let dir = temp_test_dir("dev_fallback");
        let repo = dir.join("workspace");
        let nested = repo.join("src-tauri");
        fs::create_dir_all(repo.join("backend")).unwrap();
        fs::create_dir_all(&nested).unwrap();
        fs::write(repo.join("backend/main.py"), b"").unwrap();

        // Without .venv, falls back to python3
        let target_py3 =
            resolve_launch_target(None, None, std::slice::from_ref(&nested)).unwrap();
        assert_eq!(
            target_py3,
            LaunchTarget::DevPython {
                python: PathBuf::from("python3"),
                repo_root: repo.clone(),
            }
        );

        // With .venv/bin/python, prefers repo venv
        let venv_py = repo.join(".venv/bin/python");
        make_executable(&venv_py);
        let target_venv = resolve_launch_target(None, None, &[nested]).unwrap();
        assert_eq!(
            target_venv,
            LaunchTarget::DevPython {
                python: venv_py.clone(),
                repo_root: repo.clone(),
            }
        );

        let paths = AppPaths::from_home(&dir.join("home"));
        let cmd = build_backend_command(&target_venv, 19001, &paths);
        assert_eq!(cmd.get_program(), venv_py.as_os_str());
        let args: Vec<&OsStr> = cmd.get_args().collect();
        assert_eq!(
            args,
            vec![
                OsStr::new("-m"),
                OsStr::new("uvicorn"),
                OsStr::new("backend.main:app"),
                OsStr::new("--host"),
                OsStr::new("127.0.0.1"),
                OsStr::new("--port"),
                OsStr::new("19001"),
            ]
        );

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn resolve_launch_target_detects_sidecar_via_app_bundle_exe_path() {
        let dir = temp_test_dir("exe_relative");
        let macos_exe = dir.join("HKSRT.app/Contents/MacOS/HKSRT");
        let sidecar = dir.join("HKSRT.app/Contents/Resources/hksrt-backend/HKSRT");
        make_executable(&macos_exe);
        make_executable(&sidecar);

        let target = resolve_launch_target(None, Some(&macos_exe), &[]).unwrap();
        assert_eq!(
            target,
            LaunchTarget::PackagedSidecar {
                executable: sidecar.clone(),
                working_dir: sidecar.parent().unwrap().to_path_buf(),
            }
        );

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn http_200_health_response_parser_validates_status_lines() {
        assert!(is_http_200_response(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{\"status\":\"ok\"}"
        ));
        assert!(is_http_200_response(b"HTTP/1.0 200 OK\r\n\r\n"));
        assert!(!is_http_200_response(b"HTTP/1.1 503 Service Unavailable\r\n\r\n"));
        assert!(!is_http_200_response(b"HTTP/1.1 500 Internal Server Error\r\n\r\n"));
        assert!(!is_http_200_response(b""));

        // If loopback TCP connections are permitted in the test environment, also test live HTTP probe.
        if let Ok(listener) = TcpListener::bind(("127.0.0.1", 0)) {
            let port = listener.local_addr().unwrap().port();
            if TcpStream::connect_timeout(
                &SocketAddr::from(([127, 0, 0, 1], port)),
                Duration::from_millis(100),
            )
            .is_ok()
            {
                let _ = listener.accept();
                let handle = std::thread::spawn(move || {
                    if let Ok((mut stream, _)) = listener.accept() {
                        let mut req = [0u8; 256];
                        let _ = stream.read(&mut req);
                        let _ = stream.write_all(
                            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}",
                        );
                    }
                    if let Ok((mut stream, _)) = listener.accept() {
                        let mut req = [0u8; 256];
                        let _ = stream.read(&mut req);
                        let _ = stream.write_all(
                            b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n",
                        );
                    }
                });
                assert!(check_health_once(port));
                assert!(!check_health_once(port));
                handle.join().unwrap();
                assert!(!check_health_once(port));
            }
        }
    }

    #[cfg(unix)]
    #[test]
    fn setsid_process_group_teardown_kills_child_and_grandchild() {
        let dir = temp_test_dir("pgroup_teardown");
        let home = dir.join("home");
        let paths = AppPaths::from_home(&home);
        let pid_file = dir.join("grandchild.pid");
        let script = dir.join("HKSRT");

        // Fake sidecar script that ignores arguments, spawns a background grandchild (`sleep 30`),
        // records the grandchild PID, and sleeps forever until killed.
        let body = format!(
            "#!/bin/sh\nsleep 30 &\necho $! > \"{}\"\nwait\n",
            pid_file.display()
        );
        fs::write(&script, body).unwrap();
        let mut perms = fs::metadata(&script).unwrap().permissions();
        perms.set_mode(0o755);
        fs::set_permissions(&script, perms).unwrap();

        let target = LaunchTarget::PackagedSidecar {
            executable: script.clone(),
            working_dir: dir.clone(),
        };
        let mut proc = BackendProcess::spawn(&target, 18777, &paths).expect("spawn fake sidecar");

        // Wait up to 2s for grandchild PID file to appear
        let deadline = Instant::now() + Duration::from_secs(2);
        let grandchild_pid: libc::pid_t = loop {
            if let Ok(raw) = fs::read_to_string(&pid_file) {
                if let Ok(pid) = raw.trim().parse::<libc::pid_t>() {
                    if pid > 0 {
                        break pid;
                    }
                }
            }
            assert!(
                Instant::now() < deadline,
                "timed out waiting for grandchild PID file"
            );
            std::thread::sleep(Duration::from_millis(25));
        };

        assert_eq!(
            unsafe { libc::kill(grandchild_pid, 0) },
            0,
            "grandchild should be alive before shutdown"
        );

        // Shut down the entire process group
        proc.shutdown(Duration::from_secs(1));

        // Wait briefly for OS reaping of grandchild
        let reap_deadline = Instant::now() + Duration::from_secs(2);
        while unsafe { libc::kill(grandchild_pid, 0) } == 0 && Instant::now() < reap_deadline {
            std::thread::sleep(Duration::from_millis(25));
        }
        assert_ne!(
            unsafe { libc::kill(grandchild_pid, 0) },
            0,
            "grandchild process must be terminated along with sidecar process group"
        );

        // Verify backend.log received the startup header
        let tail = read_log_tail(&paths.backend_log, 30);
        assert!(tail.contains("mode=packaged"));
        assert!(tail.contains("port=18777"));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn build_backend_command_respects_hf_and_data_dir_overrides() {
        let paths = AppPaths::from_home(Path::new("/Users/example"));
        let target = LaunchTarget::PackagedSidecar {
            executable: PathBuf::from("/Applications/HKSRT.app/Contents/Resources/hksrt-backend/HKSRT"),
            working_dir: PathBuf::from("/Applications/HKSRT.app/Contents/Resources/hksrt-backend"),
        };

        // No overrides: injects unified HKSRT_DATA_DIR and HF_HOME
        let cmd_default = build_backend_command_with_overrides(&target, 18766, &paths, false, false);
        let envs_default: Vec<(&OsStr, Option<&OsStr>)> = cmd_default.get_envs().collect();
        assert!(envs_default.contains(&(
            OsStr::new("HKSRT_DATA_DIR"),
            Some(paths.data_dir.as_os_str())
        )));
        assert!(envs_default.contains(&(
            OsStr::new("HF_HOME"),
            Some(paths.models_dir.as_os_str())
        )));

        // When HF_HOME or HF_HUB_CACHE (and/or HKSRT_DATA_DIR) is already set, do not override it
        let cmd_override = build_backend_command_with_overrides(&target, 18766, &paths, true, true);
        let envs_override: Vec<(&OsStr, Option<&OsStr>)> = cmd_override.get_envs().collect();
        assert!(!envs_override.iter().any(|(k, _)| *k == OsStr::new("HKSRT_DATA_DIR")));
        assert!(!envs_override.iter().any(|(k, _)| *k == OsStr::new("HF_HOME")));
    }
}
