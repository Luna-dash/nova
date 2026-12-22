//! In-memory documents on a separate origin; never reads filesystem paths.
use std::sync::{Mutex, atomic::{AtomicU64, Ordering}};
use tauri::{Manager, State};
#[derive(Default)]
pub struct PreviewStore { document: Mutex<Option<(u64, String)>>, next: AtomicU64 }
#[tauri::command]
pub fn publish_preview(html: Option<String>, store: State<'_, PreviewStore>) -> Result<String, String> {
    if html.as_ref().is_some_and(|s| s.len() > 16 * 1024 * 1024) { return Err("preview_too_large".into()); }
    let id = store.next.fetch_add(1, Ordering::Relaxed) + 1;
    *store.document.lock().map_err(|e| e.to_string())? = html.map(|s| (id, s));
    Ok(id.to_string())
}
pub fn response(store: &PreviewStore, path: &str, method: &str) -> tauri::http::Response<Vec<u8>> {
    let body = store.document.lock().ok().and_then(|doc| doc.as_ref().filter(|(id, _)| method == "GET" && path == format!("/{id}")).map(|(_, html)| html.as_bytes().to_vec()));
    tauri::http::Response::builder().status(if body.is_some() { 200 } else { 404 })
        .header("Content-Type", "text/html; charset=utf-8")
        .header("Cache-Control", "no-store")
        .header("X-Content-Type-Options", "nosniff")
        .header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; sandbox allow-scripts")
        .body(body.unwrap_or_default()).unwrap()
}
pub fn register<R: tauri::Runtime>(builder: tauri::Builder<R>) -> tauri::Builder<R> {
    builder.manage(PreviewStore::default()).register_uri_scheme_protocol("nova-preview", |ctx, request| {
        response(&ctx.app_handle().state::<PreviewStore>(), request.uri().path(), request.method().as_str())
    })
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_current_document_no_files_or_cache() {
        let store = PreviewStore::default();
        *store.document.lock().unwrap() = Some((3, "<h1>Test</h1>".into()));
        let ok = response(&store, "/3", "GET");
        assert_eq!(ok.status(), 200);
        assert_eq!(ok.headers()["Cache-Control"], "no-store");
        assert!(ok.headers()["Content-Security-Policy"].to_str().unwrap().contains("sandbox allow-scripts"));
        for (path, method) in [("/2", "GET"), ("/etc/passwd", "GET"), ("/3", "POST")] {
            assert_eq!(response(&store, path, method).status(), 404);
        }
        *store.document.lock().unwrap() = None;
        assert_eq!(response(&store, "/3", "GET").status(), 404);
    }
}
