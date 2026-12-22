//! Local read-only URI scheme (`nova-font://`) serving downloaded optimized WOFF2 fonts
//! from `<data_dir>/fonts/<font_id>/<filename>.woff2` without loading them into IPC JSON.
use std::path::{Component, Path, PathBuf};

fn normalize_lexical(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for comp in path.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                if !out.pop() {
                    out.push(comp.as_os_str());
                }
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

fn is_safe_segment(seg: &str) -> bool {
    !seg.is_empty()
        && seg != "."
        && seg != ".."
        && seg
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.'))
}

pub fn response_from(fonts_root: &Path, path: &str, method: &str) -> tauri::http::Response<Vec<u8>> {
    let mut status = 404;
    let mut body = Vec::new();

    if method == "GET" {
        let trimmed = path.trim_start_matches('/');
        let mut parts = trimmed.split('/');
        if let (Some(font_id), Some(file_name), None) = (parts.next(), parts.next(), parts.next()) {
            let normalized_root = normalize_lexical(fonts_root);
            if is_safe_segment(font_id)
                && is_safe_segment(file_name)
                && file_name.ends_with(".woff2")
                && !normalized_root.is_symlink()
            {
                let candidate = normalized_root.join(font_id).join(file_name);
                if !candidate.is_symlink() {
                    if let (Ok(canon_root), Ok(canon_file)) = (
                        std::fs::canonicalize(&normalized_root),
                        std::fs::canonicalize(&candidate),
                    ) {
                        if canon_file.starts_with(&canon_root) {
                            if let Ok(bytes) = std::fs::read(&canon_file) {
                                status = 200;
                                body = bytes;
                            }
                        }
                    }
                }
            }
        }
    }

    tauri::http::Response::builder()
        .status(status)
        .header("Content-Type", if status == 200 { "font/woff2" } else { "text/plain" })
        .header("Access-Control-Allow-Origin", "*")
        .header("Cache-Control", if status == 200 { "public, max-age=31536000, immutable" } else { "no-store" })
        .header("X-Content-Type-Options", "nosniff")
        .body(body)
        .unwrap()
}

pub fn register<R: tauri::Runtime>(
    builder: tauri::Builder<R>,
    data_dir: &Path,
) -> tauri::Builder<R> {
    let fonts_root = data_dir.join("fonts");
    builder.register_uri_scheme_protocol("nova-font", move |_ctx, request| {
        response_from(&fonts_root, request.uri().path(), request.method().as_str())
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn serves_valid_woff2_only_and_blocks_traversal() {
        let dir = std::env::temp_dir().join(format!("nova_font_test_{}", std::process::id()));
        let font_dir = dir.join("plus-jakarta-sans");
        std::fs::create_dir_all(&font_dir).unwrap();
        std::fs::write(font_dir.join("ok.woff2"), b"wOF2test").unwrap();
        std::fs::write(font_dir.join("secret.txt"), b"nope").unwrap();

        let ok = response_from(&dir, "/plus-jakarta-sans/ok.woff2", "GET");
        assert_eq!(ok.status(), 200);
        assert_eq!(ok.body(), b"wOF2test");
        assert_eq!(ok.headers()["Content-Type"], "font/woff2");

        // Regression: .nova-data-dir containing relative "../data" must still serve fonts
        let nested_root = dir.join("sub").join("..").join("plus-jakarta-sans").join("..");
        let ok_rel = response_from(&nested_root, "/plus-jakarta-sans/ok.woff2", "GET");
        assert_eq!(ok_rel.status(), 200);
        assert_eq!(ok_rel.body(), b"wOF2test");

        for (p, m) in [
            ("/plus-jakarta-sans/secret.txt", "GET"),
            ("/plus-jakarta-sans/../ok.woff2", "GET"),
            ("/../etc/passwd", "GET"),
            ("/plus-jakarta-sans/ok.woff2", "POST"),
        ] {
            assert_eq!(response_from(&dir, p, m).status(), 404);
        }

        let _ = std::fs::remove_dir_all(&dir);
    }
}
