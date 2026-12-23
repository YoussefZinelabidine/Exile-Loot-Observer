//! "Apply in game" for a stash search string: Ctrl+F opens the stash search box, Ctrl+V pastes, Enter confirms.
//! Written against the same `CopyEnv` trait as the item copy, so it runs in tests with a fake keyboard and clipboard.
//!
//! Rules (job P4-F3):
//! - only while Path of Exile is the foreground window (checked before every key batch, so a focus change in the
//!   middle stops the rest);
//! - the same 500 ms throttle and "one game action at a time" as the item copy (`CopyState::begin_game_action`);
//! - the player's clipboard is put back afterwards, unless the player copied something else meanwhile.

use serde::Serialize;

use super::copy::{read_with_retries, retry, ClipRead, CopyEnv, CopyState};
use super::keys::plan_stash_keys;

/// The game's own limit for the stash search box.
pub const MAX_SEARCH_CHARS: usize = 250;
/// Wait after Ctrl+F until the search box has the keyboard focus, and after Ctrl+V until the text is in it.
pub const BOX_WAIT_MS: u64 = 80;
/// The wait for the player's Ctrl and Alt to come up (the Ctrl+1..5 hotkeys are pressed with Ctrl held) and how often
/// it looks. ELO sends its own Ctrl: sending Ctrl+F with the player's Alt, or releasing their Ctrl under them, would
/// give the game different keys than ELO means.
pub const MODIFIER_WAIT_MS: u64 = 1000;
pub const MODIFIER_POLL_MS: u64 = 10;
/// Wait after Enter before the clipboard is put back (the game has read the pasted text by then).
pub const SETTLE_MS: u64 = 120;

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum ApplyResult {
    Ok,
    NotForeground,
    Throttled,
    /// The text is empty, too long or has control characters.
    Refused {
        detail: String,
    },
    Error {
        detail: String,
    },
}

/// A failed hotkey apply is shown to the player. Success needs no message, and "too soon" (a double press) is noise.
pub fn should_report(result: &ApplyResult) -> bool {
    !matches!(result, ApplyResult::Ok | ApplyResult::Throttled)
}

/// What may be pasted: 1..=250 characters, no control characters (no newline: it would be a second Enter).
pub fn check_search_text(text: &str) -> Result<(), String> {
    let n = text.chars().count();
    if n == 0 {
        return Err("the search is empty".into());
    }
    if n > MAX_SEARCH_CHARS {
        return Err(format!(
            "the search is {n} characters; the game allows {MAX_SEARCH_CHARS}"
        ));
    }
    if text.chars().any(char::is_control) {
        return Err("the search has control characters".into());
    }
    Ok(())
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum Previous {
    Text(String),
    Empty,
    Skip,
}

pub fn apply(state: &CopyState, env: &dyn CopyEnv, text: &str) -> ApplyResult {
    if let Err(detail) = check_search_text(text) {
        return ApplyResult::Refused { detail };
    }
    let _slot = match state.begin_game_action(env.now_ms()) {
        Ok(g) => g,
        Err(_) => return ApplyResult::Throttled,
    };
    if !env.is_game_foreground() {
        return ApplyResult::NotForeground;
    }

    // The player may still hold the hotkey's Ctrl (or Alt): wait until it is up, then ELO sends its own.
    let waited_from = env.now_ms();
    while env.ctrl_down() || env.alt_down() {
        if env.now_ms().saturating_sub(waited_from) >= MODIFIER_WAIT_MS {
            return ApplyResult::Refused {
                detail: "release Ctrl and Alt".into(),
            };
        }
        env.sleep_ms(MODIFIER_POLL_MS);
    }

    let previous = match read_with_retries(env) {
        ClipRead::Text(t) => Previous::Text(t),
        ClipRead::Empty => Previous::Empty,
        ClipRead::NotText | ClipRead::Locked => Previous::Skip,
    };
    let Some(own_seq) = retry(env, |e| e.write_clipboard(text)) else {
        return ApplyResult::Error {
            detail: "the clipboard is locked by another program".into(),
        };
    };

    let [find, paste, enter] = plan_stash_keys(env.shift_down(), false);
    let mut outcome = ApplyResult::Ok;
    for (i, batch) in [find, paste, enter].iter().enumerate() {
        if i > 0 && !env.is_game_foreground() {
            outcome = ApplyResult::NotForeground;
            break;
        }
        if let Err(detail) = env.send_keys(batch) {
            outcome = ApplyResult::Error { detail };
            break;
        }
        if i < 2 {
            env.sleep_ms(BOX_WAIT_MS);
        }
    }
    env.sleep_ms(SETTLE_MS);

    // Put the player's clipboard back, but only if it still holds ELO's own text.
    if env.clipboard_sequence() == own_seq
        || matches!(env.read_clipboard(), ClipRead::Text(t) if t == text)
    {
        match &previous {
            Previous::Text(p) => {
                let _ = retry(env, |e| e.write_clipboard(p));
            }
            Previous::Empty => {
                let _ = retry(env, |e| e.clear_clipboard());
            }
            Previous::Skip => {}
        }
    }
    outcome
}

#[cfg(test)]
mod tests {
    use std::cell::{Cell, RefCell};

    use super::*;
    use crate::overlay::keys::KeyAction::{self, *};

    struct Fake {
        now: Cell<u64>,
        clip: RefCell<ClipRead>,
        seq: Cell<u32>,
        foreground: Cell<bool>,
        /// Lose the foreground after this many key batches have been sent.
        lose_focus_after: Cell<Option<usize>>,
        shift: Cell<bool>,
        ctrl: Cell<bool>,
        /// The player's Ctrl is held until this time (`None` = as long as `ctrl` says).
        ctrl_until: Cell<Option<u64>>,
        batches: RefCell<Vec<Vec<KeyAction>>>,
        /// The clipboard text at the moment each batch was sent.
        clip_at_send: RefCell<Vec<ClipRead>>,
        /// A write by someone else at the next sleep.
        player_copy: RefCell<Option<String>>,
        locked_writes: Cell<u32>,
    }

    impl Fake {
        fn new(clip: ClipRead) -> Self {
            Fake {
                now: Cell::new(10_000),
                clip: RefCell::new(clip),
                seq: Cell::new(1),
                foreground: Cell::new(true),
                lose_focus_after: Cell::new(None),
                shift: Cell::new(false),
                ctrl: Cell::new(false),
                ctrl_until: Cell::new(None),
                batches: RefCell::new(vec![]),
                clip_at_send: RefCell::new(vec![]),
                player_copy: RefCell::new(None),
                locked_writes: Cell::new(0),
            }
        }
    }

    impl CopyEnv for Fake {
        fn now_ms(&self) -> u64 {
            self.now.get()
        }
        fn sleep_ms(&self, ms: u64) {
            self.now.set(self.now.get() + ms);
            if let Some(t) = self.player_copy.borrow_mut().take() {
                self.seq.set(self.seq.get() + 1);
                *self.clip.borrow_mut() = ClipRead::Text(t);
            }
        }
        fn read_clipboard(&self) -> ClipRead {
            self.clip.borrow().clone()
        }
        fn write_clipboard(&self, text: &str) -> Option<u32> {
            if self.locked_writes.get() > 0 {
                self.locked_writes.set(self.locked_writes.get() - 1);
                return None;
            }
            self.seq.set(self.seq.get() + 1);
            *self.clip.borrow_mut() = ClipRead::Text(text.to_string());
            Some(self.seq.get())
        }
        fn clear_clipboard(&self) -> Option<u32> {
            self.seq.set(self.seq.get() + 1);
            *self.clip.borrow_mut() = ClipRead::Empty;
            Some(self.seq.get())
        }
        fn clipboard_sequence(&self) -> u32 {
            self.seq.get()
        }
        fn is_game_foreground(&self) -> bool {
            self.foreground.get()
        }
        fn shift_down(&self) -> bool {
            self.shift.get()
        }
        fn ctrl_down(&self) -> bool {
            self.ctrl.get() && self.ctrl_until.get().is_none_or(|t| self.now.get() < t)
        }
        fn send_keys(&self, actions: &[KeyAction]) -> Result<(), String> {
            self.batches.borrow_mut().push(actions.to_vec());
            self.clip_at_send
                .borrow_mut()
                .push(self.clip.borrow().clone());
            if self.lose_focus_after.get() == Some(self.batches.borrow().len()) {
                self.foreground.set(false);
            }
            Ok(())
        }
    }

    const SEARCH: &str = "\"o maximum life$|fire res\"";

    #[test]
    fn find_paste_enter_with_the_search_on_the_clipboard_and_the_old_clipboard_back() {
        let env = Fake::new(ClipRead::Text("my notes".into()));
        let state = CopyState::default();
        assert_eq!(apply(&state, &env, SEARCH), ApplyResult::Ok);
        assert_eq!(
            *env.batches.borrow(),
            vec![
                vec![CtrlDown, FDown, FUp, CtrlUp],
                vec![CtrlDown, ADown, AUp, VDown, VUp, CtrlUp],
                vec![EnterDown, EnterUp],
            ]
        );
        for c in env.clip_at_send.borrow().iter() {
            assert_eq!(
                *c,
                ClipRead::Text(SEARCH.into()),
                "the search is on the clipboard for every batch"
            );
        }
        assert_eq!(*env.clip.borrow(), ClipRead::Text("my notes".into()));
    }

    #[test]
    fn an_empty_clipboard_is_restored_as_empty() {
        let env = Fake::new(ClipRead::Empty);
        assert_eq!(apply(&CopyState::default(), &env, SEARCH), ApplyResult::Ok);
        assert_eq!(*env.clip.borrow(), ClipRead::Empty);
    }

    #[test]
    fn nothing_is_sent_while_the_game_is_not_in_front() {
        let env = Fake::new(ClipRead::Text("x".into()));
        env.foreground.set(false);
        assert_eq!(
            apply(&CopyState::default(), &env, SEARCH),
            ApplyResult::NotForeground
        );
        assert!(env.batches.borrow().is_empty());
        assert_eq!(
            *env.clip.borrow(),
            ClipRead::Text("x".into()),
            "the clipboard was not touched"
        );
    }

    #[test]
    fn losing_the_game_in_the_middle_stops_the_rest_and_restores_the_clipboard() {
        let env = Fake::new(ClipRead::Text("x".into()));
        env.lose_focus_after.set(Some(1));
        assert_eq!(
            apply(&CopyState::default(), &env, SEARCH),
            ApplyResult::NotForeground
        );
        assert_eq!(env.batches.borrow().len(), 1, "only Ctrl+F went out");
        assert_eq!(*env.clip.borrow(), ClipRead::Text("x".into()));
    }

    #[test]
    fn throttled_like_the_item_copy() {
        let env = Fake::new(ClipRead::Empty);
        let state = CopyState::default();
        assert_eq!(apply(&state, &env, SEARCH), ApplyResult::Ok);
        // the flow itself took ~280 ms: a second one right after is still inside the 500 ms window
        assert_eq!(apply(&state, &env, SEARCH), ApplyResult::Throttled);
        env.now.set(10_000 + 600);
        assert_eq!(apply(&state, &env, SEARCH), ApplyResult::Ok);
    }

    #[test]
    fn shift_is_released_first_and_elo_sends_its_own_ctrl() {
        let env = Fake::new(ClipRead::Empty);
        env.shift.set(true);
        assert_eq!(apply(&CopyState::default(), &env, SEARCH), ApplyResult::Ok);
        assert_eq!(
            env.batches.borrow()[0],
            vec![ShiftUp, CtrlDown, FDown, FUp, CtrlUp]
        );
    }

    #[test]
    fn waits_for_the_players_ctrl_to_come_up_and_then_sends_its_own() {
        let env = Fake::new(ClipRead::Text("mine".into()));
        env.ctrl.set(true);
        env.ctrl_until.set(Some(10_000 + 300)); // the player lets go after 300 ms
        assert_eq!(apply(&CopyState::default(), &env, SEARCH), ApplyResult::Ok);
        assert!(env.now.get() >= 10_300);
        assert_eq!(env.batches.borrow()[0], vec![CtrlDown, FDown, FUp, CtrlUp]);
        assert_eq!(*env.clip.borrow(), ClipRead::Text("mine".into()));
    }

    #[test]
    fn a_ctrl_that_stays_down_refuses_and_touches_nothing() {
        let env = Fake::new(ClipRead::Text("mine".into()));
        env.ctrl.set(true);
        assert_eq!(
            apply(&CopyState::default(), &env, SEARCH),
            ApplyResult::Refused {
                detail: "release Ctrl and Alt".into()
            }
        );
        assert!(env.batches.borrow().is_empty());
        assert_eq!(*env.clip.borrow(), ClipRead::Text("mine".into()));
        assert!(
            env.now.get() - 10_000 <= MODIFIER_WAIT_MS + MODIFIER_POLL_MS,
            "it gave up after about a second"
        );
    }

    #[test]
    fn something_the_player_copied_meanwhile_is_never_overwritten() {
        let env = Fake::new(ClipRead::Text("old".into()));
        *env.player_copy.borrow_mut() = Some("fresh copy".into());
        assert_eq!(apply(&CopyState::default(), &env, SEARCH), ApplyResult::Ok);
        assert_eq!(*env.clip.borrow(), ClipRead::Text("fresh copy".into()));
    }

    #[test]
    fn a_locked_clipboard_is_retried_and_then_reported() {
        let env = Fake::new(ClipRead::Empty);
        env.locked_writes.set(2);
        assert_eq!(apply(&CopyState::default(), &env, SEARCH), ApplyResult::Ok);
        let env = Fake::new(ClipRead::Empty);
        env.locked_writes.set(99);
        assert!(matches!(
            apply(&CopyState::default(), &env, SEARCH),
            ApplyResult::Error { .. }
        ));
        assert!(env.batches.borrow().is_empty());
    }

    #[test]
    fn failures_are_reported_but_not_success_or_a_double_press() {
        assert!(!should_report(&ApplyResult::Ok));
        assert!(!should_report(&ApplyResult::Throttled));
        assert!(should_report(&ApplyResult::NotForeground));
        assert!(should_report(&ApplyResult::Refused { detail: "x".into() }));
        assert!(should_report(&ApplyResult::Error { detail: "x".into() }));
        let v = serde_json::to_value(ApplyResult::Refused {
            detail: "release Ctrl and Alt".into(),
        })
        .unwrap();
        assert_eq!(v["status"], "refused");
        assert_eq!(v["detail"], "release Ctrl and Alt");
    }

    #[test]
    fn refuses_bad_text_before_touching_anything() {
        let env = Fake::new(ClipRead::Empty);
        let state = CopyState::default();
        for bad in ["".to_string(), "a\nb".to_string(), "x".repeat(251)] {
            assert!(matches!(
                apply(&state, &env, &bad),
                ApplyResult::Refused { .. }
            ));
        }
        assert!(env.batches.borrow().is_empty());
        assert_eq!(apply(&state, &env, &"x".repeat(250)), ApplyResult::Ok);
    }
}
