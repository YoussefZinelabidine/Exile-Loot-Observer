//! The copy flow of `overlay_copy_item` (OVERLAY.md, steps 1 to 10), written against the small `CopyEnv` trait so
//! it runs in tests with a fake clipboard, fake keyboard and fake clock. The real environment is in `mod.rs`.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;

use serde::Serialize;

use super::item_text::looks_like_item_text;
use super::keys::{plan_copy_keys_alt, KeyAction};

/// Less than this since the last Ctrl+C was sent: `throttled`.
pub const THROTTLE_MS: u64 = 500;
/// A hotkey press can be used for one copy within this time.
pub const PRESS_VALID_MS: u64 = 1000;
/// Clipboard poll interval and total wait for item text (from the moment Ctrl+C was sent).
pub const POLL_MS: u64 = 20;
pub const WAIT_MS: u64 = 500;
/// The late watch keeps looking until this long after Ctrl+C was sent.
pub const LATE_WATCH_UNTIL_MS: u64 = 800;
/// Clipboard operations that fail because another process holds the clipboard are retried.
pub const CLIPBOARD_TRIES: u32 = 5;
pub const CLIPBOARD_RETRY_MS: u64 = 20;

/// What the clipboard holds right now.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ClipRead {
    Text(String),
    /// No data at all.
    Empty,
    /// Data, but no text (image, files, ...).
    NotText,
    /// Could not be opened (another process holds it).
    Locked,
}

/// The result sent to the web layer: `{ status: "ok", text } | { status: "no_text" | ..., detail? }`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum CopyResult {
    Ok {
        text: String,
    },
    NoText {
        #[serde(skip_serializing_if = "Option::is_none")]
        detail: Option<String>,
    },
    NotForeground {
        #[serde(skip_serializing_if = "Option::is_none")]
        detail: Option<String>,
    },
    Throttled {
        #[serde(skip_serializing_if = "Option::is_none")]
        detail: Option<String>,
    },
    Error {
        #[serde(skip_serializing_if = "Option::is_none")]
        detail: Option<String>,
    },
}

fn detail(s: &str) -> Option<String> {
    Some(s.to_string())
}

/// Everything the flow needs from the outside world.
pub trait CopyEnv {
    /// Monotonic milliseconds.
    fn now_ms(&self) -> u64;
    fn sleep_ms(&self, ms: u64);
    fn read_clipboard(&self) -> ClipRead;
    /// Writes text. Returns the clipboard sequence number right after the write (read while the clipboard was
    /// still open, so nobody else's write can be mistaken for ELO's), or `None` if it failed.
    fn write_clipboard(&self, text: &str) -> Option<u32>;
    /// Empties the clipboard. Same return value as `write_clipboard`.
    fn clear_clipboard(&self) -> Option<u32>;
    /// The clipboard sequence number (`GetClipboardSequenceNumber`): changes with every clipboard write by anyone.
    fn clipboard_sequence(&self) -> u32;
    /// The strict check: the foreground window belongs to a Path of Exile process.
    fn is_game_foreground(&self) -> bool;
    fn shift_down(&self) -> bool;
    fn ctrl_down(&self) -> bool;
    /// A hotkey with Alt is held (default: no, for environments without Alt hotkeys).
    fn alt_down(&self) -> bool {
        false
    }
    fn send_keys(&self, actions: &[KeyAction]) -> Result<(), String>;
}

/// What the player's clipboard held before the copy.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Previous {
    Text(String),
    Empty,
    /// Not text or not readable: never restored.
    Skip,
}

#[derive(Default)]
struct Inner {
    /// Time of the last `SendInput` of a Ctrl+C.
    last_send_ms: Option<u64>,
    /// Time of the last hotkey press and whether a copy already used it.
    press: Option<(u64, bool)>,
}

/// State shared between the hotkey thread (which records presses) and the copy command.
#[derive(Default)]
pub struct CopyState {
    running: AtomicBool,
    inner: Mutex<Inner>,
}

pub struct RunningGuard<'a>(&'a AtomicBool);
impl Drop for RunningGuard<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

impl CopyState {
    /// A hotkey press event arrived (Ctrl+D or Ctrl+Shift+D). It allows one copy within `PRESS_VALID_MS`.
    pub fn record_press(&self, now_ms: u64) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).press = Some((now_ms, false));
    }

    /// "Apply in game" shares the item copy's throttle and its "one game action at a time" rule: the game
    /// disconnects players who send too many actions. Returns a guard that holds the slot, or `Err` with the reason.
    pub fn begin_game_action(&self, now_ms: u64) -> Result<RunningGuard<'_>, &'static str> {
        if self
            .running
            .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .is_err()
        {
            return Err("another game action is running");
        }
        let guard = RunningGuard(&self.running);
        let mut inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if inner
            .last_send_ms
            .is_some_and(|t| now_ms.saturating_sub(t) < THROTTLE_MS)
        {
            return Err("too soon after the last game action");
        }
        inner.last_send_ms = Some(now_ms);
        Ok(guard)
    }

    /// Runs the whole flow. Returns only after the late watch (step 10), so a second copy cannot start before.
    pub fn run(&self, env: &dyn CopyEnv, restore: bool) -> CopyResult {
        // 1. already running (including the late-restore watch)
        if self
            .running
            .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .is_err()
        {
            return CopyResult::Throttled {
                detail: detail("a copy is running"),
            };
        }
        let _guard = RunningGuard(&self.running);

        // 2. throttle, 3. unused hotkey press (the press is only used up when the throttle passed)
        {
            let mut inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            let now = env.now_ms();
            if inner
                .last_send_ms
                .is_some_and(|t| now.saturating_sub(t) < THROTTLE_MS)
            {
                return CopyResult::Throttled { detail: None };
            }
            match inner.press {
                Some((at, false)) if now.saturating_sub(at) <= PRESS_VALID_MS => {
                    inner.press = Some((at, true))
                }
                _ => {
                    return CopyResult::Error {
                        detail: detail("not allowed: no recent hotkey press"),
                    };
                }
            }
        }

        // 4. save the clipboard; clear it only if it holds item text
        let previous = match read_with_retries(env) {
            ClipRead::Text(t) => Previous::Text(t),
            ClipRead::Empty => Previous::Empty,
            ClipRead::NotText | ClipRead::Locked => Previous::Skip,
        };
        let cleared = matches!(&previous, Previous::Text(t) if looks_like_item_text(t));
        // The sequence number after ELO's own last write: item text counts as the game's copy only when the
        // sequence number differs from it (an old item that is still, or again, on the clipboard never does).
        let mut own_seq = env.clipboard_sequence();
        if cleared {
            match retry(env, |e| e.clear_clipboard()) {
                Some(seq) => own_seq = seq,
                None => {
                    return CopyResult::Error {
                        detail: detail("the clipboard is locked by another program"),
                    };
                }
            }
        }

        // 5. strict foreground check right before the keystroke; refused: undo the clear
        if !env.is_game_foreground() {
            if cleared {
                restore_clipboard(env, &previous);
            }
            return CopyResult::NotForeground { detail: None };
        }

        // 6. stamp the throttle time, 7. one Ctrl+C
        let sent_at = env.now_ms();
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .last_send_ms = Some(sent_at);
        let keys = plan_copy_keys_alt(env.shift_down(), env.alt_down(), env.ctrl_down());
        if let Err(e) = env.send_keys(&keys) {
            // Nothing was copied: undo step 4 whatever the `restore` setting says.
            restore_clipboard(env, &previous);
            return CopyResult::Error { detail: Some(e) };
        }

        // 8. poll up to WAIT_MS for item text
        let mut found: Option<String> = None;
        loop {
            // Open the clipboard only when something wrote to it since ELO's own last write.
            if env.clipboard_sequence() != own_seq {
                if let ClipRead::Text(t) = env.read_clipboard() {
                    if looks_like_item_text(&t) {
                        found = Some(t);
                        break;
                    }
                }
            }
            if env.now_ms().saturating_sub(sent_at) >= WAIT_MS {
                break;
            }
            env.sleep_ms(POLL_MS);
        }

        // 9. restore the player's clipboard
        if restore {
            if let Some(seq) = restore_clipboard(env, &previous) {
                own_seq = seq; // ELO's own write is not the game's copy
            }
        }
        if let Some(text) = found {
            return CopyResult::Ok { text };
        }

        // 10. late watch: the game's late copy would otherwise leave an item on the clipboard
        while env.now_ms().saturating_sub(sent_at) < LATE_WATCH_UNTIL_MS {
            env.sleep_ms(POLL_MS);
            if env.clipboard_sequence() != own_seq {
                if let ClipRead::Text(t) = env.read_clipboard() {
                    if looks_like_item_text(&t) {
                        if restore {
                            restore_clipboard(env, &previous);
                        }
                        break;
                    }
                }
            }
        }
        CopyResult::NoText { detail: None }
    }
}

/// Runs `op` up to `CLIPBOARD_TRIES` times, `CLIPBOARD_RETRY_MS` apart, until it succeeds.
pub(super) fn retry(env: &dyn CopyEnv, op: impl Fn(&dyn CopyEnv) -> Option<u32>) -> Option<u32> {
    for attempt in 0..CLIPBOARD_TRIES {
        if attempt > 0 {
            env.sleep_ms(CLIPBOARD_RETRY_MS);
        }
        if let Some(seq) = op(env) {
            return Some(seq);
        }
    }
    None
}

pub(super) fn read_with_retries(env: &dyn CopyEnv) -> ClipRead {
    let mut last = ClipRead::Locked;
    for attempt in 0..CLIPBOARD_TRIES {
        if attempt > 0 {
            env.sleep_ms(CLIPBOARD_RETRY_MS);
        }
        last = env.read_clipboard();
        if last != ClipRead::Locked {
            break;
        }
    }
    last
}

/// Puts the player's previous clipboard text back (step 9), unless that would overwrite something the player
/// copied meanwhile. Only an item text (the game's copy) or an empty clipboard is replaced. A locked clipboard is
/// retried a few times.
/// Returns the sequence number after ELO's own write, or `None` if nothing was written.
fn restore_clipboard(env: &dyn CopyEnv, previous: &Previous) -> Option<u32> {
    if *previous == Previous::Skip {
        return None;
    }
    for attempt in 0..CLIPBOARD_TRIES {
        if attempt > 0 {
            env.sleep_ms(CLIPBOARD_RETRY_MS);
        }
        match env.read_clipboard() {
            ClipRead::Locked => continue,
            // The player copied an image or files meanwhile: leave it.
            ClipRead::NotText => return None,
            ClipRead::Text(now) => {
                if matches!(previous, Previous::Text(p) if *p == now) {
                    return None; // already back
                }
                if !looks_like_item_text(&now) {
                    return None; // other text the player copied meanwhile: never overwrite
                }
            }
            ClipRead::Empty => {
                if *previous == Previous::Empty {
                    return None;
                }
            }
        }
        let written = match previous {
            Previous::Text(p) => env.write_clipboard(p),
            Previous::Empty => env.clear_clipboard(),
            Previous::Skip => return None,
        };
        if written.is_some() {
            return written;
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use std::cell::{Cell, RefCell};

    use super::*;
    use crate::overlay::keys::KeyAction::*;

    const ITEM: &str = "Item Class: Rings\nRarity: Rare\nDoom Loop\n--------\nItem Level: 80\n";
    const OLD_ITEM: &str =
        "Item Class: Boots\nRarity: Magic\nSwift Boots\n--------\nItem Level: 50\n";

    #[derive(Clone, Debug, PartialEq)]
    enum Clip {
        Text(String),
        Empty,
        Image,
    }

    struct Fake {
        now: Cell<u64>,
        clip: RefCell<Clip>,
        /// (time, text): the game's clipboard write.
        game_reply: RefCell<Option<(u64, String)>>,
        /// (time, text): the player copies something.
        player_copy: RefCell<Option<(u64, String)>>,
        foreground: Cell<bool>,
        shift: Cell<bool>,
        ctrl: Cell<bool>,
        keys: RefCell<Vec<Vec<KeyAction>>>,
        key_sent_at: Cell<Option<u64>>,
        game_replied: Cell<bool>,
        /// The next N clipboard reads / writes report "locked".
        locked_reads: Cell<u32>,
        locked_writes: Cell<u32>,
        writes: RefCell<Vec<String>>,
        seq: Cell<u32>,
        reads: Cell<u32>,
        fail_send: Cell<bool>,
    }

    impl Fake {
        fn new(clip: Clip) -> Self {
            Fake {
                now: Cell::new(10_000),
                clip: RefCell::new(clip),
                game_reply: RefCell::new(None),
                player_copy: RefCell::new(None),
                foreground: Cell::new(true),
                shift: Cell::new(false),
                ctrl: Cell::new(true),
                keys: RefCell::new(vec![]),
                key_sent_at: Cell::new(None),
                game_replied: Cell::new(false),
                locked_reads: Cell::new(0),
                locked_writes: Cell::new(0),
                writes: RefCell::new(vec![]),
                seq: Cell::new(1),
                reads: Cell::new(0),
                fail_send: Cell::new(false),
            }
        }
        /// The game answers `delay` ms after the keystroke.
        fn reply_after(&self, delay: u64, text: &str) {
            *self.game_reply.borrow_mut() = Some((delay, text.to_string()));
        }
        fn apply_timed(&self) {
            let now = self.now.get();
            if let (Some(sent), Some((delay, text))) =
                (self.key_sent_at.get(), self.game_reply.borrow().clone())
            {
                if now >= sent + delay && !self.game_replied.get() {
                    self.game_replied.set(true);
                    self.seq.set(self.seq.get() + 1);
                    *self.clip.borrow_mut() = Clip::Text(text);
                }
            }
            let pc = self.player_copy.borrow().clone();
            if let Some((at, text)) = pc {
                if now >= at {
                    self.seq.set(self.seq.get() + 1);
                    *self.clip.borrow_mut() = Clip::Text(text);
                    *self.player_copy.borrow_mut() = None;
                }
            }
        }
        fn text(&self) -> Option<String> {
            match &*self.clip.borrow() {
                Clip::Text(t) => Some(t.clone()),
                _ => None,
            }
        }
    }

    impl CopyEnv for Fake {
        fn now_ms(&self) -> u64 {
            self.now.get()
        }
        fn sleep_ms(&self, ms: u64) {
            self.now.set(self.now.get() + ms);
            self.apply_timed();
        }
        fn read_clipboard(&self) -> ClipRead {
            self.reads.set(self.reads.get() + 1);
            self.apply_timed();
            if self.locked_reads.get() > 0 {
                self.locked_reads.set(self.locked_reads.get() - 1);
                return ClipRead::Locked;
            }
            match &*self.clip.borrow() {
                Clip::Text(t) => ClipRead::Text(t.clone()),
                Clip::Empty => ClipRead::Empty,
                Clip::Image => ClipRead::NotText,
            }
        }
        fn write_clipboard(&self, text: &str) -> Option<u32> {
            if self.locked_writes.get() > 0 {
                self.locked_writes.set(self.locked_writes.get() - 1);
                return None;
            }
            self.seq.set(self.seq.get() + 1);
            self.writes.borrow_mut().push(format!("write:{text}"));
            *self.clip.borrow_mut() = Clip::Text(text.to_string());
            Some(self.seq.get())
        }
        fn clear_clipboard(&self) -> Option<u32> {
            if self.locked_writes.get() > 0 {
                self.locked_writes.set(self.locked_writes.get() - 1);
                return None;
            }
            self.seq.set(self.seq.get() + 1);
            self.writes.borrow_mut().push("clear".into());
            *self.clip.borrow_mut() = Clip::Empty;
            Some(self.seq.get())
        }
        fn clipboard_sequence(&self) -> u32 {
            self.apply_timed();
            self.seq.get()
        }
        fn is_game_foreground(&self) -> bool {
            self.foreground.get()
        }
        fn shift_down(&self) -> bool {
            self.shift.get()
        }
        fn ctrl_down(&self) -> bool {
            self.ctrl.get()
        }
        fn send_keys(&self, actions: &[KeyAction]) -> Result<(), String> {
            if self.fail_send.get() {
                return Err("SendInput failed".into());
            }
            self.keys.borrow_mut().push(actions.to_vec());
            self.key_sent_at.set(Some(self.now.get()));
            self.game_replied.set(false);
            Ok(())
        }
    }

    fn pressed(state: &CopyState, env: &Fake) {
        state.record_press(env.now.get());
    }

    #[test]
    fn happy_path_reads_the_item_and_restores_the_players_text() {
        let env = Fake::new(Clip::Text("player text".into()));
        env.reply_after(60, ITEM);
        let state = CopyState::default();
        pressed(&state, &env);
        let r = state.run(&env, true);
        assert_eq!(r, CopyResult::Ok { text: ITEM.into() });
        assert_eq!(env.text().as_deref(), Some("player text"));
        assert_eq!(env.keys.borrow().len(), 1);
        assert_eq!(env.keys.borrow()[0], vec![CDown, CUp]);
    }

    #[test]
    fn restore_false_leaves_the_item_on_the_clipboard() {
        let env = Fake::new(Clip::Text("player text".into()));
        env.reply_after(40, ITEM);
        let state = CopyState::default();
        pressed(&state, &env);
        assert!(matches!(state.run(&env, false), CopyResult::Ok { .. }));
        assert_eq!(env.text().as_deref(), Some(ITEM));
    }

    #[test]
    fn no_recent_hotkey_press_sends_nothing() {
        let env = Fake::new(Clip::Text("x".into()));
        let state = CopyState::default();
        let r = state.run(&env, true);
        assert_eq!(
            r,
            CopyResult::Error {
                detail: Some("not allowed: no recent hotkey press".into())
            }
        );
        assert!(env.keys.borrow().is_empty());
        assert!(env.writes.borrow().is_empty());
    }

    #[test]
    fn a_press_is_used_once_and_expires_after_one_second() {
        let env = Fake::new(Clip::Empty);
        env.reply_after(10, ITEM);
        let state = CopyState::default();
        pressed(&state, &env);
        assert!(matches!(state.run(&env, true), CopyResult::Ok { .. }));
        env.now.set(env.now.get() + 600); // past the throttle
        assert!(matches!(state.run(&env, true), CopyResult::Error { .. })); // press already used
        pressed(&state, &env);
        env.now.set(env.now.get() + 1001);
        assert!(matches!(state.run(&env, true), CopyResult::Error { .. })); // too old
        assert_eq!(env.keys.borrow().len(), 1);
    }

    #[test]
    fn throttle_500ms_after_the_last_keystroke() {
        let env = Fake::new(Clip::Empty);
        env.reply_after(10, ITEM);
        let state = CopyState::default();
        pressed(&state, &env);
        assert!(matches!(state.run(&env, true), CopyResult::Ok { .. }));
        // The first call returned ~20 ms after the keystroke; a new press right away is throttled and keeps its press.
        pressed(&state, &env);
        assert_eq!(
            state.run(&env, true),
            CopyResult::Throttled { detail: None }
        );
        env.now.set(env.now.get() + 500);
        // The press was not used by the throttled call (and is still within 1 s? it is 500 ms old).
        assert!(matches!(state.run(&env, true), CopyResult::Ok { .. }));
        assert_eq!(env.keys.borrow().len(), 2);
    }

    #[test]
    fn already_running_is_throttled() {
        let env = Fake::new(Clip::Empty);
        let state = CopyState::default();
        state.running.store(true, Ordering::SeqCst);
        assert_eq!(
            state.run(&env, true),
            CopyResult::Throttled {
                detail: Some("a copy is running".into())
            }
        );
        // and the flag stays up: it belongs to the other call
        assert!(state.running.load(Ordering::SeqCst));
    }

    #[test]
    fn running_flag_is_released_after_every_outcome() {
        let env = Fake::new(Clip::Empty);
        let state = CopyState::default();
        let _ = state.run(&env, true); // error: no press
        assert!(!state.running.load(Ordering::SeqCst));
        pressed(&state, &env);
        let _ = state.run(&env, true); // no_text
        assert!(!state.running.load(Ordering::SeqCst));
    }

    #[test]
    fn only_item_text_is_cleared_other_text_is_left_alone() {
        // item text on the clipboard: cleared before the copy
        let env = Fake::new(Clip::Text(OLD_ITEM.into()));
        env.reply_after(100, ITEM);
        let state = CopyState::default();
        pressed(&state, &env);
        assert!(matches!(state.run(&env, true), CopyResult::Ok { .. }));
        assert_eq!(
            env.writes.borrow().first().map(String::as_str),
            Some("clear")
        );
        assert_eq!(env.text().as_deref(), Some(OLD_ITEM)); // restored

        // other text: never cleared
        let env = Fake::new(Clip::Text("shopping list".into()));
        env.reply_after(100, ITEM);
        let state = CopyState::default();
        pressed(&state, &env);
        assert!(matches!(state.run(&env, true), CopyResult::Ok { .. }));
        assert!(!env.writes.borrow().iter().any(|w| w == "clear"));
        assert_eq!(env.text().as_deref(), Some("shopping list"));
    }

    #[test]
    fn non_text_clipboard_is_not_touched_and_not_restored() {
        let env = Fake::new(Clip::Image);
        env.reply_after(50, ITEM);
        let state = CopyState::default();
        pressed(&state, &env);
        // the game's text replaces the image (that is what a real copy does); we cannot bring the image back
        assert!(matches!(state.run(&env, true), CopyResult::Ok { .. }));
        assert!(!env
            .writes
            .borrow()
            .iter()
            .any(|w| w.starts_with("write:") || w == "clear"));
    }

    #[test]
    fn unreadable_clipboard_is_remembered_and_never_restored() {
        let env = Fake::new(Clip::Text(OLD_ITEM.into()));
        env.locked_reads.set(CLIPBOARD_TRIES); // every try of step 4 fails
        env.reply_after(50, ITEM);
        let state = CopyState::default();
        pressed(&state, &env);
        // the player's old item is still on the clipboard and readable at poll time: it is never the result
        assert_eq!(state.run(&env, true), CopyResult::Ok { text: ITEM.into() });
        assert!(!env
            .writes
            .borrow()
            .iter()
            .any(|w| w == "clear" || w.starts_with("write:")));

        // and when the game never answers, the result is no_text, not the old item
        let env = Fake::new(Clip::Text(OLD_ITEM.into()));
        env.locked_reads.set(CLIPBOARD_TRIES);
        let state = CopyState::default();
        pressed(&state, &env);
        assert_eq!(state.run(&env, true), CopyResult::NoText { detail: None });
        assert_eq!(env.text().as_deref(), Some(OLD_ITEM));
    }

    #[test]
    fn restored_old_item_does_not_end_the_late_watch() {
        let env = Fake::new(Clip::Text(OLD_ITEM.into()));
        env.reply_after(650, ITEM); // inside the late watch
        let state = CopyState::default();
        pressed(&state, &env);
        assert_eq!(state.run(&env, true), CopyResult::NoText { detail: None });
        // the game's late copy was replaced by the player's old item again, and the watch ran to its end
        assert_eq!(env.text().as_deref(), Some(OLD_ITEM));
        assert!(env.game_replied.get());
    }

    #[test]
    fn the_clipboard_is_not_opened_while_nothing_changed() {
        let env = Fake::new(Clip::Text("player text".into()));
        let state = CopyState::default();
        pressed(&state, &env);
        assert_eq!(state.run(&env, true), CopyResult::NoText { detail: None });
        // one read to save the clipboard, a few for the restore, none per 20 ms poll of the 800 ms watch
        assert!(env.reads.get() <= 3, "{} reads", env.reads.get());
    }

    #[test]
    fn a_failed_send_undoes_the_clear_even_without_restore() {
        let env = Fake::new(Clip::Text(OLD_ITEM.into()));
        env.fail_send.set(true);
        let state = CopyState::default();
        pressed(&state, &env);
        assert!(matches!(state.run(&env, false), CopyResult::Error { .. }));
        assert_eq!(env.text().as_deref(), Some(OLD_ITEM));
    }

    #[test]
    fn none_details_are_not_serialized() {
        let json = |r: CopyResult| serde_json::to_string(&r).unwrap();
        assert_eq!(
            json(CopyResult::NoText { detail: None }),
            r#"{"status":"no_text"}"#
        );
        assert_eq!(
            json(CopyResult::Error {
                detail: Some("x".into())
            }),
            r#"{"status":"error","detail":"x"}"#
        );
        assert_eq!(
            json(CopyResult::Ok { text: "t".into() }),
            r#"{"status":"ok","text":"t"}"#
        );
    }

    #[test]
    fn not_foreground_undoes_the_clear_and_sends_nothing() {
        let env = Fake::new(Clip::Text(OLD_ITEM.into()));
        env.foreground.set(false);
        let state = CopyState::default();
        pressed(&state, &env);
        assert_eq!(
            state.run(&env, true),
            CopyResult::NotForeground { detail: None }
        );
        assert!(env.keys.borrow().is_empty());
        assert_eq!(env.text().as_deref(), Some(OLD_ITEM));
        // no throttle stamp: the next press may copy at once
        env.foreground.set(true);
        env.reply_after(10, ITEM);
        pressed(&state, &env);
        assert!(matches!(state.run(&env, true), CopyResult::Ok { .. }));
    }

    #[test]
    fn key_sequence_follows_the_physical_keys() {
        for (shift, ctrl, expect) in [
            (false, true, vec![CDown, CUp]),
            (true, true, vec![ShiftUp, CDown, CUp]),
            (false, false, vec![CtrlDown, CDown, CUp, CtrlUp]),
            (true, false, vec![ShiftUp, CtrlDown, CDown, CUp, CtrlUp]),
        ] {
            let env = Fake::new(Clip::Empty);
            env.shift.set(shift);
            env.ctrl.set(ctrl);
            env.reply_after(10, ITEM);
            let state = CopyState::default();
            pressed(&state, &env);
            let _ = state.run(&env, true);
            assert_eq!(env.keys.borrow()[0], expect);
        }
    }

    #[test]
    fn poll_times_out_to_no_text_after_the_late_watch() {
        let env = Fake::new(Clip::Text("player text".into()));
        let state = CopyState::default();
        pressed(&state, &env);
        let start = env.now.get();
        let r = state.run(&env, true);
        assert_eq!(r, CopyResult::NoText { detail: None });
        assert!(env.now.get() - start >= LATE_WATCH_UNTIL_MS);
        assert_eq!(env.text().as_deref(), Some("player text"));
    }

    #[test]
    fn late_item_text_is_restored_away() {
        let env = Fake::new(Clip::Text("player text".into()));
        env.reply_after(650, ITEM); // after the 500 ms wait, inside the 300 ms late watch
        let state = CopyState::default();
        pressed(&state, &env);
        assert_eq!(state.run(&env, true), CopyResult::NoText { detail: None });
        assert_eq!(env.text().as_deref(), Some("player text"));
    }

    #[test]
    fn very_late_item_text_after_the_watch_is_not_chased() {
        let env = Fake::new(Clip::Text("player text".into()));
        env.reply_after(1200, ITEM);
        let state = CopyState::default();
        pressed(&state, &env);
        assert_eq!(state.run(&env, true), CopyResult::NoText { detail: None });
        assert_eq!(env.text().as_deref(), Some("player text"));
    }

    #[test]
    fn restore_retries_a_locked_clipboard() {
        let env = Fake::new(Clip::Text("player text".into()));
        env.reply_after(30, ITEM);
        env.locked_writes.set(3);
        let state = CopyState::default();
        pressed(&state, &env);
        assert!(matches!(state.run(&env, true), CopyResult::Ok { .. }));
        assert_eq!(env.text().as_deref(), Some("player text"));
    }

    #[test]
    fn restore_gives_up_after_five_tries() {
        let env = Fake::new(Clip::Text("player text".into()));
        env.reply_after(30, ITEM);
        env.locked_writes.set(CLIPBOARD_TRIES + 3);
        let state = CopyState::default();
        pressed(&state, &env);
        assert!(matches!(state.run(&env, true), CopyResult::Ok { .. }));
        assert_eq!(env.text().as_deref(), Some(ITEM)); // could not restore, no panic
    }

    #[test]
    fn restore_does_not_overwrite_text_the_player_copied_meanwhile() {
        let env = Fake::new(Clip::Text("player text".into()));
        // The game never answers; the player copies something else during the wait.
        let at = env.now.get() + 200;
        *env.player_copy.borrow_mut() = Some((at, "new player text".into()));
        let state = CopyState::default();
        pressed(&state, &env);
        assert_eq!(state.run(&env, true), CopyResult::NoText { detail: None });
        assert_eq!(env.text().as_deref(), Some("new player text"));
    }

    #[test]
    fn restore_after_a_cleared_item_puts_it_back_when_nothing_arrived() {
        let env = Fake::new(Clip::Text(OLD_ITEM.into()));
        let state = CopyState::default();
        pressed(&state, &env);
        assert_eq!(state.run(&env, true), CopyResult::NoText { detail: None });
        assert_eq!(env.text().as_deref(), Some(OLD_ITEM));
    }
}
