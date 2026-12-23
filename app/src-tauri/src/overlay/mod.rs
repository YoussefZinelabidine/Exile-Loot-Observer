//! The native side of the overlay (decision P3-34). The contract is `src-tauri/OVERLAY.md`; the web layer is
//! `src/lib/overlay/`. One module per concern:
//!
//! - `item_text`: item text detection (same rule as `src/lib/overlay/item-text.ts`)
//! - `copy`: the 10-step copy flow, behind the `CopyEnv` trait
//! - `keys`, `clipboard`, `foreground`: the Win32 wrappers of the copy flow
//! - `geometry`: logical pixels and the panel hit test
//! - `hotkeys`: hotkey / foreground logic behind the `HotkeyHost` trait
//! - `native`: the thread with the message loop (hotkeys, foreground hook, timers)
//! - `window`: placing, showing and hiding the overlay window

use std::sync::atomic::{AtomicIsize, AtomicU32, AtomicU64};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Instant;

use tauri::{AppHandle, Manager, State};
use windows::Win32::Foundation::HWND;

pub mod clipboard;
pub mod copy;
pub mod foreground;
pub mod geometry;
pub mod hotkeys;
pub mod item_text;
pub mod keys;
pub mod native;
pub mod window;

use copy::{ClipRead, CopyEnv, CopyResult, CopyState};
use geometry::{PanelWatch, Point, Rect};
use keys::KeyAction;

/// State shared by the commands and the native thread.
#[derive(Default)]
pub struct Shared {
    pub copy: CopyState,
    /// The overlay window's HWND (0 = none). All style changes go through raw Win32 calls in `window.rs`.
    pub hwnd: AtomicIsize,
    /// Answer channel of the pending `overlay_set_escape_active` request, and a lock so only one is pending.
    pub esc_reply: Mutex<Option<std::sync::mpsc::Sender<Result<(), String>>>>,
    pub esc_lock: Mutex<()>,
    /// Number of the newest escape request; a timed-out one is undone, an older one skipped.
    pub esc_gen: AtomicU64,
    pub panel: Mutex<PanelWatch>,
    /// Id of the native thread (0 = not running).
    pub thread_id: AtomicU32,
}

/// Monotonic milliseconds since the first call.
pub fn monotonic_ms() -> u64 {
    static START: OnceLock<Instant> = OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_millis() as u64
}

/// The real environment of the copy flow.
struct WinEnv {
    /// Window handle (as an integer, so the struct is `Send`) that owns the clipboard while we use it.
    owner: isize,
}

impl WinEnv {
    fn owner(&self) -> HWND {
        HWND(self.owner as *mut std::ffi::c_void)
    }
}

impl CopyEnv for WinEnv {
    fn now_ms(&self) -> u64 {
        monotonic_ms()
    }
    fn sleep_ms(&self, ms: u64) {
        std::thread::sleep(std::time::Duration::from_millis(ms));
    }
    fn read_clipboard(&self) -> ClipRead {
        clipboard::read(self.owner())
    }
    fn write_clipboard(&self, text: &str) -> Option<u32> {
        clipboard::write(self.owner(), text)
    }
    fn clear_clipboard(&self) -> Option<u32> {
        clipboard::clear(self.owner())
    }
    fn clipboard_sequence(&self) -> u32 {
        clipboard::sequence()
    }
    fn is_game_foreground(&self) -> bool {
        foreground::is_game_foreground()
    }
    fn shift_down(&self) -> bool {
        keys::shift_down()
    }
    fn ctrl_down(&self) -> bool {
        keys::ctrl_down()
    }
    fn send_keys(&self, actions: &[KeyAction]) -> Result<(), String> {
        keys::send(actions)
    }
}

fn err(detail: &str) -> CopyResult {
    CopyResult::Error {
        detail: Some(detail.to_string()),
    }
}

/// The whole copy flow in one call (OVERLAY.md "Command: overlay_copy_item").
#[tauri::command]
pub async fn overlay_copy_item(
    app: AppHandle,
    shared: State<'_, Arc<Shared>>,
    restore: bool,
) -> Result<CopyResult, String> {
    let shared = shared.inner().clone();
    // Any window of this process can own the clipboard; the overlay window exists from start.
    let Some(owner) = app
        .get_webview_window(window::OVERLAY_LABEL)
        .and_then(|w| w.hwnd().ok())
    else {
        return Ok(err("the overlay window does not exist"));
    };
    let env = WinEnv {
        owner: owner.0 as isize,
    };
    // The flow sleeps (up to ~800 ms): keep it off the async runtime's threads.
    let result = tauri::async_runtime::spawn_blocking(move || shared.copy.run(&env, restore)).await;
    Ok(result.unwrap_or_else(|_| err("the copy task failed")))
}

#[tauri::command]
pub async fn overlay_is_game_foreground() -> bool {
    foreground::is_game_foreground()
}

/// The cursor in logical pixels of the game's monitor.
#[tauri::command]
pub async fn overlay_cursor_position() -> Result<Point, String> {
    let geom = window::game_monitor()?;
    let (x, y) = window::cursor_physical()?;
    Ok(geom.logical_point(x, y))
}

/// The game's monitor in logical pixels.
#[tauri::command]
pub async fn overlay_game_monitor_bounds() -> Result<Rect, String> {
    Ok(window::game_monitor()?.logical_bounds())
}

#[tauri::command]
pub async fn overlay_set_escape_active(
    shared: State<'_, Arc<Shared>>,
    active: bool,
) -> Result<(), String> {
    let shared = shared.inner().clone();
    // The native thread answers through a channel; wait for it off the async runtime's threads.
    tauri::async_runtime::spawn_blocking(move || native::request_escape(&shared, active))
        .await
        .map_err(|e| format!("overlay: {e}"))?
}

#[tauri::command]
pub async fn overlay_show(shared: State<'_, Arc<Shared>>) -> Result<(), String> {
    window::show(&shared)
}

#[tauri::command]
pub async fn overlay_hide(shared: State<'_, Arc<Shared>>) -> Result<(), String> {
    window::hide(&shared)
}

/// The panel rectangle in overlay-window CSS pixels, or `null` when the panel is hidden. While a rectangle is set,
/// the window takes mouse input only while the cursor is inside it.
#[tauri::command]
pub async fn overlay_set_panel_rect(
    shared: State<'_, Arc<Shared>>,
    seq: u64,
    rect: Option<Rect>,
) -> Result<(), String> {
    if rect.is_some_and(|r| !r.is_valid()) {
        return Err("overlay: invalid panel rectangle".into());
    }
    window::set_panel_rect(&shared, seq, rect)
}

/// Called from `run()`: creates the shared state and starts the native thread.
pub fn setup(app: &tauri::App) {
    let shared = Arc::new(Shared::default());
    app.manage(shared.clone());
    window::init(app, &shared);
    native::start(app.handle().clone(), shared);
}
