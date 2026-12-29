//! HKSRT native macOS desktop shell (Tauri v2).

pub mod backend;
pub mod downloads;

use std::fs;
use std::path::Path;
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::Serialize;
use tauri::menu::{AboutMetadataBuilder, Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::webview::{Color, DownloadEvent};
use tauri::{AppHandle, Emitter, Manager, RunEvent, State, WebviewUrl, WebviewWindowBuilder, WindowEvent};
use url::Url;

use backend::{
    allocate_free_port, check_health_once, read_log_tail, resolve_launch_target_runtime, AppPaths,
    BackendProcess,
};
use downloads::{build_toast_dispatch_js, suggested_filename, DownloadTracker};

const WINDOW_LABEL: &str = "main";
const DEFAULT_WIDTH: f64 = 1360.0;
const DEFAULT_HEIGHT: f64 = 820.0;
const MIN_WIDTH: f64 = 960.0;
const MIN_HEIGHT: f64 = 640.0;
const HEALTH_POLL_INTERVAL: Duration = Duration::from_millis(200);
const HEALTH_POLL_TIMEOUT: Duration = Duration::from_secs(45);
const SHUTDOWN_GRACE_TIMEOUT: Duration = Duration::from_secs(3);
const DIAGNOSTIC_LOG_TAIL_LINES: usize = 30;

const MENU_QUIT_APP: &str = "quit-app";
const MENU_REVEAL_BACKEND_LOG: &str = "reveal-backend-log";
const MENU_OPEN_DOWNLOADS: &str = "open-downloads";
const MENU_RELOAD_WINDOW: &str = "reload-window";

#[derive(Debug, Clone, Serialize)]
pub struct StartupStatusPayload {
    pub state: String,
    pub mode: String,
    pub port: Option<u16>,
    pub url: Option<String>,
    pub message: Option<String>,
    pub error: Option<String>,
    pub log_path: String,
    pub log_tail: String,
}

impl StartupStatusPayload {
    fn starting(log_path: &Path, mode: &str, port: Option<u16>, message: &str) -> Self {
        Self {
            state: "starting".to_string(),
            mode: mode.to_string(),
            port,
            url: None,
            message: Some(message.to_string()),
            error: None,
            log_path: log_path.display().to_string(),
            log_tail: String::new(),
        }
    }

    fn ready(log_path: &Path, mode: &str, port: u16, url: String) -> Self {
        Self {
            state: "ready".to_string(),
            mode: mode.to_string(),
            port: Some(port),
            url: Some(url),
            message: Some("本機後端引擎已就緒".to_string()),
            error: None,
            log_path: log_path.display().to_string(),
            log_tail: String::new(),
        }
    }

    fn failed(log_path: &Path, mode: &str, error: String) -> Self {
        Self {
            state: "failed".to_string(),
            mode: mode.to_string(),
            port: None,
            url: None,
            message: None,
            error: Some(error),
            log_path: log_path.display().to_string(),
            log_tail: read_log_tail(log_path, DIAGNOSTIC_LOG_TAIL_LINES),
        }
    }
}

pub struct AppState {
    pub paths: AppPaths,
    pub backend: Arc<Mutex<Option<(u64, BackendProcess)>>>,
    pub status: Arc<Mutex<StartupStatusPayload>>,
    pub generation: Arc<AtomicU64>,
}

impl AppState {
    fn new(paths: AppPaths) -> Self {
        let initial = StartupStatusPayload::starting(
            &paths.backend_log,
            "unknown",
            None,
            "正在啟動本機後端引擎…",
        );
        Self {
            paths,
            backend: Arc::new(Mutex::new(None)),
            status: Arc::new(Mutex::new(initial)),
            generation: Arc::new(AtomicU64::new(0)),
        }
    }

    fn is_current_generation(&self, gen_id: u64) -> bool {
        self.generation.load(Ordering::SeqCst) == gen_id
    }

    fn set_status_if_generation(&self, gen_id: u64, next: StartupStatusPayload) -> bool {
        let mut guard = self.status.lock().unwrap_or_else(|e| e.into_inner());
        if !self.is_current_generation(gen_id) {
            return false;
        }
        *guard = next;
        true
    }

    fn get_status(&self) -> StartupStatusPayload {
        self.status
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
    }

    fn shutdown_backend(&self) {
        let taken = {
            let mut guard = self.backend.lock().unwrap_or_else(|e| e.into_inner());
            guard.take()
        };
        if let Some((_, mut process)) = taken {
            process.shutdown(SHUTDOWN_GRACE_TIMEOUT);
        }
    }

    fn shutdown_backend_older_than(&self, gen_id: u64) {
        let mut guard = self.backend.lock().unwrap_or_else(|e| e.into_inner());
        let should_take = guard.as_ref().is_some_and(|(g, _)| *g < gen_id);
        if should_take {
            if let Some((_, mut process)) = guard.take() {
                drop(guard);
                process.shutdown(SHUTDOWN_GRACE_TIMEOUT);
            }
        }
    }

    fn shutdown_backend_if_generation(&self, gen_id: u64) {
        let mut guard = self.backend.lock().unwrap_or_else(|e| e.into_inner());
        if !self.is_current_generation(gen_id) {
            return;
        }
        let matches_gen = guard.as_ref().is_some_and(|(g, _)| *g == gen_id);
        if matches_gen {
            if let Some((_, mut process)) = guard.take() {
                drop(guard);
                process.shutdown(SHUTDOWN_GRACE_TIMEOUT);
            }
        }
    }
}

fn reveal_path_in_finder(target_file: &Path, fallback_dir: &Path) -> Result<(), String> {
    let _ = fs::create_dir_all(fallback_dir);
    let mut cmd = Command::new("open");
    if target_file.exists() {
        cmd.arg("-R").arg(target_file);
    } else {
        cmd.arg(fallback_dir);
    }
    cmd.spawn()
        .map(|_| ())
        .map_err(|e| format!("Failed to reveal in Finder: {e}"))
}

fn open_folder_in_finder(dir: &Path) -> Result<(), String> {
    let _ = fs::create_dir_all(dir);
    Command::new("open")
        .arg(dir)
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("Failed to open folder in Finder: {e}"))
}

fn shutdown_backend_for_app(app: &AppHandle) {
    if let Some(state) = app.try_state::<AppState>() {
        state.shutdown_backend();
    }
}

fn emit_startup_status_if_current(
    app: &AppHandle,
    state: &AppState,
    gen_id: u64,
    payload: StartupStatusPayload,
) -> bool {
    if state.set_status_if_generation(gen_id, payload.clone()) {
        let _ = app.emit("backend-status", &payload);
        true
    } else {
        false
    }
}

fn emit_startup_failure_if_current(
    app: &AppHandle,
    state: &AppState,
    gen_id: u64,
    mode: &str,
    error: String,
) {
    let payload = StartupStatusPayload::failed(&state.paths.backend_log, mode, error);
    if state.set_status_if_generation(gen_id, payload.clone()) {
        let _ = app.emit("backend-error", &payload);
    }
}

fn start_backend_async(app: AppHandle) {
    let state = app.state::<AppState>();
    let gen_id = state.generation.fetch_add(1, Ordering::SeqCst) + 1;
    state.shutdown_backend_older_than(gen_id);

    let starting = StartupStatusPayload::starting(
        &state.paths.backend_log,
        "unknown",
        None,
        "正在偵測本機後端引擎…",
    );
    let _ = emit_startup_status_if_current(&app, &state, gen_id, starting);

    let resource_dir = app.path().resource_dir().ok();
    let app_handle = app.clone();

    std::thread::spawn(move || {
        let state = app_handle.state::<AppState>();
        if !state.is_current_generation(gen_id) {
            return;
        }

        let target = match resolve_launch_target_runtime(resource_dir.as_deref()) {
            Ok(t) => t,
            Err(err) => {
                emit_startup_failure_if_current(&app_handle, &state, gen_id, "unknown", err);
                return;
            }
        };
        let mode = target.mode_name();

        let port = match allocate_free_port() {
            Ok(p) => p,
            Err(err) => {
                emit_startup_failure_if_current(
                    &app_handle,
                    &state,
                    gen_id,
                    mode,
                    format!("無法分配本機通訊埠 (127.0.0.1:0): {err}"),
                );
                return;
            }
        };

        let launching = StartupStatusPayload::starting(
            &state.paths.backend_log,
            mode,
            Some(port),
            &format!("正在啟動本機引擎並等待 /api/health (port {port})…"),
        );
        if !emit_startup_status_if_current(&app_handle, &state, gen_id, launching) {
            return;
        }

        let mut process = match BackendProcess::spawn(&target, port, &state.paths) {
            Ok(proc) => proc,
            Err(err) => {
                emit_startup_failure_if_current(
                    &app_handle,
                    &state,
                    gen_id,
                    mode,
                    format!("無法啟動後端進程 ({}): {err}", target.display_executable()),
                );
                return;
            }
        };

        {
            let mut guard = state.backend.lock().unwrap_or_else(|e| e.into_inner());
            if !state.is_current_generation(gen_id) {
                drop(guard);
                process.shutdown(SHUTDOWN_GRACE_TIMEOUT);
                return;
            }
            *guard = Some((gen_id, process));
        }

        let deadline = Instant::now() + HEALTH_POLL_TIMEOUT;
        loop {
            if !state.is_current_generation(gen_id) {
                return;
            }

            let healthy = check_health_once(port);

            // Re-check generation immediately after blocking TCP probe so a superseded retry
            // thread can never navigate the WebView or clobber a newer generation's backend/UI.
            if !state.is_current_generation(gen_id) {
                return;
            }

            if healthy {
                let url_str = format!("http://127.0.0.1:{port}/");
                let ready = StartupStatusPayload::ready(
                    &state.paths.backend_log,
                    mode,
                    port,
                    url_str.clone(),
                );
                if emit_startup_status_if_current(&app_handle, &state, gen_id, ready)
                    && state.is_current_generation(gen_id)
                {
                    if let Ok(parsed_url) = Url::parse(&url_str) {
                        if let Some(window) = app_handle.get_webview_window(WINDOW_LABEL) {
                            let _ = window.navigate(parsed_url);
                        }
                    }
                }
                return;
            }

            // Detect immediate crash instead of waiting for full timeout (guarded by gen_id).
            let exited = {
                let mut guard = state.backend.lock().unwrap_or_else(|e| e.into_inner());
                if !state.is_current_generation(gen_id) {
                    return;
                }
                match guard.as_mut() {
                    Some((stored_gen, proc)) if *stored_gen == gen_id => match proc.try_wait() {
                        Ok(Some(status)) => Some(format!("後端進程意外終止 ({status})")),
                        Ok(None) => None,
                        Err(err) => Some(format!("無法查詢後端進程狀態: {err}")),
                    },
                    Some(_) => {
                        // A newer generation already owns state.backend.
                        return;
                    }
                    None => Some("後端進程已停止".to_string()),
                }
            };

            if let Some(reason) = exited {
                state.shutdown_backend_if_generation(gen_id);
                emit_startup_failure_if_current(&app_handle, &state, gen_id, mode, reason);
                return;
            }

            if Instant::now() >= deadline {
                state.shutdown_backend_if_generation(gen_id);
                emit_startup_failure_if_current(
                    &app_handle,
                    &state,
                    gen_id,
                    mode,
                    format!(
                        "等待本機後端 http://127.0.0.1:{port}/api/health 逾時（{} 秒）。",
                        HEALTH_POLL_TIMEOUT.as_secs()
                    ),
                );
                return;
            }

            std::thread::sleep(HEALTH_POLL_INTERVAL);
        }
    });
}

#[tauri::command]
fn get_startup_status(state: State<'_, AppState>) -> StartupStatusPayload {
    state.get_status()
}

#[tauri::command]
fn reveal_backend_log(state: State<'_, AppState>) -> Result<(), String> {
    reveal_path_in_finder(&state.paths.backend_log, &state.paths.logs_dir)
}

#[tauri::command]
fn open_downloads_folder(state: State<'_, AppState>) -> Result<(), String> {
    open_folder_in_finder(&state.paths.downloads_dir)
}

#[tauri::command]
fn retry_backend_start(app: AppHandle) -> Result<(), String> {
    start_backend_async(app);
    Ok(())
}

#[tauri::command]
fn quit_app(app: AppHandle) {
    shutdown_backend_for_app(&app);
    app.exit(0);
}

fn build_app_menu(app: &AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let about_meta = AboutMetadataBuilder::new()
        .name(Some("HKSRT"))
        .version(Some(env!("CARGO_PKG_VERSION")))
        .comments(Some("香港內容創作者本機字幕工作站 · Apple Silicon MLX"))
        .build();

    let app_submenu = Submenu::with_items(
        app,
        "HKSRT",
        true,
        &[
            &PredefinedMenuItem::about(app, Some("About HKSRT"), Some(about_meta))?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::hide(app, Some("Hide HKSRT"))?,
            &PredefinedMenuItem::hide_others(app, Some("Hide Others"))?,
            &PredefinedMenuItem::show_all(app, Some("Show All"))?,
            &PredefinedMenuItem::separator(app)?,
            &MenuItem::with_id(app, MENU_QUIT_APP, "Quit HKSRT", true, Some("CmdOrCtrl+Q"))?,
        ],
    )?;

    let edit_submenu = Submenu::with_items(
        app,
        "Edit",
        true,
        &[
            &PredefinedMenuItem::undo(app, Some("Undo"))?,
            &PredefinedMenuItem::redo(app, Some("Redo"))?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::cut(app, Some("Cut"))?,
            &PredefinedMenuItem::copy(app, Some("Copy"))?,
            &PredefinedMenuItem::paste(app, Some("Paste"))?,
            &PredefinedMenuItem::select_all(app, Some("Select All"))?,
        ],
    )?;

    let view_submenu = Submenu::with_items(
        app,
        "View",
        true,
        &[
            &MenuItem::with_id(
                app,
                MENU_REVEAL_BACKEND_LOG,
                "Reveal Backend Log",
                true,
                Some("CmdOrCtrl+Shift+L"),
            )?,
            &MenuItem::with_id(
                app,
                MENU_OPEN_DOWNLOADS,
                "Open Downloads Folder",
                true,
                Some("CmdOrCtrl+Shift+D"),
            )?,
            &PredefinedMenuItem::separator(app)?,
            &MenuItem::with_id(
                app,
                MENU_RELOAD_WINDOW,
                "Reload",
                true,
                Some("CmdOrCtrl+R"),
            )?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::fullscreen(app, Some("Toggle Full Screen"))?,
        ],
    )?;

    let window_submenu = Submenu::with_items(
        app,
        "Window",
        true,
        &[
            &PredefinedMenuItem::minimize(app, Some("Minimize"))?,
            &PredefinedMenuItem::zoom(app, Some("Zoom"))?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::close_window(app, Some("Close Window"))?,
        ],
    )?;

    Menu::with_items(app, &[&app_submenu, &edit_submenu, &view_submenu, &window_submenu])
}

pub fn run() {
    let paths = AppPaths::from_env().expect("failed to resolve macOS Application Support paths");
    let _ = paths.ensure_dirs();
    let downloads_dir = paths.downloads_dir.clone();
    let download_tracker = Arc::new(DownloadTracker::new());

    let app = tauri::Builder::default()
        .manage(AppState::new(paths))
        .invoke_handler(tauri::generate_handler![
            get_startup_status,
            reveal_backend_log,
            open_downloads_folder,
            retry_backend_start,
            quit_app,
        ])
        .setup(move |app| {
            let menu = build_app_menu(app.handle())?;
            app.set_menu(menu)?;

            let dl_dir = downloads_dir.clone();
            let tracker = Arc::clone(&download_tracker);

            WebviewWindowBuilder::new(app, WINDOW_LABEL, WebviewUrl::App("index.html".into()))
                .title("HKSRT · 香港字幕工作站")
                .inner_size(DEFAULT_WIDTH, DEFAULT_HEIGHT)
                .min_inner_size(MIN_WIDTH, MIN_HEIGHT)
                .resizable(true)
                .center()
                .background_color(Color(11, 13, 18, 255))
                .on_download(move |webview, event| {
                    match event {
                        DownloadEvent::Requested { url, destination } => {
                            let _ = fs::create_dir_all(&dl_dir);
                            let suggested = suggested_filename(destination, &url);
                            let resolved = tracker.begin(url.as_str(), &dl_dir, &suggested);
                            *destination = resolved;
                        }
                        DownloadEvent::Finished { url, path, success } => {
                            let saved = tracker.finish(url.as_str(), path);
                            if success {
                                if let Some(saved_path) = saved {
                                    let _ = Command::new("open")
                                        .arg("-R")
                                        .arg(&saved_path)
                                        .spawn();
                                    let name = saved_path
                                        .file_name()
                                        .and_then(|s| s.to_str())
                                        .unwrap_or("檔案");
                                    let js = build_toast_dispatch_js(
                                        &format!("已儲存至 Downloads：{name}"),
                                        "success",
                                    );
                                    let _ = webview.eval(&js);
                                } else {
                                    let js = build_toast_dispatch_js(
                                        "檔案已儲存至 Downloads",
                                        "success",
                                    );
                                    let _ = webview.eval(&js);
                                }
                            } else {
                                let js = build_toast_dispatch_js("檔案下載失敗，請再試一次", "error");
                                let _ = webview.eval(&js);
                            }
                        }
                        _ => {}
                    }
                    true
                })
                .build()?;

            start_backend_async(app.handle().clone());
            Ok(())
        })
        .on_menu_event(|app, event| {
            let id = event.id().as_ref();
            match id {
                MENU_QUIT_APP => {
                    shutdown_backend_for_app(app);
                    app.exit(0);
                }
                MENU_REVEAL_BACKEND_LOG => {
                    let state = app.state::<AppState>();
                    let _ = reveal_path_in_finder(&state.paths.backend_log, &state.paths.logs_dir);
                }
                MENU_OPEN_DOWNLOADS => {
                    let state = app.state::<AppState>();
                    let _ = open_folder_in_finder(&state.paths.downloads_dir);
                }
                MENU_RELOAD_WINDOW => {
                    if let Some(window) = app.get_webview_window(WINDOW_LABEL) {
                        let _ = window.reload();
                    }
                }
                _ => {}
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building HKSRT Tauri application");

    app.run(|app_handle, event| match event {
        RunEvent::WindowEvent {
            label,
            event: WindowEvent::CloseRequested { .. } | WindowEvent::Destroyed,
            ..
        } if label == WINDOW_LABEL => {
            shutdown_backend_for_app(app_handle);
            app_handle.exit(0);
        }
        RunEvent::ExitRequested { .. } | RunEvent::Exit => {
            shutdown_backend_for_app(app_handle);
        }
        #[cfg(target_os = "macos")]
        RunEvent::Reopen {
            has_visible_windows: false,
            ..
        } => {
            if let Some(window) = app_handle.get_webview_window(WINDOW_LABEL) {
                let _ = window.unminimize();
                let _ = window.show();
                let _ = window.set_focus();
            }
        }
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stale_generation_cannot_overwrite_status_or_shutdown_newer_generation() {
        let paths = AppPaths::from_home(Path::new("/Users/example"));
        let state = AppState::new(paths.clone());

        let gen1 = state.generation.fetch_add(1, Ordering::SeqCst) + 1;
        assert!(state.set_status_if_generation(
            gen1,
            StartupStatusPayload::starting(&paths.backend_log, "dev", Some(18001), "gen1")
        ));

        // Retry advances generation to gen2
        let gen2 = state.generation.fetch_add(1, Ordering::SeqCst) + 1;
        assert!(state.set_status_if_generation(
            gen2,
            StartupStatusPayload::starting(&paths.backend_log, "dev", Some(18002), "gen2")
        ));

        // Stale gen1 attempts to emit ready or failure -> must be rejected
        assert!(!state.set_status_if_generation(
            gen1,
            StartupStatusPayload::ready(
                &paths.backend_log,
                "dev",
                18001,
                "http://127.0.0.1:18001/".to_string()
            )
        ));
        assert!(!state.set_status_if_generation(
            gen1,
            StartupStatusPayload::failed(&paths.backend_log, "dev", "stale error".to_string())
        ));

        let current = state.get_status();
        assert_eq!(current.state, "starting");
        assert_eq!(current.port, Some(18002));
        assert_eq!(current.message.as_deref(), Some("gen2"));
    }
}
