//! ELO's settings (job P4-F4): kept in `<app data dir>/elo-settings.json`, written by Rust only. Rust owns them: it
//! reads the file at start, validates every change the main window sends, registers the hotkeys from them and tells the
//! overlay window what it needs. The web layer reads and writes only through the commands in `overlay/mod.rs`.

use serde::{Deserialize, Serialize};

/// One hotkey: modifiers plus a main key (`A`..`Z`, `0`..`9` or `F1`..`F12`, upper case).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Binding {
    pub ctrl: bool,
    pub alt: bool,
    pub shift: bool,
    pub key: String,
}

impl Default for Binding {
    fn default() -> Self {
        Binding {
            ctrl: true,
            alt: false,
            shift: false,
            key: "D".into(),
        }
    }
}

impl Binding {
    pub fn new(ctrl: bool, alt: bool, shift: bool, key: &str) -> Binding {
        Binding {
            ctrl,
            alt,
            shift,
            key: key.into(),
        }
    }

    /// The Windows virtual-key code of the main key.
    pub fn vk(&self) -> Option<u32> {
        let k = self.key.as_str();
        let b = k.as_bytes();
        match b {
            [c @ b'A'..=b'Z'] => Some(*c as u32),
            [c @ b'0'..=b'9'] => Some(*c as u32),
            [b'F', ..] => match k[1..].parse::<u32>() {
                Ok(n) if (1..=12).contains(&n) && k[1..] == n.to_string() => Some(0x70 + n - 1),
                _ => None,
            },
            _ => None,
        }
    }

    /// "Ctrl+Shift+D", as the player reads it.
    pub fn label(&self) -> String {
        let mut parts = Vec::new();
        if self.ctrl {
            parts.push("Ctrl");
        }
        if self.alt {
            parts.push("Alt");
        }
        if self.shift {
            parts.push("Shift");
        }
        parts.push(self.key.as_str());
        parts.join("+")
    }

    /// Ctrl+1 .. Ctrl+5 with no other modifier: the stash search hotkeys.
    pub fn is_search_hotkey(&self) -> bool {
        self.ctrl
            && !self.alt
            && !self.shift
            && matches!(self.key.as_str(), "1" | "2" | "3" | "4" | "5")
    }

    /// The same rules the key-capture field applies (`src/lib/settings/index.ts`).
    pub fn validate(&self) -> Result<(), String> {
        if self.vk().is_none() {
            return Err("Use a letter, a digit or F1 to F12 as the main key.".into());
        }
        if !self.ctrl && !self.alt {
            return Err(
                "Add Ctrl or Alt: a hotkey without one would fire while you type or play.".into(),
            );
        }
        // ELO sends these itself (copy item, open the stash search box, paste): a hotkey on them would catch ELO's own
        // keystrokes. Alt+F4 closes the window.
        if self.ctrl
            && !self.alt
            && !self.shift
            && matches!(self.key.as_str(), "A" | "C" | "V" | "F")
        {
            return Err(format!(
                "{} is taken: ELO uses Ctrl+C, Ctrl+A, Ctrl+V and Ctrl+F itself. Pick another key.",
                self.label()
            ));
        }
        if self.alt && !self.ctrl && !self.shift && self.key == "F4" {
            return Err("Alt+F4 closes windows. Pick another key.".into());
        }
        Ok(())
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "lowercase")]
pub enum PanelPosition {
    /// Next to the cursor (default).
    #[default]
    Cursor,
    /// Top right corner of the game's monitor.
    Corner,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct Settings {
    /// Quick check: the verdict bubble (default Ctrl+D).
    pub quick: Binding,
    /// The full panel (default Ctrl+Shift+D).
    pub panel: Binding,
    /// Put the player's clipboard back after copying an item (default on).
    pub restore_clipboard: bool,
    pub panel_position: PanelPosition,
    /// Close the panel once the mouse has been on it and then leaves it (default off).
    pub close_on_mouse_leave: bool,
    /// The first-run screen has been seen.
    pub first_run_done: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            quick: Binding::default(),
            panel: Binding::new(true, false, true, "D"),
            restore_clipboard: true,
            panel_position: PanelPosition::Cursor,
            close_on_mouse_leave: false,
            first_run_done: false,
        }
    }
}

impl Settings {
    /// `search_hotkeys`: Ctrl+1..5 are turned on, so ELO's own hotkeys must not use them.
    pub fn validate(&self, search_hotkeys: bool) -> Result<(), String> {
        self.quick
            .validate()
            .map_err(|e| format!("Quick check: {e}"))?;
        self.panel.validate().map_err(|e| format!("Panel: {e}"))?;
        if self.quick == self.panel {
            return Err(format!(
                "Quick check and Panel can't both be {}.",
                self.quick.label()
            ));
        }
        if search_hotkeys {
            for (name, b) in [("Quick check", &self.quick), ("Panel", &self.panel)] {
                if b.is_search_hotkey() {
                    return Err(format!(
                        "{name} can't be {}: Ctrl+1 to Ctrl+5 apply your saved stash searches. Turn those off first or pick another key.",
                        b.label()
                    ));
                }
            }
        }
        Ok(())
    }

    /// The settings the overlay window needs.
    pub fn overlay_view(&self) -> OverlaySettings {
        OverlaySettings {
            panel_position: self.panel_position,
            close_on_mouse_leave: self.close_on_mouse_leave,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct OverlaySettings {
    pub panel_position: PanelPosition,
    pub close_on_mouse_leave: bool,
}

/// The settings file: ours alone, written by Rust only (the web layer has no store access to it), in the app data dir.
pub const SETTINGS_FILE: &str = "elo-settings.json";
/// The file P4-F4's first version wrote through tauri-plugin-store; read once to carry the settings over.
const OLD_STORE_FILE: &str = "settings.json";

fn dir(app: &tauri::AppHandle) -> Result<std::path::PathBuf, String> {
    use tauri::Manager;
    let dir = app
        .path()
        .app_data_dir()
        .map_err(|e| format!("settings: {e}"))?;
    std::fs::create_dir_all(&dir).map_err(|e| format!("settings: {e}"))?;
    Ok(dir)
}

/// Parses a settings file; anything damaged or invalid is None. Ctrl+1..5 are not on yet at start, so only the base
/// rules apply here.
pub fn parse(text: &str) -> Option<Settings> {
    let s: Settings = serde_json::from_str(text).ok()?;
    s.validate(false).ok().map(|_| s)
}

/// The old store file kept `{"settings": {...}}`.
pub fn parse_old_store(text: &str) -> Option<Settings> {
    let v: serde_json::Value = serde_json::from_str(text).ok()?;
    parse(&v.get("settings")?.to_string())
}

/// Writes through a temporary file and a rename, so a crash never leaves half a file.
pub fn write_atomic(path: &std::path::Path, settings: &Settings) -> Result<(), String> {
    let text = serde_json::to_string_pretty(settings).map_err(|e| format!("settings: {e}"))?;
    let tmp = path.with_extension("json.tmp");
    std::fs::write(&tmp, text).map_err(|e| format!("settings: {e}"))?;
    std::fs::rename(&tmp, path).map_err(|e| format!("settings: {e}"))
}

/// Reads the saved settings; a missing, damaged or invalid file gives the defaults (the app always starts). When
/// there is no file yet, the old store file is read once and its settings are written to the new one.
pub fn load(app: &tauri::AppHandle) -> Settings {
    let Ok(dir) = dir(app) else {
        return Settings::default();
    };
    let path = dir.join(SETTINGS_FILE);
    if let Ok(text) = std::fs::read_to_string(&path) {
        return parse(&text).unwrap_or_default();
    }
    match std::fs::read_to_string(dir.join(OLD_STORE_FILE))
        .ok()
        .and_then(|t| parse_old_store(&t))
    {
        Some(s) => {
            let _ = write_atomic(&path, &s);
            s
        }
        None => Settings::default(),
    }
}

pub fn save(app: &tauri::AppHandle, settings: &Settings) -> Result<(), String> {
    write_atomic(&dir(app)?.join(SETTINGS_FILE), settings)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_are_ctrl_d_and_ctrl_shift_d_and_valid() {
        let s = Settings::default();
        assert_eq!(s.quick.label(), "Ctrl+D");
        assert_eq!(s.panel.label(), "Ctrl+Shift+D");
        assert!(s.restore_clipboard);
        assert!(!s.first_run_done);
        assert!(s.validate(true).is_ok());
    }

    #[test]
    fn ctrl_a_c_v_f_are_refused_but_with_shift_they_are_fine() {
        for k in ["A", "C", "V", "F"] {
            let e = Binding::new(true, false, false, k).validate().unwrap_err();
            assert!(e.contains("Ctrl+C, Ctrl+A, Ctrl+V and Ctrl+F"), "{e}");
            assert!(Binding::new(true, false, true, k).validate().is_ok());
        }
    }

    #[test]
    fn settings_files_parse_and_the_old_store_is_migrated() {
        let s = Settings::default();
        let text = serde_json::to_string(&s).unwrap();
        assert_eq!(parse(&text), Some(s.clone()));
        assert_eq!(parse("{ nope"), None);
        let mut bad = s.clone();
        bad.quick = Binding::new(false, false, false, "K");
        assert_eq!(parse(&serde_json::to_string(&bad).unwrap()), None);
        let old = format!("{{\"settings\": {text}}}");
        assert_eq!(parse_old_store(&old), Some(s));
        assert_eq!(parse_old_store("{}"), None);
    }

    #[test]
    fn write_is_atomic_and_round_trips() {
        let dir = std::env::temp_dir().join(format!("elo-settings-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join(SETTINGS_FILE);
        let mut s = Settings::default();
        s.restore_clipboard = false;
        write_atomic(&path, &s).unwrap();
        assert!(!path.with_extension("json.tmp").exists());
        assert_eq!(parse(&std::fs::read_to_string(&path).unwrap()), Some(s));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn virtual_key_codes() {
        let vk = |k: &str| Binding::new(true, false, false, k).vk();
        assert_eq!(vk("D"), Some(0x44));
        assert_eq!(vk("A"), Some(0x41));
        assert_eq!(vk("0"), Some(0x30));
        assert_eq!(vk("5"), Some(0x35));
        assert_eq!(vk("F1"), Some(0x70));
        assert_eq!(vk("F12"), Some(0x7B));
        for bad in [
            "", "F0", "F13", "F01", "d", "Esc", "Escape", "DD", "Tab", "-",
        ] {
            assert_eq!(vk(bad), None, "{bad:?}");
        }
    }

    #[test]
    fn needs_ctrl_or_alt() {
        assert!(Binding::new(false, false, false, "D").validate().is_err());
        assert!(Binding::new(false, false, true, "D").validate().is_err());
        assert!(Binding::new(true, false, false, "K").validate().is_ok());
        assert!(Binding::new(false, true, false, "K").validate().is_ok());
        assert!(Binding::new(false, true, true, "F5").validate().is_ok());
    }

    #[test]
    fn refuses_keys_elo_sends_itself() {
        assert!(Binding::new(true, false, false, "C").validate().is_err());
        assert!(Binding::new(true, false, false, "V").validate().is_err());
        assert!(Binding::new(true, false, false, "F").validate().is_err());
        assert!(Binding::new(false, true, false, "F4").validate().is_err());
        // another modifier makes it a different key combination
        assert!(Binding::new(true, false, true, "C").validate().is_ok());
    }

    #[test]
    fn quick_and_panel_must_differ() {
        let mut s = Settings::default();
        s.panel = s.quick.clone();
        assert!(s
            .validate(false)
            .unwrap_err()
            .contains("can't both be Ctrl+D"));
        // same key with different modifiers is fine (the defaults)
        assert!(Settings::default().validate(false).is_ok());
    }

    #[test]
    fn ctrl_digits_are_taken_while_the_stash_search_hotkeys_are_on() {
        let mut s = Settings::default();
        s.quick = Binding::new(true, false, false, "2");
        assert!(s.validate(false).is_ok());
        assert!(s.validate(true).unwrap_err().contains("Ctrl+1 to Ctrl+5"));
        s.quick = Binding::new(true, false, true, "2"); // Ctrl+Shift+2 is not Ctrl+2
        assert!(s.validate(true).is_ok());
    }

    #[test]
    fn reads_partial_and_camel_case_json() {
        let s: Settings = serde_json::from_str(r#"{"restoreClipboard":false,"panelPosition":"corner","quick":{"key":"K","alt":true,"ctrl":false}}"#).unwrap();
        assert!(!s.restore_clipboard);
        assert_eq!(s.panel_position, PanelPosition::Corner);
        assert_eq!(s.quick.label(), "Alt+K");
        assert_eq!(
            s.panel,
            Settings::default().panel,
            "missing fields keep their defaults"
        );
        let back = serde_json::to_value(&s).unwrap();
        assert_eq!(back["closeOnMouseLeave"], false);
        assert_eq!(back["firstRunDone"], false);
    }

    #[test]
    fn the_overlay_only_gets_what_it_needs() {
        let v = serde_json::to_value(Settings::default().overlay_view()).unwrap();
        assert_eq!(
            v,
            serde_json::json!({"panelPosition": "cursor", "closeOnMouseLeave": false})
        );
    }
}
