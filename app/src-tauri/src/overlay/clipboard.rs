//! The Windows clipboard, text only. All access is here (never in the web layer). Every function opens and closes
//! the clipboard itself and reports "locked" instead of waiting when another program holds it; the copy flow
//! retries. The owner window must be a real window of this process: with no owner `SetClipboardData` fails.

use windows::Win32::Foundation::{GlobalFree, HANDLE, HGLOBAL, HWND};
use windows::Win32::System::DataExchange::{
    CloseClipboard, CountClipboardFormats, EmptyClipboard, GetClipboardData,
    GetClipboardSequenceNumber, IsClipboardFormatAvailable, OpenClipboard, SetClipboardData,
};
use windows::Win32::System::Memory::{
    GlobalAlloc, GlobalLock, GlobalSize, GlobalUnlock, GMEM_MOVEABLE,
};
use windows::Win32::System::Ole::CF_UNICODETEXT;

use super::copy::ClipRead;

/// Closes the clipboard when dropped.
struct Open;

impl Open {
    fn new(owner: HWND) -> Option<Open> {
        // SAFETY: `owner` is a window handle of this process (or a stale one, which makes the call fail).
        unsafe { OpenClipboard(Some(owner)) }.ok().map(|_| Open)
    }
}

impl Drop for Open {
    fn drop(&mut self) {
        // SAFETY: the clipboard was opened by `Open::new` on this thread.
        let _ = unsafe { CloseClipboard() };
    }
}

const FORMAT: u32 = CF_UNICODETEXT.0 as u32;

pub fn read(owner: HWND) -> ClipRead {
    let Some(_open) = Open::new(owner) else {
        return ClipRead::Locked;
    };
    // SAFETY: the clipboard is open for the whole block; the global memory is locked while it is read and
    // unlocked before returning; the slice stays within the size Windows reports for the block.
    unsafe {
        if IsClipboardFormatAvailable(FORMAT).is_err() {
            return if CountClipboardFormats() == 0 {
                ClipRead::Empty
            } else {
                ClipRead::NotText
            };
        }
        let Ok(handle) = GetClipboardData(FORMAT) else {
            return ClipRead::Locked;
        };
        let global = HGLOBAL(handle.0);
        let ptr = GlobalLock(global) as *const u16;
        if ptr.is_null() {
            return ClipRead::Locked;
        }
        let max = GlobalSize(global) / 2;
        let slice = std::slice::from_raw_parts(ptr, max);
        let len = slice.iter().position(|&c| c == 0).unwrap_or(max);
        let text = String::from_utf16_lossy(&slice[..len]);
        let _ = GlobalUnlock(global);
        ClipRead::Text(text)
    }
}

/// Returns the clipboard sequence number right after the write, read while the clipboard is still open.
pub fn write(owner: HWND, text: &str) -> Option<u32> {
    let wide: Vec<u16> = text.encode_utf16().chain(std::iter::once(0)).collect();
    let bytes = wide.len() * 2;
    // SAFETY: the allocation is filled while locked. It is freed here unless the system took ownership with a
    // successful SetClipboardData. The old clipboard content is only emptied after the new data is ready.
    unsafe {
        let Ok(global) = GlobalAlloc(GMEM_MOVEABLE, bytes) else {
            return None;
        };
        let ptr = GlobalLock(global) as *mut u16;
        if ptr.is_null() {
            let _ = GlobalFree(Some(global));
            return None;
        }
        std::ptr::copy_nonoverlapping(wide.as_ptr(), ptr, wide.len());
        let _ = GlobalUnlock(global);

        let Some(_open) = Open::new(owner) else {
            let _ = GlobalFree(Some(global));
            return None;
        };
        if EmptyClipboard().is_err() {
            let _ = GlobalFree(Some(global));
            return None;
        }
        if SetClipboardData(FORMAT, Some(HANDLE(global.0))).is_err() {
            let _ = GlobalFree(Some(global));
            return None;
        }
        Some(GetClipboardSequenceNumber())
    }
}

/// The clipboard sequence number: changes whenever anything writes to or empties the clipboard.
pub fn sequence() -> u32 {
    // SAFETY: no preconditions.
    unsafe { GetClipboardSequenceNumber() }
}

/// Same return value as `write`.
pub fn clear(owner: HWND) -> Option<u32> {
    let _open = Open::new(owner)?;
    // SAFETY: the clipboard is open.
    unsafe { EmptyClipboard() }.ok()?;
    // SAFETY: no preconditions.
    Some(unsafe { GetClipboardSequenceNumber() })
}
