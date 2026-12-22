//! Bootstrap remains outside the slots. It never downloads or executes a pending release itself.
#![windows_subsystem = "windows"]
use std::{env, fs, os::windows::process::CommandExt, process::Command};

fn start() -> Result<(), String> {
    let mut root = env::current_exe().map_err(|e| e.to_string())?;
    root.pop();
    let version = fs::read_to_string(root.join("current")).map_err(|e| e.to_string())?;
    if version.split('.').count() != 3
        || !version
            .split('.')
            .all(|s| !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit()))
    {
        return Err("Invalid NOVA current pointer".into());
    }
    let result = Command::new(
        root.join("versions")
            .join(version)
            .join("runtime/python.exe"),
    )
    .current_dir(root)
    .creation_flags(0x08000000)
    .args(["-I", "-B", "-X", "utf8", "-m", "nova.updates", "launch"])
    .output()
    .map_err(|e| e.to_string())?;
    if !result.status.success() {
        return Err(String::from_utf8_lossy(&result.stderr).into_owned());
    }
    Ok(())
}

#[link(name = "user32")]
extern "system" {
    fn MessageBoxW(hwnd: usize, text: *const u16, title: *const u16, kind: u32) -> i32;
}
fn main() {
    if let Err(message) = start() {
        let wide = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<_>>();
        unsafe {
            MessageBoxW(0, wide(&message).as_ptr(), wide("NOVA").as_ptr(), 0x10);
        }
    }
}
