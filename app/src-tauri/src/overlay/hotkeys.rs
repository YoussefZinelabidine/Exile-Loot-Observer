//! The hotkey and foreground logic, separated from Win32 so it can be tested: which hotkeys are registered when,
//! how `released` is produced, and what is emitted. `native.rs` supplies the real `HotkeyHost`.
//!
//! Mechanism: `RegisterHotKey` with `MOD_NOREPEAT`, not the global-shortcut plugin (see OVERLAY.md).

use serde::Serialize;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    /// Ctrl+D
    Quick,
    /// Ctrl+Shift+D
    Panel,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Phase {
    Pressed,
    Released,
}

/// The payload of `elo://hotkey`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct HotkeyEvent {
    pub kind: Kind,
    pub phase: Phase,
}

/// The payload of `elo://hotkey-status` (sent to the main window) and an item of `overlay_hotkey_status`:
/// whether one hotkey could be registered (decision P4-2).
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct HotkeyStatus {
    /// "quick" (Ctrl+D), "panel" (Ctrl+Shift+D) or "escape" (Esc).
    pub key: &'static str,
    /// The key combination as the player reads it (it follows the player's settings for the two main hotkeys).
    pub label: String,
    pub ok: bool,
}

/// The three global keys ELO ever registers.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Hotkey {
    Quick,
    Panel,
    /// Esc, only while the panel is open.
    Escape,
    /// Ctrl+1 .. Ctrl+5: apply the saved stash search of that slot (off unless the player turned them on).
    Search1,
    Search2,
    Search3,
    Search4,
    Search5,
}

impl Hotkey {
    pub const ALL: [Hotkey; 8] = [
        Hotkey::Quick,
        Hotkey::Panel,
        Hotkey::Escape,
        Hotkey::Search1,
        Hotkey::Search2,
        Hotkey::Search3,
        Hotkey::Search4,
        Hotkey::Search5,
    ];
    pub const SEARCH: [Hotkey; 5] = [
        Hotkey::Search1,
        Hotkey::Search2,
        Hotkey::Search3,
        Hotkey::Search4,
        Hotkey::Search5,
    ];
    /// 1..=5 for the stash search hotkeys.
    pub fn search_slot(self) -> Option<u8> {
        match self {
            Hotkey::Search1 => Some(1),
            Hotkey::Search2 => Some(2),
            Hotkey::Search3 => Some(3),
            Hotkey::Search4 => Some(4),
            Hotkey::Search5 => Some(5),
            _ => None,
        }
    }
    pub fn id(self) -> i32 {
        match self {
            Hotkey::Quick => 1,
            Hotkey::Panel => 2,
            Hotkey::Escape => 3,
            Hotkey::Search1 => 4,
            Hotkey::Search2 => 5,
            Hotkey::Search3 => 6,
            Hotkey::Search4 => 7,
            Hotkey::Search5 => 8,
        }
    }
    pub fn from_id(id: i32) -> Option<Hotkey> {
        Hotkey::ALL.into_iter().find(|h| h.id() == id)
    }
    pub fn name(self) -> &'static str {
        match self {
            Hotkey::Quick => "quick",
            Hotkey::Panel => "panel",
            Hotkey::Escape => "escape",
            Hotkey::Search1 => "search1",
            Hotkey::Search2 => "search2",
            Hotkey::Search3 => "search3",
            Hotkey::Search4 => "search4",
            Hotkey::Search5 => "search5",
        }
    }
    pub fn label(self) -> &'static str {
        match self {
            Hotkey::Quick => "Ctrl+D",
            Hotkey::Panel => "Ctrl+Shift+D",
            Hotkey::Escape => "Esc",
            Hotkey::Search1 => "Ctrl+1",
            Hotkey::Search2 => "Ctrl+2",
            Hotkey::Search3 => "Ctrl+3",
            Hotkey::Search4 => "Ctrl+4",
            Hotkey::Search5 => "Ctrl+5",
        }
    }
    pub fn status(self, label: String, ok: bool) -> HotkeyStatus {
        HotkeyStatus {
            key: self.name(),
            label,
            ok,
        }
    }
    fn index(self) -> usize {
        self.id() as usize - 1
    }
}

/// What the machine needs from the outside.
pub trait HotkeyHost {
    fn register(&mut self, key: Hotkey) -> bool;
    fn unregister(&mut self, key: Hotkey);
    /// The physical main key of this hotkey (D by default) is down.
    fn main_key_down(&mut self, kind: Kind) -> bool;
    /// The key combination as the player reads it, from the current settings.
    fn label(&self, key: Hotkey) -> String;
    /// Drops the stored result of a hotkey (it is about to be registered again with a new key).
    fn forget_status(&mut self, key: Hotkey);
    fn emit_hotkey(&mut self, event: HotkeyEvent);
    fn emit_escape(&mut self);
    /// Ctrl+1..5 was pressed (slot 1..=5): run the saved stash search of that slot.
    fn emit_search(&mut self, slot: u8);
    fn emit_foreground(&mut self, is_game: bool);
    /// A registration attempt ended differently than the last one for this key (first attempt included).
    fn emit_status(&mut self, status: HotkeyStatus);
    /// A hotkey press happened (allows one copy for one second).
    fn note_press(&mut self);
    /// Start or stop the short timer that watches for the release.
    fn set_release_timer(&mut self, on: bool);
}

pub struct HotkeyMachine<H: HotkeyHost> {
    pub host: H,
    game_foreground: Option<bool>,
    escape_wanted: bool,
    search_wanted: bool,
    registered: [bool; 8],
    /// The result of the last registration attempt per key (`None` = never tried).
    last_result: [Option<bool>; 8],
    held: Vec<Kind>,
}

impl<H: HotkeyHost> HotkeyMachine<H> {
    pub fn new(host: H) -> Self {
        HotkeyMachine {
            host,
            game_foreground: None,
            escape_wanted: false,
            search_wanted: false,
            registered: [false; 8],
            last_result: [None; 8],
            held: Vec::new(),
        }
    }

    /// Registers `key` unless it is registered already. Returns whether it is registered afterwards.
    fn register(&mut self, key: Hotkey) -> bool {
        if !self.registered[key.index()] {
            let ok = self.host.register(key);
            self.registered[key.index()] = ok;
            if self.last_result[key.index()] != Some(ok) {
                self.last_result[key.index()] = Some(ok);
                let label = self.host.label(key);
                self.host.emit_status(key.status(label, ok));
            }
        }
        self.registered[key.index()]
    }

    fn unregister(&mut self, key: Hotkey) {
        if self.registered[key.index()] {
            self.host.unregister(key);
            self.registered[key.index()] = false;
        }
    }

    /// The foreground window may have changed. Acts only when "game or not" changed.
    pub fn on_foreground(&mut self, is_game: bool) {
        if self.game_foreground == Some(is_game) {
            return;
        }
        self.game_foreground = Some(is_game);
        self.host.emit_foreground(is_game);
        if is_game {
            self.register(Hotkey::Quick);
            self.register(Hotkey::Panel);
            if self.escape_wanted {
                self.register(Hotkey::Escape);
            }
            if self.search_wanted {
                for key in Hotkey::SEARCH {
                    self.register(key);
                }
            }
        } else {
            for key in Hotkey::ALL {
                self.unregister(key);
            }
            self.release_all();
        }
    }

    /// `overlay_set_escape_active`: Esc is a global key only while the panel is open (and the game has focus).
    /// Fails if Esc is wanted now but cannot be registered. "Wanted, but the game is not foreground" is fine: Esc is
    /// registered when the game comes back.
    pub fn set_escape_active(&mut self, active: bool) -> Result<(), String> {
        self.escape_wanted = active;
        if active {
            if self.game_foreground == Some(true) && !self.register(Hotkey::Escape) {
                return Err(
                    "overlay: could not register the Esc hotkey (another program may hold it)"
                        .into(),
                );
            }
        } else {
            self.unregister(Hotkey::Escape);
        }
        Ok(())
    }

    /// The player turned the Ctrl+1..5 stash search hotkeys on or off. Like the others they are registered only
    /// while the game is in front; a key another program holds is reported through `emit_status`.
    pub fn set_search_hotkeys(&mut self, on: bool) {
        self.search_wanted = on;
        for key in Hotkey::SEARCH {
            if on {
                if self.game_foreground == Some(true) {
                    self.register(key);
                }
            } else {
                self.unregister(key);
            }
        }
    }

    /// Unregisters everything (the native thread is ending).
    pub fn shutdown(&mut self) {
        for key in Hotkey::ALL {
            self.unregister(key);
        }
        self.release_all();
    }

    /// A `WM_HOTKEY` arrived.
    pub fn on_hotkey(&mut self, key: Hotkey) {
        let kind = match key {
            Hotkey::Escape => {
                self.host.emit_escape();
                return;
            }
            Hotkey::Search1
            | Hotkey::Search2
            | Hotkey::Search3
            | Hotkey::Search4
            | Hotkey::Search5 => {
                if let Some(slot) = key.search_slot() {
                    self.host.emit_search(slot);
                }
                return;
            }
            Hotkey::Quick => Kind::Quick,
            Hotkey::Panel => Kind::Panel,
        };
        self.host.note_press();
        if !self.held.contains(&kind) {
            self.held.push(kind);
        }
        self.host.emit_hotkey(HotkeyEvent {
            kind,
            phase: Phase::Pressed,
        });
        self.host.set_release_timer(true);
    }

    /// The release timer fired: every held hotkey whose main key is up is released.
    pub fn on_release_tick(&mut self) {
        let held = std::mem::take(&mut self.held);
        for kind in held {
            if self.host.main_key_down(kind) {
                self.held.push(kind);
            } else {
                self.host.emit_hotkey(HotkeyEvent {
                    kind,
                    phase: Phase::Released,
                });
            }
        }
        if self.held.is_empty() {
            self.host.set_release_timer(false);
        }
    }

    /// The player changed the quick check or panel hotkey: let go of the old keys, forget their results and, if the
    /// game is in front, register the new ones (a failure is reported like any other, with the new label).
    pub fn rebind(&mut self) {
        self.release_all();
        for key in [Hotkey::Quick, Hotkey::Panel] {
            self.unregister(key);
            self.last_result[key.index()] = None;
            self.host.forget_status(key);
        }
        if self.game_foreground == Some(true) {
            self.register(Hotkey::Quick);
            self.register(Hotkey::Panel);
        }
    }

    /// `released` for every key still held, so the web layer is never left waiting.
    fn release_all(&mut self) {
        for kind in std::mem::take(&mut self.held) {
            self.host.emit_hotkey(HotkeyEvent {
                kind,
                phase: Phase::Released,
            });
        }
        self.host.set_release_timer(false);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct FakeHost {
        registered: Vec<Hotkey>,
        refuse: Vec<Hotkey>,
        d_down: bool,
        events: Vec<String>,
        statuses: Vec<String>,
        labels: Vec<(Hotkey, String)>,
        forgotten: Vec<Hotkey>,
        presses: u32,
        timer: bool,
    }

    impl HotkeyHost for FakeHost {
        fn register(&mut self, key: Hotkey) -> bool {
            if self.refuse.contains(&key) {
                return false;
            }
            self.registered.push(key);
            true
        }
        fn unregister(&mut self, key: Hotkey) {
            self.registered.retain(|k| *k != key);
        }
        fn main_key_down(&mut self, _kind: Kind) -> bool {
            self.d_down
        }
        fn label(&self, key: Hotkey) -> String {
            self.labels
                .iter()
                .find(|(k, _)| *k == key)
                .map(|(_, l)| l.clone())
                .unwrap_or_else(|| key.label().to_string())
        }
        fn forget_status(&mut self, key: Hotkey) {
            self.forgotten.push(key);
        }
        fn emit_hotkey(&mut self, e: HotkeyEvent) {
            self.events.push(format!("{:?}:{:?}", e.kind, e.phase));
        }
        fn emit_escape(&mut self) {
            self.events.push("escape".into());
        }
        fn emit_search(&mut self, slot: u8) {
            self.events.push(format!("search:{slot}"));
        }
        fn emit_foreground(&mut self, is_game: bool) {
            self.events.push(format!("fg:{is_game}"));
        }
        fn emit_status(&mut self, s: HotkeyStatus) {
            self.statuses.push(format!("{}:{}", s.key, s.ok));
        }
        fn note_press(&mut self) {
            self.presses += 1;
        }
        fn set_release_timer(&mut self, on: bool) {
            self.timer = on;
        }
    }

    fn machine() -> HotkeyMachine<FakeHost> {
        HotkeyMachine::new(FakeHost::default())
    }

    #[test]
    fn hotkeys_are_registered_only_while_the_game_is_foreground() {
        let mut m = machine();
        assert!(m.host.registered.is_empty());
        m.on_foreground(true);
        assert_eq!(m.host.registered, vec![Hotkey::Quick, Hotkey::Panel]);
        m.on_foreground(false);
        assert!(m.host.registered.is_empty());
        m.on_foreground(true);
        assert_eq!(m.host.registered, vec![Hotkey::Quick, Hotkey::Panel]);
    }

    #[test]
    fn a_failed_registration_is_reported_once_and_recovery_is_reported() {
        let mut m = machine();
        m.host.refuse = vec![Hotkey::Quick];
        m.on_foreground(true);
        assert_eq!(m.host.statuses, vec!["quick:false", "panel:true"]);
        // the game loses and regains focus: same result, no new report
        m.on_foreground(false);
        m.on_foreground(true);
        assert_eq!(m.host.statuses.len(), 2);
        // the other program let go: the next attempt succeeds and that is reported
        m.host.refuse.clear();
        m.on_foreground(false);
        m.on_foreground(true);
        assert_eq!(
            m.host.statuses.last().map(String::as_str),
            Some("quick:true")
        );
    }

    #[test]
    fn rebinding_registers_the_new_keys_and_reports_a_conflict_with_the_new_label() {
        let mut m = machine();
        m.on_foreground(true);
        assert_eq!(m.host.statuses, vec!["quick:true", "panel:true"]);
        m.host.labels = vec![(Hotkey::Quick, "Alt+K".into())];
        m.host.refuse = vec![Hotkey::Quick];
        m.rebind();
        assert_eq!(m.host.forgotten, vec![Hotkey::Quick, Hotkey::Panel]);
        // the old keys were let go and the attempt was made again; Quick is refused, Panel works
        assert!(!m.host.registered.contains(&Hotkey::Quick));
        assert!(m.host.registered.contains(&Hotkey::Panel));
        assert_eq!(m.host.statuses[2..], ["quick:false", "panel:true"]);
        // the other program lets go; the next rebind (or the game coming back) succeeds
        m.host.refuse.clear();
        m.rebind();
        assert!(m.host.registered.contains(&Hotkey::Quick));
        assert_eq!(
            m.host.statuses.last().map(String::as_str),
            Some("panel:true")
        );
    }

    #[test]
    fn rebinding_while_the_game_is_not_in_front_only_forgets_and_waits() {
        let mut m = machine();
        m.on_foreground(false);
        m.rebind();
        assert!(m.host.registered.is_empty());
        assert!(m.host.statuses.is_empty());
        m.on_foreground(true);
        assert_eq!(m.host.statuses, vec!["quick:true", "panel:true"]);
    }

    #[test]
    fn rebinding_releases_a_held_hotkey() {
        let mut m = machine();
        m.on_foreground(true);
        m.host.d_down = true;
        m.on_hotkey(Hotkey::Quick);
        m.host.events.clear();
        m.rebind();
        assert_eq!(m.host.events, vec!["Quick:Released"]);
    }

    #[test]
    fn each_held_hotkey_is_released_when_its_own_key_comes_up() {
        // two different main keys: the fake answers per kind
        let mut m = machine();
        m.on_foreground(true);
        m.host.d_down = true;
        m.on_hotkey(Hotkey::Quick);
        m.on_hotkey(Hotkey::Panel);
        m.host.events.clear();
        m.on_release_tick();
        assert!(m.host.events.is_empty());
        m.host.d_down = false;
        m.on_release_tick();
        assert_eq!(m.host.events, vec!["Quick:Released", "Panel:Released"]);
        assert!(!m.host.timer);
    }

    #[test]
    fn search_hotkeys_are_off_until_turned_on_and_follow_the_game() {
        let mut m = machine();
        m.on_foreground(true);
        assert!(!m.host.registered.contains(&Hotkey::Search1));
        m.set_search_hotkeys(true);
        for k in Hotkey::SEARCH {
            assert!(m.host.registered.contains(&k));
        }
        m.on_foreground(false);
        assert!(!m.host.registered.contains(&Hotkey::Search3));
        m.on_foreground(true);
        assert!(m.host.registered.contains(&Hotkey::Search3));
        m.on_hotkey(Hotkey::Search3);
        assert_eq!(m.host.events.last().map(String::as_str), Some("search:3"));
        assert_eq!(
            m.host.presses, 0,
            "no item copy is allowed by a search hotkey"
        );
        m.set_search_hotkeys(false);
        assert!(!m.host.registered.contains(&Hotkey::Search1));
        m.on_foreground(false);
        m.on_foreground(true);
        assert!(!m.host.registered.contains(&Hotkey::Search1));
    }

    #[test]
    fn a_search_hotkey_held_by_another_program_is_reported() {
        let mut m = machine();
        m.host.refuse = vec![Hotkey::Search2];
        m.on_foreground(true);
        m.set_search_hotkeys(true);
        assert!(m.host.statuses.contains(&"search2:false".to_string()));
        assert!(m.host.statuses.contains(&"search1:true".to_string()));
    }

    #[test]
    fn foreground_events_are_emitted_on_change_only() {
        let mut m = machine();
        m.on_foreground(false);
        m.on_foreground(false);
        m.on_foreground(true);
        m.on_foreground(true);
        assert_eq!(m.host.events, vec!["fg:false", "fg:true"]);
    }

    #[test]
    fn press_then_release_when_d_comes_up() {
        let mut m = machine();
        m.on_foreground(true);
        m.host.events.clear();
        m.host.d_down = true;
        m.on_hotkey(Hotkey::Panel);
        assert_eq!(m.host.presses, 1);
        assert!(m.host.timer);
        assert_eq!(m.host.events, vec!["Panel:Pressed"]);
        m.on_release_tick();
        assert_eq!(m.host.events, vec!["Panel:Pressed"]); // D still down
        m.host.d_down = false;
        m.on_release_tick();
        assert_eq!(m.host.events, vec!["Panel:Pressed", "Panel:Released"]);
        assert!(!m.host.timer);
        m.on_release_tick(); // nothing held: no second release
        assert_eq!(m.host.events.len(), 2);
    }

    #[test]
    fn losing_focus_releases_every_held_key() {
        let mut m = machine();
        m.on_foreground(true);
        m.host.d_down = true;
        m.on_hotkey(Hotkey::Quick);
        m.host.events.clear();
        m.on_foreground(false);
        assert_eq!(m.host.events, vec!["fg:false", "Quick:Released"]);
        assert!(m.host.registered.is_empty());
        assert!(!m.host.timer);
        // no second release later
        m.host.d_down = false;
        m.on_release_tick();
        assert_eq!(m.host.events.len(), 2);
    }

    #[test]
    fn escape_is_registered_only_while_wanted_and_the_game_has_focus() {
        let mut m = machine();
        assert!(m.set_escape_active(true).is_ok()); // game not foreground yet: fine, registered later
        assert!(m.host.registered.is_empty());
        m.on_foreground(true);
        assert!(m.host.registered.contains(&Hotkey::Escape));
        m.set_escape_active(false).unwrap();
        assert!(!m.host.registered.contains(&Hotkey::Escape));
        m.set_escape_active(true).unwrap();
        assert!(m.host.registered.contains(&Hotkey::Escape));
        m.on_foreground(false);
        assert!(m.host.registered.is_empty());
        m.on_foreground(true); // Esc comes back with the game because it is still wanted
        assert!(m.host.registered.contains(&Hotkey::Escape));
    }

    #[test]
    fn escape_registration_failure_is_an_error_while_the_game_has_focus() {
        let mut m = machine();
        m.on_foreground(true);
        m.host.refuse = vec![Hotkey::Escape];
        assert!(m.set_escape_active(true).is_err());
        assert!(m.set_escape_active(false).is_ok());
        m.host.refuse.clear();
        assert!(m.set_escape_active(true).is_ok());
        assert!(m.host.registered.contains(&Hotkey::Escape));
    }

    #[test]
    fn shutdown_unregisters_and_releases() {
        let mut m = machine();
        m.on_foreground(true);
        m.host.d_down = true;
        m.on_hotkey(Hotkey::Quick);
        m.host.events.clear();
        m.shutdown();
        assert!(m.host.registered.is_empty());
        assert_eq!(m.host.events, vec!["Quick:Released"]);
    }

    #[test]
    fn escape_press_is_an_event_not_a_copy_permission() {
        let mut m = machine();
        m.on_foreground(true);
        m.host.events.clear();
        m.on_hotkey(Hotkey::Escape);
        assert_eq!(m.host.events, vec!["escape"]);
        assert_eq!(m.host.presses, 0);
        assert!(!m.host.timer);
    }

    #[test]
    fn a_refused_registration_is_retried_at_the_next_focus_change() {
        let mut m = machine();
        m.host.refuse = vec![Hotkey::Quick];
        m.on_foreground(true);
        assert_eq!(m.host.registered, vec![Hotkey::Panel]);
        m.host.refuse.clear();
        m.on_foreground(false);
        m.on_foreground(true);
        assert_eq!(m.host.registered, vec![Hotkey::Quick, Hotkey::Panel]);
    }

    #[test]
    fn hotkey_ids_round_trip() {
        for k in Hotkey::ALL {
            assert_eq!(Hotkey::from_id(k.id()), Some(k));
        }
        assert_eq!(Hotkey::from_id(0), None);
        assert_eq!(Hotkey::from_id(9), None);
    }

    #[test]
    fn event_payload_json() {
        let e = HotkeyEvent {
            kind: Kind::Quick,
            phase: Phase::Released,
        };
        assert_eq!(
            serde_json::to_string(&e).unwrap(),
            r#"{"kind":"quick","phase":"released"}"#
        );
    }
}
