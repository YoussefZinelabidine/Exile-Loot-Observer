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

use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Instant;

use tauri::{AppHandle, Emitter, Manager, State};
use windows::Win32::Foundation::HWND;

pub mod clipboard;
pub mod copy;
pub mod foreground;
pub mod geometry;
pub mod hotkeys;
pub mod item_text;
pub mod keys;
pub mod native;
pub mod stash;
pub mod window;

use crate::settings::{self, OverlaySettings, Settings};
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
    /// The newest registration result per hotkey (decision P4-2).
    pub hotkey_status: Mutex<Vec<hotkeys::HotkeyStatus>>,
    /// The saved stash searches the main window published (job P4-F3). Rust applies them by slot, so neither the
    /// overlay window nor a hotkey can make Rust paste text the main window did not publish.
    pub stash: Mutex<StashState>,
    /// ELO's settings (hotkeys, clipboard restore, panel options). Loaded at start, changed by `settings_set`.
    pub settings: Mutex<Settings>,
    /// Ctrl+1..5 are turned on (the settings validation keeps ELO's own hotkeys off them).
    pub search_hotkeys: AtomicBool,
}

/// One saved stash search as the main window published it.
#[derive(Debug, Clone, Default, serde::Deserialize)]
pub struct StashItem {
    pub name: String,
    /// The finished search string; empty = it cannot be applied (too long, or no mods ticked).
    pub search: String,
}

#[derive(Debug, Clone, Default)]
pub struct StashState {
    pub items: Vec<StashItem>,
    pub show_in_overlay: bool,
}

/// What the overlay window may know: names and whether a search can be applied. Never the strings.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct StashListView {
    pub show: bool,
    pub items: Vec<StashListItem>,
}

#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct StashListItem {
    pub slot: u8,
    pub name: String,
    pub usable: bool,
}

pub const MAX_STASH_ITEMS: usize = 5;
const MAX_STASH_NAME_CHARS: usize = 60;

impl StashState {
    pub fn view(&self) -> StashListView {
        StashListView {
            show: self.show_in_overlay,
            items: self
                .items
                .iter()
                .enumerate()
                .map(|(i, it)| StashListItem {
                    slot: i as u8 + 1,
                    name: it.name.clone(),
                    usable: stash::check_search_text(&it.search).is_ok(),
                })
                .collect(),
        }
    }
}

/// Checks what the main window publishes: at most five items, names of sane length.
pub fn check_stash_items(items: &[StashItem]) -> Result<(), String> {
    if items.len() > MAX_STASH_ITEMS {
        return Err(format!("stash: at most {MAX_STASH_ITEMS} saved searches"));
    }
    if items.iter().any(|i| {
        i.name.chars().count() > MAX_STASH_NAME_CHARS || i.name.chars().any(char::is_control)
    }) {
        return Err("stash: a name is too long or has control characters".into());
    }
    Ok(())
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
    fn alt_down(&self) -> bool {
        keys::alt_down()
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
    // The player's setting decides (the web layer's value is only a fallback).
    let restore = shared
        .settings
        .lock()
        .map(|s| s.restore_clipboard)
        .unwrap_or(restore);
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

/// Runs "Apply in game" for `text` (blocking: it sleeps between the key batches).
pub fn apply_text_blocking(
    app: &AppHandle,
    shared: &Arc<Shared>,
    text: &str,
) -> stash::ApplyResult {
    let Some(owner) = app
        .get_webview_window(window::OVERLAY_LABEL)
        .and_then(|w| w.hwnd().ok())
    else {
        return stash::ApplyResult::Error {
            detail: "the overlay window does not exist".into(),
        };
    };
    let env = WinEnv {
        owner: owner.0 as isize,
    };
    stash::apply(&shared.copy, &env, text)
}

/// Applies the saved search of `slot` (1..=5) from the published list.
pub fn apply_saved_blocking(app: &AppHandle, shared: &Arc<Shared>, slot: u8) -> stash::ApplyResult {
    let text = shared.stash.lock().ok().and_then(|s| {
        s.items
            .get((slot as usize).wrapping_sub(1))
            .map(|i| i.search.clone())
    });
    match text {
        Some(t) => apply_text_blocking(app, shared, &t),
        None => stash::ApplyResult::Refused {
            detail: "there is no saved search in that slot".into(),
        },
    }
}

/// Main window: the saved searches (strings included), whether the overlay lists them and whether Ctrl+1..5 apply them.
#[tauri::command]
pub async fn stash_publish(
    app: AppHandle,
    shared: State<'_, Arc<Shared>>,
    items: Vec<StashItem>,
    show_in_overlay: bool,
    hotkeys: bool,
) -> Result<(), String> {
    check_stash_items(&items)?;
    if hotkeys {
        // Ctrl+1..5 must not collide with the player's own quick check / panel hotkeys.
        let s = shared.settings.lock().map_err(|e| format!("stash: {e}"))?;
        for (name, b) in [("Quick check", &s.quick), ("Panel", &s.panel)] {
            if b.is_search_hotkey() {
                return Err(format!(
                    "stash: {name} is {}; change it before turning the stash search hotkeys on",
                    b.label()
                ));
            }
        }
    }
    shared.search_hotkeys.store(hotkeys, Ordering::SeqCst);
    let view = {
        let mut s = shared.stash.lock().map_err(|e| format!("stash: {e}"))?;
        *s = StashState {
            items,
            show_in_overlay,
        };
        s.view()
    };
    let _ = app.emit_to(window::OVERLAY_LABEL, "elo://stash-list", view);
    // The thread may not run yet (start-up); the hotkeys are then set when the player changes the setting again.
    let _ = native::post(&shared, native::WM_SEARCH_HOTKEYS, hotkeys as usize);
    Ok(())
}

/// Overlay window: names of the saved searches (at start; later changes arrive as `elo://stash-list`).
#[tauri::command]
pub async fn overlay_stash_list(shared: State<'_, Arc<Shared>>) -> Result<StashListView, String> {
    Ok(shared
        .stash
        .lock()
        .map(|s| s.view())
        .unwrap_or(StashListView {
            show: false,
            items: vec![],
        }))
}

/// Overlay window: click on a saved search. The text comes from the published list, not from the caller.
#[tauri::command]
pub async fn stash_apply_saved(
    app: AppHandle,
    shared: State<'_, Arc<Shared>>,
    slot: u8,
) -> Result<stash::ApplyResult, String> {
    let shared = shared.inner().clone();
    tauri::async_runtime::spawn_blocking(move || apply_saved_blocking(&app, &shared, slot))
        .await
        .map_err(|e| format!("stash: {e}"))
}

/// The registration result of every hotkey tried so far (main window, at start and when it wants to refresh).
#[tauri::command]
pub async fn overlay_hotkey_status(
    shared: State<'_, Arc<Shared>>,
) -> Result<Vec<hotkeys::HotkeyStatus>, String> {
    Ok(shared
        .hotkey_status
        .lock()
        .map(|s| s.clone())
        .unwrap_or_default())
}

/// Main window: the settings as saved.
#[tauri::command]
pub async fn settings_get(shared: State<'_, Arc<Shared>>) -> Result<Settings, String> {
    shared
        .settings
        .lock()
        .map(|s| s.clone())
        .map_err(|e| format!("settings: {e}"))
}

/// Main window: validate, save, apply. Changed hotkeys are registered again on the native thread at once; the
/// overlay window gets its part of the settings as `elo://settings`. Returns the settings now in force.
#[tauri::command]
pub async fn settings_set(
    app: AppHandle,
    shared: State<'_, Arc<Shared>>,
    settings: Settings,
) -> Result<Settings, String> {
    settings.validate(shared.search_hotkeys.load(Ordering::SeqCst))?;
    // Save first: when the disk write fails the settings in force stay as they were.
    settings::save(&app, &settings)?;
    let hotkeys_changed = {
        let mut current = shared
            .settings
            .lock()
            .map_err(|e| format!("settings: {e}"))?;
        let changed = current.quick != settings.quick || current.panel != settings.panel;
        *current = settings.clone();
        changed
    };
    let _ = app.emit_to(
        window::OVERLAY_LABEL,
        "elo://settings",
        settings.overlay_view(),
    );
    if hotkeys_changed {
        // The settings are saved and in force: a missing native thread is only worth a log line.
        if let Err(e) = native::post(&shared, native::WM_REBIND, 0) {
            eprintln!("overlay: could not re-register the hotkeys: {e}");
        }
    }
    Ok(settings)
}

/// Overlay window: the part of the settings it uses (panel position, close on mouse leave).
#[tauri::command]
pub async fn overlay_settings(shared: State<'_, Arc<Shared>>) -> Result<OverlaySettings, String> {
    shared
        .settings
        .lock()
        .map(|s| s.overlay_view())
        .map_err(|e| format!("settings: {e}"))
}

/// Called from `run()`: creates the shared state and starts the native thread.
pub fn setup(app: &tauri::App) {
    let shared = Arc::new(Shared::default());
    *shared.settings.lock().unwrap_or_else(|e| e.into_inner()) = settings::load(app.handle());
    app.manage(shared.clone());
    window::init(app, &shared);
    native::start(app.handle().clone(), shared);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn item(name: &str, search: &str) -> StashItem {
        StashItem {
            name: name.into(),
            search: search.into(),
        }
    }

    #[test]
    fn the_overlay_view_has_names_and_usability_but_never_the_strings() {
        let s = StashState {
            items: vec![
                item("Rings", "\"life\""),
                item("Too long", &"x".repeat(251)),
                item("Empty", ""),
            ],
            show_in_overlay: true,
        };
        let v = s.view();
        assert!(v.show);
        let usable: Vec<_> = v.items.iter().map(|i| (i.slot, i.usable)).collect();
        assert_eq!(usable, vec![(1, true), (2, false), (3, false)]);
        assert!(!serde_json::to_string(&v).unwrap().contains("life"));
    }

    #[test]
    fn published_lists_are_limited() {
        assert!(check_stash_items(&[]).is_ok());
        let six: Vec<_> = (0..6).map(|i| item(&format!("s{i}"), "a")).collect();
        assert!(check_stash_items(&six).is_err());
        assert!(check_stash_items(&[item(&"n".repeat(61), "a")]).is_err());
        assert!(check_stash_items(&[item("a\nb", "a")]).is_err());
    }
}
