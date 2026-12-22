use serde_json::{json, Value};
use std::{path::PathBuf, process::Command};

// Detect the managed layout before considering any checkout or NOVA_PYTHON.
pub fn slot() -> Option<PathBuf> {
    let dir = std::env::current_exe().ok()?.parent()?.to_path_buf();
    (dir.parent()?.file_name()? == "versions").then_some(dir)
}

pub fn python() -> Command {
    match slot() {
        Some(dir) => {
            let mut cmd = Command::new(dir.join("runtime/python.exe"));
            cmd.args(["-I", "-B", "-X", "utf8"]);
            cmd
        }
        None => Command::new(std::env::var_os("NOVA_PYTHON").unwrap_or_else(|| "python".into())),
    }
}

pub fn acknowledge() {
    if let Some(dir) = slot() {
        if std::env::var_os("NOVA_UPDATE_TRIAL").is_some() {
            let _ = std::fs::write(dir.join("ready"), env!("CARGO_PKG_VERSION"));
        }
    }
}

#[tauri::command]
pub async fn desktop_update(action: String, digest: Option<String>) -> Result<Value, String> {
    let Some(dir) = slot() else {
        return Ok(json!({"version": env!("CARGO_PKG_VERSION"), "source": true}));
    };
    let mut cmd = python();
    cmd.current_dir(dir.parent().unwrap().parent().unwrap())
        .args(["-m", "nova.updates"]);
    match action.as_str() {
        "status" | "check" => {
            cmd.arg(action);
        }
        "offline" => {
            let Some(file) = rfd::AsyncFileDialog::new()
                .add_filter("NOVA", &["zip"])
                .pick_file()
                .await
            else {
                return Ok(Value::Null);
            };
            cmd.arg("offline").arg(file.path());
        }
        "stage" => {
            cmd.arg("stage").arg(digest.ok_or("请选择版本")?);
        }
        _ => return Err("无效的更新操作".into()),
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    let output = tauri::async_runtime::spawn_blocking(move || cmd.output())
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string())?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).trim().to_owned());
    }
    serde_json::from_slice(&output.stdout).map_err(|e| e.to_string())
}
