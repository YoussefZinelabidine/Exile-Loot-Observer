//! "The game" is only the Path of Exile process; nothing else counts, not even the ELO overlay window.

use windows::core::{BOOL, PWSTR};
use windows::Win32::Foundation::{CloseHandle, HWND, LPARAM};
use windows::Win32::System::Threading::{
    OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
};
use windows::Win32::UI::WindowsAndMessaging::{
    EnumWindows, GetForegroundWindow, GetWindowThreadProcessId, IsIconic, IsWindowVisible,
};

const POE_PROCESS_NAMES: [&str; 4] = [
    "PathOfExile.exe",
    "PathOfExile_x64.exe",
    "PathOfExileSteam.exe",
    "PathOfExile_x64Steam.exe",
];

/// True for the four Path of Exile executable names, compared case-insensitively. `name` is a file name; a full
/// path is reduced to its last component first.
pub fn is_poe_process_name(name: &str) -> bool {
    let file = name.rsplit(['\\', '/']).next().unwrap_or(name);
    POE_PROCESS_NAMES
        .iter()
        .any(|n| n.eq_ignore_ascii_case(file))
}

/// The executable file name of the process that owns `hwnd`.
fn process_file_name(hwnd: HWND) -> Option<String> {
    let mut pid = 0u32;
    // SAFETY: `pid` is a valid out pointer for the call.
    unsafe { GetWindowThreadProcessId(hwnd, Some(&mut pid)) };
    if pid == 0 {
        return None;
    }
    // SAFETY: plain Win32 calls; the handle is closed below and the buffer outlives the call.
    unsafe {
        let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let mut buf = [0u16; 1024];
        let mut len = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(
            handle,
            PROCESS_NAME_WIN32,
            PWSTR(buf.as_mut_ptr()),
            &mut len,
        )
        .is_ok();
        let _ = CloseHandle(handle);
        if !ok {
            return None;
        }
        let path = String::from_utf16_lossy(&buf[..len as usize]);
        Some(path.rsplit(['\\', '/']).next().unwrap_or(&path).to_string())
    }
}

fn is_game_window(hwnd: HWND) -> bool {
    process_file_name(hwnd).is_some_and(|n| is_poe_process_name(&n))
}

/// The strict check of OVERLAY.md step 5: the foreground window belongs to a Path of Exile process and is not
/// minimised. Any failure counts as "not the game".
pub fn is_game_foreground() -> bool {
    // SAFETY: no preconditions.
    let hwnd = unsafe { GetForegroundWindow() };
    if hwnd.0.is_null() {
        return false;
    }
    // SAFETY: `hwnd` came from GetForegroundWindow.
    if unsafe { IsIconic(hwnd) }.as_bool() {
        return false;
    }
    is_game_window(hwnd)
}

struct Search {
    found: Option<isize>,
}

unsafe extern "system" fn enum_proc(hwnd: HWND, lparam: LPARAM) -> BOOL {
    // SAFETY: `lparam` is the `&mut Search` passed by `find_game_window`, alive for the whole EnumWindows call.
    let search = unsafe { &mut *(lparam.0 as *mut Search) };
    // SAFETY: plain Win32 calls on a window handle given by EnumWindows.
    let usable = unsafe { IsWindowVisible(hwnd).as_bool() && !IsIconic(hwnd).as_bool() };
    if usable && is_game_window(hwnd) {
        search.found = Some(hwnd.0 as isize);
        return BOOL(0); // stop
    }
    BOOL(1)
}

/// The game's window: the foreground window if it is the game, otherwise the first visible, not minimised
/// top-level window of a Path of Exile process.
pub fn find_game_window() -> Option<HWND> {
    // SAFETY: no preconditions.
    let fg = unsafe { GetForegroundWindow() };
    if !fg.0.is_null() && is_game_foreground() {
        return Some(fg);
    }
    let mut search = Search { found: None };
    // SAFETY: the pointer stays valid during the call; the callback only uses it during the call. EnumWindows
    // reports an error when the callback stops the enumeration, which is expected here.
    let _ = unsafe { EnumWindows(Some(enum_proc), LPARAM(&mut search as *mut Search as isize)) };
    search.found.map(|h| HWND(h as *mut std::ffi::c_void))
}

#[cfg(test)]
mod tests {
    use super::is_poe_process_name;

    #[test]
    fn all_four_poe_names_in_any_case() {
        for n in [
            "PathOfExile.exe",
            "PathOfExile_x64.exe",
            "PathOfExileSteam.exe",
            "PathOfExile_x64Steam.exe",
        ] {
            assert!(is_poe_process_name(n), "{n}");
            assert!(is_poe_process_name(&n.to_lowercase()), "{n} lower");
            assert!(is_poe_process_name(&n.to_uppercase()), "{n} upper");
        }
    }

    #[test]
    fn full_paths_are_reduced_to_the_file_name() {
        assert!(is_poe_process_name(
            r"C:\Games\Path of Exile\PathOfExile_x64.exe"
        ));
        assert!(is_poe_process_name(
            "D:/Steam/steamapps/common/Path of Exile/PathOfExile_x64Steam.exe"
        ));
    }

    #[test]
    fn everything_else_is_not_the_game() {
        for n in [
            "",
            "elo.exe",
            "ELO.exe",
            "PathOfExile2.exe",
            "PathOfExile",
            "PathOfExile.exe.bak",
            "xPathOfExile.exe",
            "PathOfExileTrade.exe",
            "chrome.exe",
            r"C:\Games\PathOfExile.exe\notepad.exe",
        ] {
            assert!(!is_poe_process_name(n), "{n:?}");
        }
    }
}
