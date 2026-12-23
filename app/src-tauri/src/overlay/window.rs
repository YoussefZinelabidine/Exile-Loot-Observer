//! The overlay window: which monitor the game is on, and showing, hiding, placing and click-through for the
//! overlay window **with raw Win32 calls only** (decision P3-35). After setup nothing goes through tao's
//! `show`, `hide`, `set_ignore_cursor_events` or any other window-flag setter: tao shows with `SW_SHOW` and
//! re-applies its flags with every change, either of which could activate the window and take the game's focus.
//!
//! The window is declared in `tauri.conf.json` (transparent, undecorated, always on top, `focusable: false` which
//! gives it `WS_EX_NOACTIVATE`, hidden at start).

use std::sync::atomic::Ordering;
use std::sync::Arc;

use tauri::Manager;
use windows::Win32::Foundation::{HWND, POINT, RECT};
use windows::Win32::Graphics::Gdi::{
    GetMonitorInfoW, MonitorFromWindow, HMONITOR, MONITORINFO, MONITOR_DEFAULTTONEAREST,
};
use windows::Win32::UI::HiDpi::{GetDpiForMonitor, GetDpiForWindow, MDT_EFFECTIVE_DPI};
use windows::Win32::UI::WindowsAndMessaging::{
    GetCursorPos, GetForegroundWindow, GetWindowLongPtrW, GetWindowRect, SetWindowLongPtrW,
    SetWindowPos, ShowWindow, GWL_EXSTYLE, HWND_TOPMOST, SWP_FRAMECHANGED, SWP_NOACTIVATE,
    SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, SW_HIDE, SW_SHOWNOACTIVATE, WS_EX_LAYERED,
    WS_EX_TRANSPARENT,
};

use super::foreground::find_game_window;
use super::geometry::{scale_from_dpi, update_locked, MonitorGeom};
use super::native::{post, WM_PANEL_CHANGED};
use super::Shared;

pub const OVERLAY_LABEL: &str = "overlay";

/// The monitor the game window is on, in physical pixels, with its scale factor.
pub fn game_monitor() -> Result<MonitorGeom, String> {
    let hwnd = find_game_window().ok_or_else(|| "the game window was not found".to_string())?;
    monitor_geom(hwnd)
}

fn monitor_geom(hwnd: HWND) -> Result<MonitorGeom, String> {
    // SAFETY: plain Win32 calls with a window handle and valid out pointers; failures are reported.
    unsafe {
        let monitor: HMONITOR = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        let mut info = MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        if !GetMonitorInfoW(monitor, &mut info).as_bool() {
            return Err("could not read the game monitor".into());
        }
        let (mut dpi_x, mut dpi_y) = (0u32, 0u32);
        let dpi = match GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI, &mut dpi_x, &mut dpi_y) {
            Ok(()) => dpi_x,
            Err(_) => 0, // counts as 1.0
        };
        let r = info.rcMonitor;
        Ok(MonitorGeom {
            x: r.left,
            y: r.top,
            width: r.right - r.left,
            height: r.bottom - r.top,
            scale: scale_from_dpi(dpi),
        })
    }
}

/// Where the overlay window really is right now (physical rectangle) and its scale factor. The panel hit test
/// uses this, so it is always right even if the game (and so the window) moved to another monitor.
pub fn window_geom(hwnd: HWND) -> Option<MonitorGeom> {
    let mut r = RECT::default();
    // SAFETY: `r` is a valid out pointer; a stale handle makes the calls fail.
    unsafe {
        GetWindowRect(hwnd, &mut r).ok()?;
        let dpi = GetDpiForWindow(hwnd);
        Some(MonitorGeom {
            x: r.left,
            y: r.top,
            width: r.right - r.left,
            height: r.bottom - r.top,
            scale: scale_from_dpi(dpi),
        })
    }
}

/// The cursor in physical screen pixels.
pub fn cursor_physical() -> Result<(i32, i32), String> {
    let mut p = POINT::default();
    // SAFETY: `p` is a valid out pointer.
    unsafe { GetCursorPos(&mut p) }.map_err(|e| format!("could not read the cursor: {e}"))?;
    Ok((p.x, p.y))
}

/// The overlay window's handle (stored at setup).
pub fn overlay_hwnd(shared: &Shared) -> Result<HWND, String> {
    match shared.hwnd.load(Ordering::SeqCst) {
        0 => Err("the overlay window does not exist".to_string()),
        h => Ok(HWND(h as *mut std::ffi::c_void)),
    }
}

/// Click-through on or off: toggles `WS_EX_TRANSPARENT | WS_EX_LAYERED` and refreshes the frame without moving,
/// resizing, re-ordering or activating the window.
pub fn set_click_through(hwnd: HWND, ignore: bool) -> Result<(), String> {
    let flags = (WS_EX_TRANSPARENT.0 | WS_EX_LAYERED.0) as isize;
    // SAFETY: plain Win32 calls on our own window handle.
    unsafe {
        let current = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
        let wanted = if ignore {
            current | flags
        } else {
            current & !flags
        };
        if wanted != current {
            SetWindowLongPtrW(hwnd, GWL_EXSTYLE, wanted);
            if GetWindowLongPtrW(hwnd, GWL_EXSTYLE) & flags != wanted & flags {
                return Err("could not change the overlay window style".into());
            }
        }
        SetWindowPos(
            hwnd,
            None,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        .map_err(|e| format!("could not refresh the overlay window: {e}"))
    }
}

/// Moves and resizes without activating (`SWP_NOACTIVATE`), without touching the z-order.
fn place(hwnd: HWND, g: &MonitorGeom) -> Result<(), String> {
    // SAFETY: plain Win32 call on our own window handle.
    unsafe {
        SetWindowPos(
            hwnd,
            None,
            g.x,
            g.y,
            g.width,
            g.height,
            SWP_NOZORDER | SWP_NOACTIVATE,
        )
    }
    .map_err(|e| format!("could not place the overlay window: {e}"))
}

/// Looks up the overlay window and stores its handle. Called once from `setup`; also makes the window
/// click-through before it is ever shown.
pub fn init(app: &tauri::App, shared: &Shared) {
    let Some(hwnd) = app
        .get_webview_window(OVERLAY_LABEL)
        .and_then(|w| w.hwnd().ok())
    else {
        eprintln!("overlay: the overlay window does not exist");
        return;
    };
    shared.hwnd.store(hwnd.0 as isize, Ordering::SeqCst);
    if let Err(e) = set_click_through(hwnd, true) {
        eprintln!("overlay: {e}");
    }
}

/// Places the overlay window exactly over the game's monitor and shows it without activating it.
pub fn show(shared: &Arc<Shared>) -> Result<(), String> {
    let geom = game_monitor()?;
    let hwnd = overlay_hwnd(shared)?;

    {
        // Click-through until the cursor is inside the panel rectangle. The rectangle may already have been
        // reported (the web layer sends it as soon as the panel renders): it is kept and the next tick applies it.
        // Window style and `PanelWatch` change together, under the lock.
        let mut panel = shared.panel.lock().unwrap_or_else(|e| e.into_inner());
        set_click_through(hwnd, true)?;
        panel.window_is_click_through();
    }

    // Place twice: a move to a monitor with another scale factor can make Windows resize the window.
    place(hwnd, &geom)?;
    place(hwnd, &geom)?;

    // SAFETY: no preconditions.
    let before = unsafe { GetForegroundWindow() };
    // SAFETY: plain Win32 calls on our own window: show without activating, and keep it topmost.
    unsafe {
        let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        let _ = SetWindowPos(
            hwnd,
            Some(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        );
        // Diagnostic only: the window must never become the foreground window.
        if GetForegroundWindow() == hwnd && before != hwnd {
            eprintln!("overlay: the overlay window became the foreground window (it must not)");
        }
    }
    let _ = post(shared, WM_PANEL_CHANGED, 0);
    Ok(())
}

pub fn hide(shared: &Arc<Shared>) -> Result<(), String> {
    let hwnd = overlay_hwnd(shared)?;
    {
        let mut panel = shared.panel.lock().unwrap_or_else(|e| e.into_inner());
        panel.reset();
        let _ = set_click_through(hwnd, true); // back to click-through for the next time
    }
    let _ = post(shared, WM_PANEL_CHANGED, 0);
    // SAFETY: plain Win32 call on our own window.
    unsafe {
        let _ = ShowWindow(hwnd, SW_HIDE);
    }
    Ok(())
}

/// Applies a panel rectangle: the click-through change (if any) happens while the panel lock is held.
pub fn set_panel_rect(
    shared: &Arc<Shared>,
    seq: u64,
    rect: Option<super::geometry::Rect>,
) -> Result<(), String> {
    let hwnd = overlay_hwnd(shared)?;
    update_locked(
        &shared.panel,
        |p| p.set_rect_seq(seq, rect),
        |ignore| set_click_through(hwnd, ignore).is_ok(),
    );
    post(shared, WM_PANEL_CHANGED, 0)
}

/// One look at the cursor, called by the native thread's 30 ms timer.
pub fn panel_tick(shared: &Arc<Shared>) {
    let Ok(hwnd) = overlay_hwnd(shared) else {
        return;
    };
    let Some(geom) = window_geom(hwnd) else {
        return;
    };
    let Ok(cursor) = cursor_physical() else {
        return;
    };
    update_locked(
        &shared.panel,
        |p| p.tick(&geom, cursor),
        |ignore| set_click_through(hwnd, ignore).is_ok(),
    );
}
