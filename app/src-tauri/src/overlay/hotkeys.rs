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

/// The three global keys ELO ever registers.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Hotkey {
    Quick,
    Panel,
    /// Esc, only while the panel is open.
    Escape,
}

impl Hotkey {
    pub const ALL: [Hotkey; 3] = [Hotkey::Quick, Hotkey::Panel, Hotkey::Escape];
    pub fn id(self) -> i32 {
        match self {
            Hotkey::Quick => 1,
            Hotkey::Panel => 2,
            Hotkey::Escape => 3,
        }
    }
    pub fn from_id(id: i32) -> Option<Hotkey> {
        Hotkey::ALL.into_iter().find(|h| h.id() == id)
    }
    fn index(self) -> usize {
        self.id() as usize - 1
    }
}

/// What the machine needs from the outside.
pub trait HotkeyHost {
    fn register(&mut self, key: Hotkey) -> bool;
    fn unregister(&mut self, key: Hotkey);
    /// The physical D key (main key of both hotkeys) is down.
    fn main_key_down(&mut self) -> bool;
    fn emit_hotkey(&mut self, event: HotkeyEvent);
    fn emit_escape(&mut self);
    fn emit_foreground(&mut self, is_game: bool);
    /// A hotkey press happened (allows one copy for one second).
    fn note_press(&mut self);
    /// Start or stop the short timer that watches for the release.
    fn set_release_timer(&mut self, on: bool);
}

pub struct HotkeyMachine<H: HotkeyHost> {
    pub host: H,
    game_foreground: Option<bool>,
    escape_wanted: bool,
    registered: [bool; 3],
    held: Vec<Kind>,
}

impl<H: HotkeyHost> HotkeyMachine<H> {
    pub fn new(host: H) -> Self {
        HotkeyMachine {
            host,
            game_foreground: None,
            escape_wanted: false,
            registered: [false; 3],
            held: Vec::new(),
        }
    }

    /// Registers `key` unless it is registered already. Returns whether it is registered afterwards.
    fn register(&mut self, key: Hotkey) -> bool {
        if !self.registered[key.index()] {
            self.registered[key.index()] = self.host.register(key);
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

    /// The release timer fired: once D is up, every held hotkey is released.
    pub fn on_release_tick(&mut self) {
        if self.held.is_empty() {
            self.host.set_release_timer(false);
            return;
        }
        if !self.host.main_key_down() {
            self.release_all();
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
        fn main_key_down(&mut self) -> bool {
            self.d_down
        }
        fn emit_hotkey(&mut self, e: HotkeyEvent) {
            self.events.push(format!("{:?}:{:?}", e.kind, e.phase));
        }
        fn emit_escape(&mut self) {
            self.events.push("escape".into());
        }
        fn emit_foreground(&mut self, is_game: bool) {
            self.events.push(format!("fg:{is_game}"));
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
        assert_eq!(Hotkey::from_id(4), None);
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
