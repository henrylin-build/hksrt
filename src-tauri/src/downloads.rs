//! Download interception helpers: collision-safe `~/Downloads/` naming,
//! pending download tracking (compensating for macOS WKWebView empty Finished paths),
//! and JSON-safe `hksrt:toast` CustomEvent JavaScript generation.

use std::collections::{HashMap, HashSet, VecDeque};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use url::Url;

/// Decode percent-encoded UTF-8 URL path segments without extra dependencies.
pub fn percent_decode_utf8(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(hi), Some(lo)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                out.push((hi << 4) | lo);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

/// Sanitize a suggested filename so it stays strictly a single safe filename inside `~/Downloads/`.
pub fn sanitize_filename(raw: &str) -> String {
    let trimmed = raw.trim();
    let leaf = trimmed
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or("")
        .trim();

    let cleaned: String = leaf
        .chars()
        .filter(|c| !c.is_control() && *c != '/' && *c != '\\' && *c != '\0')
        .collect();
    let cleaned = cleaned.trim().trim_matches('.');

    if cleaned.is_empty() {
        "hksrt-download".to_string()
    } else {
        cleaned.to_string()
    }
}

/// Extract the best filename from wry's suggested `destination` or fallback to the download `url`.
pub fn suggested_filename(destination: &Path, url: &Url) -> String {
    if let Some(name) = destination.file_name().and_then(|s| s.to_str()) {
        if !name.trim().is_empty() {
            return sanitize_filename(name);
        }
    }
    if let Some(mut segments) = url.path_segments() {
        if let Some(last) = segments.rfind(|s| !s.is_empty()) {
            return sanitize_filename(&percent_decode_utf8(last));
        }
    }
    "hksrt-download".to_string()
}

fn split_stem_and_ext(filename: &str) -> (&str, Option<&str>) {
    match filename.rfind('.') {
        Some(idx) if idx > 0 && idx + 1 < filename.len() => {
            (&filename[..idx], Some(&filename[idx + 1..]))
        }
        _ => (filename, None),
    }
}

/// Compute a collision-safe file path inside `dir`, e.g. `clip.mp4` -> `clip (1).mp4`.
pub fn unique_download_path(dir: &Path, filename: &str) -> PathBuf {
    let empty = HashSet::new();
    unique_download_path_with_reserved(dir, filename, &empty)
}

/// Compute a collision-safe file path checking both existing files on disk and in-flight downloads.
pub fn unique_download_path_with_reserved(
    dir: &Path,
    filename: &str,
    reserved: &HashSet<PathBuf>,
) -> PathBuf {
    let clean = sanitize_filename(filename);
    let candidate = dir.join(&clean);
    if !candidate.exists() && !reserved.contains(&candidate) {
        return candidate;
    }

    let (stem, ext) = split_stem_and_ext(&clean);
    for idx in 1..=10_000 {
        let next_name = match ext {
            Some(ext) => format!("{stem} ({idx}).{ext}"),
            None => format!("{stem} ({idx})"),
        };
        let next_path = dir.join(next_name);
        if !next_path.exists() && !reserved.contains(&next_path) {
            return next_path;
        }
    }

    dir.join(format!("{stem}_download"))
}

/// Tracks active downloads between `DownloadEvent::Requested` and `DownloadEvent::Finished`
/// because macOS `WKWebView` may report `path: None` on `Finished`.
#[derive(Default)]
pub struct DownloadTracker {
    inner: Mutex<DownloadTrackerInner>,
}

#[derive(Default)]
struct DownloadTrackerInner {
    pending_by_url: HashMap<String, VecDeque<PathBuf>>,
    reserved: HashSet<PathBuf>,
}

impl DownloadTracker {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn begin(&self, url: &str, downloads_dir: &Path, suggested: &str) -> PathBuf {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let dest = unique_download_path_with_reserved(downloads_dir, suggested, &guard.reserved);
        guard.reserved.insert(dest.clone());
        guard
            .pending_by_url
            .entry(url.to_string())
            .or_default()
            .push_back(dest.clone());
        dest
    }

    pub fn finish(&self, url: &str, fallback_path: Option<PathBuf>) -> Option<PathBuf> {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let tracked = guard.pending_by_url.get_mut(url).and_then(|q| q.pop_front());
        if let Some(ref p) = tracked {
            guard.reserved.remove(p);
        }
        if guard
            .pending_by_url
            .get(url)
            .is_some_and(|q| q.is_empty())
        {
            guard.pending_by_url.remove(url);
        }
        tracked.or_else(|| fallback_path.filter(|p| !p.as_os_str().is_empty()))
    }
}

/// Build properly JSON-escaped JavaScript to dispatch the `hksrt:toast` CustomEvent in the WebView.
pub fn build_toast_dispatch_js(message: &str, toast_type: &str) -> String {
    let detail_json = serde_json::to_string(&serde_json::json!({
        "message": message,
        "type": toast_type,
    }))
    .unwrap_or_else(|_| r#"{"message":"下載完成","type":"success"}"#.to_string())
    .replace('\u{2028}', "\\u2028")
    .replace('\u{2029}', "\\u2029");

    format!("window.dispatchEvent(new CustomEvent('hksrt:toast', {{ detail: {detail_json} }}));")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::sync::atomic::{AtomicU64, Ordering};

    static TEST_COUNTER: AtomicU64 = AtomicU64::new(0);

    fn temp_downloads_dir(prefix: &str) -> PathBuf {
        let id = TEST_COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "hksrt_downloads_test_{prefix}_{}_{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("create temp downloads dir");
        dir
    }

    #[test]
    fn collision_safe_filename_increments_cleanly() {
        let dir = temp_downloads_dir("collision");

        let p0 = unique_download_path(&dir, "香港字幕_口語.mp4");
        assert_eq!(p0, dir.join("香港字幕_口語.mp4"));
        fs::write(&p0, b"v0").unwrap();

        let p1 = unique_download_path(&dir, "香港字幕_口語.mp4");
        assert_eq!(p1, dir.join("香港字幕_口語 (1).mp4"));
        fs::write(&p1, b"v1").unwrap();

        let p2 = unique_download_path(&dir, "香港字幕_口語.mp4");
        assert_eq!(p2, dir.join("香港字幕_口語 (2).mp4"));

        // Extensionless file
        let e0 = unique_download_path(&dir, "README");
        assert_eq!(e0, dir.join("README"));
        fs::write(&e0, b"r0").unwrap();
        let e1 = unique_download_path(&dir, "README");
        assert_eq!(e1, dir.join("README (1)"));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn sanitize_filename_blocks_path_traversal_and_empty() {
        assert_eq!(sanitize_filename("../../etc/passwd"), "passwd");
        assert_eq!(sanitize_filename(".."), "hksrt-download");
        assert_eq!(sanitize_filename("   "), "hksrt-download");
        assert_eq!(sanitize_filename("dir/sub/hksrt_glossary.json"), "hksrt_glossary.json");
    }

    #[test]
    fn tracker_avoids_concurrent_same_name_collisions_and_recovers_macos_path() {
        let dir = temp_downloads_dir("tracker");
        let tracker = DownloadTracker::new();
        let url = "http://127.0.0.1:8766/api/glossary/export";

        let first = tracker.begin(url, &dir, "hksrt_glossary.json");
        let second = tracker.begin(url, &dir, "hksrt_glossary.json");
        assert_eq!(first, dir.join("hksrt_glossary.json"));
        assert_eq!(second, dir.join("hksrt_glossary (1).json"));

        // Simulate macOS WKWebView passing path: None in DownloadEvent::Finished
        assert_eq!(tracker.finish(url, None), Some(first));
        assert_eq!(tracker.finish(url, None), Some(second));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn toast_js_is_valid_json_escaped_for_special_chars() {
        let msg = "已儲存至 Downloads：\"quote's\" \\ newline\n</script>";
        let js = build_toast_dispatch_js(msg, "success");
        assert!(js.starts_with("window.dispatchEvent(new CustomEvent('hksrt:toast', { detail: "));
        assert!(js.ends_with(" }));"));

        let json_slice = js
            .strip_prefix("window.dispatchEvent(new CustomEvent('hksrt:toast', { detail: ")
            .unwrap()
            .strip_suffix(" }));")
            .unwrap();
        let parsed: serde_json::Value = serde_json::from_str(json_slice).expect("valid JSON");
        assert_eq!(parsed["message"], msg);
        assert_eq!(parsed["type"], "success");
    }

    #[test]
    fn suggested_filename_decodes_utf8_url_fallback() {
        let url = Url::parse("http://127.0.0.1:8766/export/%E7%B2%B5%E8%AA%9E.srt").unwrap();
        assert_eq!(suggested_filename(Path::new(""), &url), "粵語.srt");
        assert_eq!(
            suggested_filename(Path::new("/tmp/hksrt_glossary.json"), &url),
            "hksrt_glossary.json"
        );
    }
}
