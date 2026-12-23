//! Two small commands for the "Why?" panel (job P4-F1): "Verdict wrong" and "Copy debug info".
//! The web layer never touches the clipboard or the disk itself; it hands the text or the entry to Rust.
//!
//! - `verdict_wrong_log` appends one JSON line to `<app data dir>/verdict-wrong.log` (logged for hand review only,
//!   not used for tuning in v1).
//! - `copy_debug_info` writes text to the clipboard.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Map, Value};
use tauri::{AppHandle, Manager};
use tauri_plugin_clipboard_manager::ClipboardExt;

pub const LOG_NAME: &str = "verdict-wrong.log";
/// One entry (item text and a few numbers) is far below this; anything bigger is a mistake.
const MAX_ENTRY_BYTES: usize = 64 * 1024;
/// The log stops growing once it is over this size (the last entry may pass it by up to 64 KB); a player clicking "Verdict wrong" a few thousand times is not a use case.
const MAX_LOG_BYTES: u64 = 5 * 1024 * 1024;
const MAX_DEBUG_BYTES: usize = 256 * 1024;

/// The line to append: the entry (a JSON object) plus `logged_at_unix`, on one line, ending in `\n`.
pub fn log_line(entry: &Value, now_unix: u64) -> Result<String, String> {
    let Value::Object(fields) = entry else {
        return Err("log: the entry must be a JSON object".into());
    };
    let mut out = Map::new();
    out.insert("logged_at_unix".into(), Value::from(now_unix));
    for (k, v) in fields {
        if k != "logged_at_unix" {
            out.insert(k.clone(), v.clone());
        }
    }
    let line = serde_json::to_string(&Value::Object(out)).map_err(|e| format!("log: {e}"))?;
    if line.len() > MAX_ENTRY_BYTES {
        return Err("log: the entry is too large".into());
    }
    Ok(format!("{line}\n"))
}

#[tauri::command]
pub async fn verdict_wrong_log(app: AppHandle, entry: Value) -> Result<(), String> {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let line = log_line(&entry, now)?;
    let dir = app.path().app_data_dir().map_err(|e| format!("log: {e}"))?;
    fs::create_dir_all(&dir).map_err(|e| format!("log: {e}"))?;
    let path = dir.join(LOG_NAME);
    if fs::metadata(&path).is_ok_and(|m| m.len() > MAX_LOG_BYTES) {
        return Err("log: the log file is full".into());
    }
    let mut f = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
        .map_err(|e| format!("log: {e}"))?;
    f.write_all(line.as_bytes())
        .map_err(|e| format!("log: {e}"))
}

#[tauri::command]
pub async fn copy_debug_info(app: AppHandle, text: String) -> Result<(), String> {
    if text.len() > MAX_DEBUG_BYTES {
        return Err("clipboard: the text is too large".into());
    }
    // The version line is written here so it can never be wrong, whatever the web layer sends.
    let text = format!("ELO {}\n{}", app.package_info().version, text);
    app.clipboard()
        .write_text(text)
        .map_err(|e| format!("clipboard: {e}"))
}

/// Copies a finished stash search string (main window). The game's search box takes 250 characters at most.
#[tauri::command]
pub async fn stash_copy_text(app: AppHandle, text: String) -> Result<(), String> {
    if text.is_empty() || text.chars().count() > 250 || text.chars().any(char::is_control) {
        return Err("clipboard: not a valid stash search".into());
    }
    app.clipboard()
        .write_text(text)
        .map_err(|e| format!("clipboard: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn one_line_with_a_time_stamp() {
        let line = log_line(
            &json!({"item_text": "Rarity: Rare\nline two", "verdict": "KEEP"}),
            1700000000,
        )
        .unwrap();
        assert!(line.ends_with('\n'));
        assert_eq!(
            line.matches('\n').count(),
            1,
            "item text newlines are escaped"
        );
        let back: Value = serde_json::from_str(line.trim_end()).unwrap();
        assert_eq!(back["logged_at_unix"], 1700000000u64);
        assert_eq!(back["verdict"], "KEEP");
        assert_eq!(back["item_text"], "Rarity: Rare\nline two");
    }

    #[test]
    fn the_caller_cannot_forge_the_time_stamp() {
        let line = log_line(&json!({"logged_at_unix": 1}), 5).unwrap();
        assert!(line.contains("\"logged_at_unix\":5"));
    }

    #[test]
    fn refuses_non_objects_and_huge_entries() {
        assert!(log_line(&json!("text"), 1).is_err());
        assert!(log_line(&json!([1]), 1).is_err());
        let big = "x".repeat(MAX_ENTRY_BYTES + 1);
        assert!(log_line(&json!({"item_text": big}), 1).is_err());
    }
}
