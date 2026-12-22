//! One desktop per Windows session and data directory. This does not replace HomeLock.
use std::{
    collections::hash_map::DefaultHasher,
    hash::{Hash, Hasher},
    io,
    os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
    path::Path,
};
use tauri::Manager;
use windows_sys::Win32::{
    Foundation::{GetLastError, ERROR_ALREADY_EXISTS, WAIT_OBJECT_0},
    System::Threading::{CreateEventW, SetEvent, WaitForSingleObject, INFINITE},
};

// The auto-reset event is both the atomic claim and a pending focus request.
// A second launch can signal it even before Tauri has created the main window.
pub fn claim(data: &Path) -> io::Result<Option<OwnedHandle>> {
    let mut key = DefaultHasher::new();
    data.to_string_lossy().to_lowercase().hash(&mut key);
    let name: Vec<u16> = format!("Local\\NOVA.Desktop.{:016x}\0", key.finish())
        .encode_utf16()
        .collect();
    // SAFETY: name is NUL-terminated; each successful call owns one handle.
    let raw = unsafe { CreateEventW(std::ptr::null(), 0, 0, name.as_ptr()) };
    if raw.is_null() {
        return Err(io::Error::last_os_error());
    }
    let existing = unsafe { GetLastError() } == ERROR_ALREADY_EXISTS;
    let event = unsafe { OwnedHandle::from_raw_handle(raw) };
    if !existing {
        return Ok(Some(event));
    }
    if unsafe { SetEvent(event.as_raw_handle()) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(None)
}

pub fn listen(app: tauri::AppHandle, event: OwnedHandle) {
    std::thread::spawn(move || {
        // The process owns the event until exit. Only the main thread touches the window.
        while unsafe { WaitForSingleObject(event.as_raw_handle(), INFINITE) } == WAIT_OBJECT_0 {
            let handle = app.clone();
            if app
                .run_on_main_thread(move || {
                    if let Some(window) = handle.get_webview_window("main") {
                        if window.is_minimized().unwrap_or(false) {
                            let _ = window.unminimize();
                        }
                        let _ = window.set_focus();
                    }
                })
                .is_err()
            {
                break;
            }
        }
    });
}

#[test]
fn duplicate_before_setup_signals_once_and_exit_releases_claim() {
    let path = std::env::temp_dir().join(format!("nova-instance-{}", std::process::id()));
    let first = claim(&path).unwrap().unwrap();
    assert!(claim(&path).unwrap().is_none());
    assert!(claim(&path.join("other")).unwrap().is_some());
    assert_eq!(
        unsafe { WaitForSingleObject(first.as_raw_handle(), 0) },
        WAIT_OBJECT_0
    );
    assert_eq!(
        unsafe { WaitForSingleObject(first.as_raw_handle(), 0) },
        windows_sys::Win32::Foundation::WAIT_TIMEOUT
    );
    drop(first);
    assert!(claim(&path).unwrap().is_some());
}
