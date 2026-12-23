//! The snapshot cache: four small commands over one dedicated folder, `<app data dir>/snapshot/`.
//! Nothing outside that folder is ever touched. File names are checked here, whatever the web layer sends.
//! Writes go to `<name>.tmp` first and are then renamed over the target, so a file is never half written.

use std::fs;
use std::io::Write;
use std::path::PathBuf;

use tauri::ipc::{InvokeBody, Request, Response};
use tauri::{AppHandle, Manager};

use crate::snapshot_download::MAX_BYTES;

const MAX_NAME_LEN: usize = 128;
const RESERVED: [&str; 22] = [
    "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8",
    "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
];

/// Allowed names: exactly `manifest.json`, or letters, digits, `.`, `_`, `-` ending in `.json.gz`.
/// Windows device names (CON, NUL, COM1, ... with or without an extension) are refused, compared
/// case-insensitively; so is any other spelling of `manifest.json`.
pub fn valid_name(name: &str) -> bool {
    if name.is_empty() || name.len() > MAX_NAME_LEN {
        return false;
    }
    if name.eq_ignore_ascii_case("manifest.json") {
        return name == "manifest.json";
    }
    // The manifest is plain JSON; a gzipped one (or any other spelling) is not a cache file.
    if name.to_ascii_lowercase().starts_with("manifest.json") {
        return false;
    }
    if !name
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '_' || c == '-')
    {
        return false;
    }
    let Some(stem) = name.strip_suffix(".json.gz") else {
        return false;
    };
    if stem.is_empty() || stem.starts_with('.') || stem.ends_with('.') {
        return false;
    }
    // Windows treats "CON.anything" as the device CON: look at the part before the first dot.
    let device = name.split('.').next().unwrap_or("");
    !RESERVED.iter().any(|r| device.eq_ignore_ascii_case(r))
}

fn cache_dir(app: &AppHandle) -> Result<PathBuf, String> {
    let dir = app
        .path()
        .app_data_dir()
        .map_err(|e| format!("cache: {e}"))?
        .join("snapshot");
    fs::create_dir_all(&dir).map_err(|e| format!("cache: {e}"))?;
    Ok(dir)
}

fn checked(app: &AppHandle, name: &str) -> Result<PathBuf, String> {
    if !valid_name(name) {
        return Err("cache: file name not allowed".into());
    }
    Ok(cache_dir(app)?.join(name))
}

/// The file's bytes, or the error "not_found".
#[tauri::command]
pub async fn snapshot_cache_read(app: AppHandle, name: String) -> Result<Response, String> {
    let path = checked(&app, &name)?;
    match fs::read(&path) {
        Ok(bytes) => Ok(Response::new(bytes)),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Err("not_found".into()),
        Err(e) => Err(format!("cache: {e}")),
    }
}

/// Raw body = the file's bytes; the file name travels in the `name` header.
#[tauri::command]
pub async fn snapshot_cache_write(app: AppHandle, request: Request<'_>) -> Result<(), String> {
    let name = request
        .headers()
        .get("name")
        .and_then(|v| v.to_str().ok())
        .ok_or_else(|| "cache: missing name".to_string())?
        .to_string();
    let InvokeBody::Raw(data) = request.body() else {
        return Err("cache: expected raw bytes".into());
    };
    if data.len() > MAX_BYTES {
        return Err("cache: file is too large".into());
    }
    let path = checked(&app, &name)?;
    let tmp = path.with_file_name(format!("{name}.tmp"));
    {
        let mut f = fs::File::create(&tmp).map_err(|e| format!("cache: {e}"))?;
        f.write_all(data).map_err(|e| format!("cache: {e}"))?;
        f.sync_all().map_err(|e| format!("cache: {e}"))?;
    }
    fs::rename(&tmp, &path).map_err(|e| {
        let _ = fs::remove_file(&tmp);
        format!("cache: {e}")
    })
}

/// Removing a file that is not there is fine.
#[tauri::command]
pub async fn snapshot_cache_remove(app: AppHandle, name: String) -> Result<(), String> {
    let path = checked(&app, &name)?;
    match fs::remove_file(&path) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(e) => Err(format!("cache: {e}")),
    }
}

/// Names of the cached files. Leftover `*.tmp` files of an interrupted write are deleted here.
#[tauri::command]
pub async fn snapshot_cache_list(app: AppHandle) -> Result<Vec<String>, String> {
    let dir = cache_dir(&app)?;
    let mut names = Vec::new();
    for entry in fs::read_dir(&dir).map_err(|e| format!("cache: {e}"))? {
        let entry = entry.map_err(|e| format!("cache: {e}"))?;
        if !entry.file_type().is_ok_and(|t| t.is_file()) {
            continue;
        }
        let Some(name) = entry.file_name().to_str().map(str::to_string) else {
            continue;
        };
        if name.ends_with(".tmp") {
            let _ = fs::remove_file(entry.path());
        } else if valid_name(&name) {
            names.push(name);
        }
    }
    Ok(names)
}

#[cfg(test)]
mod tests {
    use super::valid_name;

    #[test]
    fn accepts_manifest_and_snapshot_files() {
        assert!(valid_name("manifest.json"));
        assert!(valid_name("patch-3.30.0.4.3.json.gz"));
        assert!(valid_name("daily-2026-11-23.json.gz"));
        assert!(valid_name(&format!("{}.json.gz", "a".repeat(64))));
    }

    #[test]
    fn refuses_other_names() {
        for bad in [
            "",
            "Manifest.json",
            "MANIFEST.JSON",
            "manifest.json.gz",
            "a.json",
            ".json.gz",
            "..json.gz",
            "a/b.json.gz",
            "a\\b.json.gz",
            "../a.json.gz",
            "a b.json.gz",
            "a:b.json.gz",
            "a.json.gz.tmp",
            "x.txt",
        ] {
            assert!(!valid_name(bad), "{bad:?} should be refused");
        }
        assert!(!valid_name(&format!("{}.json.gz", "a".repeat(200))));
    }

    #[test]
    fn refuses_windows_device_names_in_any_case() {
        for bad in [
            "con.json.gz",
            "CON.json.gz",
            "Nul.json.gz",
            "aux.json.gz",
            "com1.json.gz",
            "LPT9.json.gz",
            "prn.x.json.gz",
        ] {
            assert!(!valid_name(bad), "{bad:?} should be refused");
        }
        assert!(valid_name("console.json.gz"));
        assert!(valid_name("com10.json.gz"));
    }
}
