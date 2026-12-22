//! Resolve the native and Python data root once, before registering the font protocol.
use std::path::{Path, PathBuf};
use std::process::Command;

pub struct DesktopPaths {
    pub root: PathBuf,
    pub data: PathBuf,
    explicit_data: bool,
}

impl DesktopPaths {
    pub fn resolve(root: &Path, configured: Option<PathBuf>) -> Result<Self, String> {
        // Python runs with cwd=root, not the directory from which the GUI was launched.
        let root = std::path::absolute(root).map_err(|e| e.to_string())?;
        let configured = configured.filter(|p| !p.as_os_str().is_empty());
        let marker = root.join(".nova-data-dir");
        let data = if let Some(path) = &configured {
            root.join(path)
        } else if marker.is_file() {
            let text = std::fs::read_to_string(&marker)
                .map_err(|e| format!("{}: {e}", marker.display()))?;
            if text.trim().is_empty() {
                return Err(format!(
                    "Empty data directory override: {}",
                    marker.display()
                ));
            }
            root.join(text.trim())
        } else {
            root.join("data")
        };
        Ok(Self {
            root,
            data: std::path::absolute(data).map_err(|e| e.to_string())?,
            explicit_data: configured.is_some(),
        })
    }

    pub fn configure(&self, command: &mut Command) {
        command
            .current_dir(&self.root)
            .env("PYTHONPATH", self.root.join("src"))
            .env("NOVA_DATA_DIR", &self.data);
        // Passing --data-dir for implicit roots would bypass directories.configure's
        // legacy state.db check. Only retain it for explicit environment overrides.
        if self.explicit_data {
            command.arg("--data-dir").arg(&self.data);
        }
    }

    pub fn stderr_log(&self) -> PathBuf {
        self.data.join("runtime/desktop-stderr.log")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn data_directory_contract() {
        let base = std::env::temp_dir().join(format!("nova-paths-{}", std::process::id()));
        fs::create_dir(&base).unwrap();
        let root = base.join("安装 测试");
        fs::create_dir(&root).unwrap();
        let marker = root.join(".nova-data-dir");
        let check = |configured: Option<PathBuf>, expected: PathBuf, explicit: bool| {
            let paths = DesktopPaths::resolve(&root, configured).unwrap();
            assert_eq!(paths.data, expected);
            assert_eq!(
                paths.stderr_log(),
                expected.join("runtime/desktop-stderr.log")
            );
            let mut command = Command::new("python");
            paths.configure(&mut command);
            assert_eq!(command.get_current_dir(), Some(root.as_path()));
            let data_env = command
                .get_envs()
                .find(|(k, _)| *k == "NOVA_DATA_DIR")
                .unwrap()
                .1;
            assert_eq!(data_env, Some(expected.as_os_str()));
            if explicit {
                let args: Vec<_> = command.get_args().collect();
                assert_eq!(args.len(), 2);
                assert_eq!(args[0], "--data-dir");
                assert_eq!(args[1], expected.as_os_str());
            } else {
                assert_eq!(command.get_args().count(), 0);
            }
        };
        check(None, root.join("data"), false);
        fs::write(&marker, "  标记 目录\r\n").unwrap();
        check(Some(PathBuf::new()), root.join("标记 目录"), false);
        let absolute = base.join("absolute");
        fs::write(&marker, absolute.to_str().unwrap()).unwrap();
        check(None, absolute.clone(), false);
        fs::write(&marker, " \n").unwrap();
        assert!(DesktopPaths::resolve(&root, None).is_err());
        check(Some("relative".into()), root.join("relative"), true);
        check(Some(absolute.clone()), absolute, true);
        fs::write(&marker, [0xff]).unwrap();
        assert!(DesktopPaths::resolve(&root, None).is_err());
        fs::remove_dir_all(base).unwrap();
    }
}
