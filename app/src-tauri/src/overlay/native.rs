//! The native thread: one thread with a Win32 message loop that owns everything that is tied to a thread's
//! message queue: the global hotkeys (`RegisterHotKey`), the foreground watcher (`SetWinEventHook`), the
//! release timer and the panel cursor timer. Commands talk to it with `PostThreadMessageW`.

use std::cell::RefCell;
use std::sync::atomic::Ordering;
use std::sync::Arc;

use tauri::{AppHandle, Emitter};
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::System::Threading::GetCurrentThreadId;
use windows::Win32::UI::Accessibility::{SetWinEventHook, UnhookWinEvent, HWINEVENTHOOK};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    RegisterHotKey, UnregisterHotKey, HOT_KEY_MODIFIERS, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT,
    MOD_SHIFT, VK_ESCAPE,
};
use windows::Win32::UI::WindowsAndMessaging::{
    DispatchMessageW, GetForegroundWindow, GetMessageW, KillTimer, PeekMessageW,
    PostThreadMessageW, SetTimer, TranslateMessage, EVENT_SYSTEM_FOREGROUND, MSG, PM_NOREMOVE,
    WINEVENT_OUTOFCONTEXT, WM_APP, WM_HOTKEY, WM_TIMER,
};

use super::hotkeys::{Hotkey, HotkeyEvent, HotkeyHost, HotkeyMachine, HotkeyStatus, Kind};
use super::{foreground, keys, monotonic_ms, window, Shared};

/// A foreground change that the hook callback could not handle on the spot (the context was busy). Handled by
/// reading the current foreground window, never a stale one.
pub const WM_FOREGROUND_CHANGED: u32 = WM_APP + 3;
/// `overlay_set_escape_active`: wParam 1 = register Esc, 0 = unregister.
pub const WM_ESCAPE_ACTIVE: u32 = WM_APP + 1;
/// `settings_set`: the quick check or panel hotkey changed, register the new keys.
pub const WM_REBIND: u32 = WM_APP + 5;
/// `stash_publish`: wParam 1 = Ctrl+1..5 on, 0 = off.
pub const WM_SEARCH_HOTKEYS: u32 = WM_APP + 4;
/// The panel rectangle changed: start or stop the cursor watch.
pub const WM_PANEL_CHANGED: u32 = WM_APP + 2;

const RELEASE_TICK_MS: u32 = 15;
const PANEL_TICK_MS: u32 = 30;

/// `overlay_set_escape_active` from a command: asks the native thread and waits (briefly) for its answer, so the
/// web layer hears if Esc could not be registered.
pub fn request_escape(shared: &Shared, active: bool) -> Result<(), String> {
    let _one_at_a_time = shared.esc_lock.lock().unwrap_or_else(|e| e.into_inner());
    let generation = shared.esc_gen.fetch_add(1, Ordering::SeqCst) + 1;
    let (tx, rx) = std::sync::mpsc::channel();
    *shared.esc_reply.lock().unwrap_or_else(|e| e.into_inner()) = Some(tx);
    if let Err(e) = post_with(
        shared,
        WM_ESCAPE_ACTIVE,
        active as usize,
        generation as isize,
    ) {
        shared
            .esc_reply
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take();
        return Err(e);
    }
    let answer = rx.recv_timeout(std::time::Duration::from_secs(2));
    shared
        .esc_reply
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .take();
    answer.unwrap_or_else(|_| Err("overlay: the native thread did not answer".into()))
}

/// What the native thread does with an `overlay_set_escape_active` request it reads from its queue.
#[derive(Debug, PartialEq, Eq)]
enum EscapeAction {
    /// A newer request exists: this one is stale, do nothing.
    Skip,
    /// Do it and answer the waiting command.
    Reply,
    /// Do it, but the command already gave up (timed out) and the web layer recorded a failure: if it turned Esc
    /// on, turn it off again so both sides agree.
    UndoIfOn,
}

fn escape_action(request_gen: u64, current_gen: u64, command_waiting: bool) -> EscapeAction {
    if request_gen != current_gen {
        EscapeAction::Skip
    } else if command_waiting {
        EscapeAction::Reply
    } else {
        EscapeAction::UndoIfOn
    }
}

/// Posts a message to the native thread. Fails before the thread is ready.
pub fn post(shared: &Shared, msg: u32, wparam: usize) -> Result<(), String> {
    post_with(shared, msg, wparam, 0)
}

fn post_with(shared: &Shared, msg: u32, wparam: usize, lparam: isize) -> Result<(), String> {
    let id = shared.thread_id.load(Ordering::SeqCst);
    if id == 0 {
        return Err("overlay: the native thread is not running".into());
    }
    // SAFETY: plain Win32 call; a thread id that no longer exists makes it fail, which is reported.
    unsafe { PostThreadMessageW(id, msg, WPARAM(wparam), LPARAM(lparam)) }
        .map_err(|e| format!("overlay: {e}"))
}

struct Win32Host {
    app: AppHandle,
    shared: Arc<Shared>,
    release_timer: usize,
}

impl Win32Host {
    fn emit<S: serde::Serialize + Clone>(&self, event: &str, payload: S) {
        if let Err(e) = self.app.emit_to("overlay", event, payload) {
            eprintln!("overlay: emit {event} failed: {e}");
        }
    }
}

impl HotkeyHost for Win32Host {
    fn register(&mut self, key: Hotkey) -> bool {
        let (mods, vk): (HOT_KEY_MODIFIERS, u32) = match key {
            Hotkey::Quick | Hotkey::Panel => {
                let s = self
                    .shared
                    .settings
                    .lock()
                    .unwrap_or_else(|e| e.into_inner());
                let b = if key == Hotkey::Quick {
                    &s.quick
                } else {
                    &s.panel
                };
                let mut mods = MOD_NOREPEAT;
                if b.ctrl {
                    mods |= MOD_CONTROL;
                }
                if b.alt {
                    mods |= MOD_ALT;
                }
                if b.shift {
                    mods |= MOD_SHIFT;
                }
                (mods, b.vk().unwrap_or(0))
            }
            Hotkey::Escape => (MOD_NOREPEAT, VK_ESCAPE.0 as u32),
            // Ctrl+1 .. Ctrl+5: the virtual-key codes of the digits are 0x31 .. 0x35.
            k => (
                MOD_CONTROL | MOD_NOREPEAT,
                0x30 + k.search_slot().unwrap_or(0) as u32,
            ),
        };
        // SAFETY: registers a thread hotkey for the calling (native) thread.
        match unsafe { RegisterHotKey(None, key.id(), mods, vk) } {
            Ok(()) => true,
            Err(e) => {
                eprintln!("overlay: could not register {key:?}: {e}");
                false
            }
        }
    }

    fn unregister(&mut self, key: Hotkey) {
        // SAFETY: unregisters a hotkey of the calling thread.
        let _ = unsafe { UnregisterHotKey(None, key.id()) };
    }

    fn main_key_down(&mut self, kind: Kind) -> bool {
        let vk = {
            let s = self
                .shared
                .settings
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            match kind {
                Kind::Quick => s.quick.vk(),
                Kind::Panel => s.panel.vk(),
            }
        };
        vk.is_some_and(keys::key_down)
    }

    fn label(&self, key: Hotkey) -> String {
        let s = self
            .shared
            .settings
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        match key {
            Hotkey::Quick => s.quick.label(),
            Hotkey::Panel => s.panel.label(),
            other => other.label().to_string(),
        }
    }

    fn forget_status(&mut self, key: Hotkey) {
        if let Ok(mut all) = self.shared.hotkey_status.lock() {
            all.retain(|s| s.key != key.name());
        }
    }

    fn emit_hotkey(&mut self, event: HotkeyEvent) {
        self.emit("elo://hotkey", event);
    }

    fn emit_escape(&mut self) {
        self.emit("elo://escape", ());
    }

    fn emit_search(&mut self, slot: u8) {
        // The flow sleeps between its key batches: never on the thread that runs the message loop.
        let (app, shared) = (self.app.clone(), self.shared.clone());
        std::thread::spawn(move || {
            let result = super::apply_saved_blocking(&app, &shared, slot);
            if super::stash::should_report(&result) {
                eprintln!("overlay: stash search {slot}: {result:?}");
                // The player pressed a key and nothing happened: the overlay shows why (and the main window knows).
                let payload = serde_json::json!({ "slot": slot, "result": result });
                for window in ["overlay", "main"] {
                    let _ = app.emit_to(window, "elo://stash-apply-result", payload.clone());
                }
            }
        });
    }

    fn emit_foreground(&mut self, is_game: bool) {
        self.emit("elo://foreground", is_game);
    }

    fn emit_status(&mut self, status: HotkeyStatus) {
        if let Ok(mut all) = self.shared.hotkey_status.lock() {
            all.retain(|s| s.key != status.key);
            all.push(status.clone());
        }
        // The main window shows the banner; it may not exist yet, so it also asks (`overlay_hotkey_status`).
        if let Err(e) = self.app.emit_to("main", "elo://hotkey-status", status) {
            eprintln!("overlay: emit elo://hotkey-status failed: {e}");
        }
    }

    fn note_press(&mut self) {
        self.shared.copy.record_press(monotonic_ms());
    }

    fn set_release_timer(&mut self, on: bool) {
        if on && self.release_timer == 0 {
            // SAFETY: a thread timer (no window); its WM_TIMER messages arrive in this thread's loop.
            self.release_timer = unsafe { SetTimer(None, 0, RELEASE_TICK_MS, None) };
        } else if !on && self.release_timer != 0 {
            // SAFETY: kills the timer created above.
            let _ = unsafe { KillTimer(None, self.release_timer) };
            self.release_timer = 0;
        }
    }
}

struct Ctx {
    machine: HotkeyMachine<Win32Host>,
    shared: Arc<Shared>,
    panel_timer: usize,
}

impl Ctx {
    fn on_foreground_event(&mut self) {
        // Diagnostic: the overlay window must never become the foreground window.
        // SAFETY: no preconditions.
        let fg = unsafe { GetForegroundWindow() };
        if !fg.0.is_null() && fg.0 as isize == self.shared.hwnd.load(Ordering::SeqCst) {
            eprintln!("overlay: the overlay window became the foreground window (it must not)");
        }
        self.machine.on_foreground(foreground::is_game_foreground());
    }

    fn sync_panel_timer(&mut self) {
        let want = self
            .shared
            .panel
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .has_rect();
        if want && self.panel_timer == 0 {
            // SAFETY: a thread timer, see `set_release_timer`.
            self.panel_timer = unsafe { SetTimer(None, 0, PANEL_TICK_MS, None) };
        } else if !want && self.panel_timer != 0 {
            // SAFETY: kills the timer created above.
            let _ = unsafe { KillTimer(None, self.panel_timer) };
            self.panel_timer = 0;
        }
    }

    fn panel_tick(&mut self) {
        window::panel_tick(&self.shared);
    }

    /// The thread is ending: stop the timers, drop the hotkeys.
    fn shutdown(&mut self) {
        self.machine.shutdown();
        if self.panel_timer != 0 {
            // SAFETY: kills the timer created in `sync_panel_timer`.
            let _ = unsafe { KillTimer(None, self.panel_timer) };
            self.panel_timer = 0;
        }
    }
}

thread_local! {
    static CTX: RefCell<Option<Ctx>> = const { RefCell::new(None) };
}

/// Runs `f` on the value if the cell is filled and not borrowed right now. Returns whether it ran: a re-entrant
/// call (a hook callback while a handler runs) cannot run and reports `false` instead of deadlocking.
fn try_with<T>(cell: &RefCell<Option<T>>, f: impl FnOnce(&mut T)) -> bool {
    match cell.try_borrow_mut() {
        Ok(mut b) => match b.as_mut() {
            Some(value) => {
                f(value);
                true
            }
            None => false,
        },
        Err(_) => false,
    }
}

fn with_ctx(f: impl FnOnce(&mut Ctx)) -> bool {
    CTX.with(|c| try_with(c, f))
}

unsafe extern "system" fn win_event_proc(
    _hook: HWINEVENTHOOK,
    event: u32,
    _hwnd: HWND,
    _id_object: i32,
    _id_child: i32,
    _thread: u32,
    _time: u32,
) {
    if event == EVENT_SYSTEM_FOREGROUND && !with_ctx(|c| c.on_foreground_event()) {
        // The context is busy (for example `panel_tick` is waiting for the main thread): do not lose the event,
        // queue it for our own loop, which then looks at the foreground window again.
        // SAFETY: posts to this very thread's queue, which exists (the loop created it).
        let _ = unsafe {
            PostThreadMessageW(
                GetCurrentThreadId(),
                WM_FOREGROUND_CHANGED,
                WPARAM(0),
                LPARAM(0),
            )
        };
    }
}

/// Starts the native thread (hotkeys, foreground watcher, timers).
pub fn start(app: AppHandle, shared: Arc<Shared>) {
    let spawned = std::thread::Builder::new()
        .name("elo-overlay-native".into())
        .spawn(move || run(app, shared));
    if let Err(e) = spawned {
        eprintln!("overlay: could not start the native thread: {e}");
    }
}

fn run(app: AppHandle, shared: Arc<Shared>) {
    // Make sure this thread has a message queue before anyone posts to it.
    let mut msg = MSG::default();
    // SAFETY: `msg` is a valid out pointer; PM_NOREMOVE only creates the queue.
    let _ = unsafe { PeekMessageW(&mut msg, None, 0, 0, PM_NOREMOVE) };

    let host = Win32Host {
        app: app.clone(),
        shared: shared.clone(),
        release_timer: 0,
    };
    CTX.with(|c| {
        *c.borrow_mut() = Some(Ctx {
            machine: HotkeyMachine::new(host),
            shared: shared.clone(),
            panel_timer: 0,
        });
    });

    // SAFETY: out-of-context hook: the callback runs on this thread inside the message loop below.
    let hook = unsafe {
        SetWinEventHook(
            EVENT_SYSTEM_FOREGROUND,
            EVENT_SYSTEM_FOREGROUND,
            None,
            Some(win_event_proc),
            0,
            0,
            WINEVENT_OUTOFCONTEXT,
        )
    };
    if hook.0.is_null() {
        eprintln!(
            "overlay: SetWinEventHook failed; the hotkeys will not follow the foreground window"
        );
    }
    // SAFETY: no preconditions.
    shared
        .thread_id
        .store(unsafe { GetCurrentThreadId() }, Ordering::SeqCst);
    // The player's Ctrl+1..5 setting may have been published before this thread was ready: apply it now.
    with_ctx(|c| {
        c.machine
            .set_search_hotkeys(shared.search_hotkeys.load(Ordering::SeqCst))
    });
    with_ctx(|c| c.on_foreground_event()); // the state right now

    loop {
        // SAFETY: `msg` is a valid out pointer. -1 (error) and 0 (WM_QUIT) both end the loop.
        let got = unsafe { GetMessageW(&mut msg, None, 0, 0) };
        if got.0 <= 0 {
            break;
        }
        match msg.message {
            WM_HOTKEY => {
                if let Some(key) = Hotkey::from_id(msg.wParam.0 as i32) {
                    with_ctx(|c| c.machine.on_hotkey(key));
                }
            }
            WM_TIMER => {
                with_ctx(|c| {
                    let id = msg.wParam.0;
                    if id != 0 && id == c.machine.host.release_timer {
                        c.machine.on_release_tick();
                    } else if id != 0 && id == c.panel_timer {
                        c.panel_tick();
                    }
                });
            }
            WM_ESCAPE_ACTIVE => {
                with_ctx(|c| {
                    let active = msg.wParam.0 != 0;
                    let sender = c
                        .shared
                        .esc_reply
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .take();
                    let current = c.shared.esc_gen.load(Ordering::SeqCst);
                    match escape_action(msg.lParam.0 as u64, current, sender.is_some()) {
                        EscapeAction::Skip => {}
                        EscapeAction::Reply => {
                            let answer = c.machine.set_escape_active(active);
                            if let Some(tx) = sender {
                                let _ = tx.send(answer);
                            }
                        }
                        EscapeAction::UndoIfOn => {
                            if c.machine.set_escape_active(active).is_ok() && active {
                                let _ = c.machine.set_escape_active(false);
                            }
                        }
                    }
                });
            }
            WM_REBIND => {
                with_ctx(|c| c.machine.rebind());
            }
            WM_SEARCH_HOTKEYS => {
                with_ctx(|c| c.machine.set_search_hotkeys(msg.wParam.0 != 0));
            }
            WM_FOREGROUND_CHANGED => {
                with_ctx(|c| c.on_foreground_event());
            }
            WM_PANEL_CHANGED => {
                with_ctx(|c| c.sync_panel_timer());
            }
            _ => {
                // SAFETY: `msg` was filled by GetMessageW.
                unsafe {
                    let _ = TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }
        }
    }
    shared.thread_id.store(0, Ordering::SeqCst);
    with_ctx(|c| c.shutdown());
    if !hook.0.is_null() {
        // SAFETY: the hook was created above on this thread.
        let _ = unsafe { UnhookWinEvent(hook) };
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_busy_context_reports_false_instead_of_running() {
        let cell: RefCell<Option<u32>> = RefCell::new(Some(1));
        let mut ran_inner = None;
        let ran_outer = try_with(&cell, |v| {
            *v += 1;
            // a hook callback arriving while the handler runs: the context is borrowed
            ran_inner = Some(try_with(&cell, |_| unreachable!()));
        });
        assert!(ran_outer);
        assert_eq!(ran_inner, Some(false)); // the caller then posts WM_FOREGROUND_CHANGED to its own queue
        assert_eq!(*cell.borrow(), Some(2));
        // not initialised yet: also false (the event is queued and handled once the loop runs)
        let empty: RefCell<Option<u32>> = RefCell::new(None);
        assert!(!try_with(&empty, |_| unreachable!()));
        // free again afterwards
        assert!(try_with(&cell, |v| *v += 1));
    }

    #[test]
    fn escape_requests_are_answered_skipped_or_undone() {
        assert_eq!(escape_action(5, 5, true), EscapeAction::Reply);
        assert_eq!(escape_action(5, 5, false), EscapeAction::UndoIfOn);
        assert_eq!(escape_action(4, 5, true), EscapeAction::Skip);
        assert_eq!(escape_action(4, 5, false), EscapeAction::Skip);
    }
}
