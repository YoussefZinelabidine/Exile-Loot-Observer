//! The one Ctrl+C that the copy flow sends. The plan (which key events, in which order) is pure and tested;
//! `send` and `shift_down` / `ctrl_down` are the small Win32 wrappers.

use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, MapVirtualKeyW, SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT,
    KEYBD_EVENT_FLAGS, KEYEVENTF_KEYUP, MAPVK_VK_TO_VSC, VIRTUAL_KEY, VK_C, VK_CONTROL, VK_D,
    VK_LCONTROL, VK_LSHIFT, VK_RCONTROL, VK_RSHIFT,
};

/// One key event of the copy keystroke.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum KeyAction {
    /// Release the physically held Shift key(s). Never followed by a Shift down (ELO never re-presses keys).
    ShiftUp,
    CtrlDown,
    CtrlUp,
    CDown,
    CUp,
}

/// The key events for exactly one Ctrl+C, given the physical state of Shift and Ctrl (OVERLAY.md step 7).
pub fn plan_copy_keys(shift_down: bool, ctrl_down: bool) -> Vec<KeyAction> {
    let mut seq = Vec::with_capacity(5);
    if shift_down {
        seq.push(KeyAction::ShiftUp);
    }
    if ctrl_down {
        // Ctrl is already down (both hotkeys): only C, never toggle Ctrl.
        seq.extend([KeyAction::CDown, KeyAction::CUp]);
    } else {
        seq.extend([
            KeyAction::CtrlDown,
            KeyAction::CDown,
            KeyAction::CUp,
            KeyAction::CtrlUp,
        ]);
    }
    seq
}

fn is_down(vk: VIRTUAL_KEY) -> bool {
    // SAFETY: GetAsyncKeyState has no preconditions.
    let state = unsafe { GetAsyncKeyState(vk.0 as i32) };
    (state as u16) & 0x8000 != 0
}

pub fn shift_down() -> bool {
    is_down(VK_LSHIFT) || is_down(VK_RSHIFT)
}

pub fn ctrl_down() -> bool {
    is_down(VK_CONTROL) || is_down(VK_LCONTROL) || is_down(VK_RCONTROL)
}

/// True while the physical D key is held (the main key of both hotkeys).
pub fn d_down() -> bool {
    is_down(VK_D)
}

fn key_input(vk: VIRTUAL_KEY, up: bool) -> INPUT {
    // SAFETY: MapVirtualKeyW has no preconditions.
    let scan = unsafe { MapVirtualKeyW(vk.0 as u32, MAPVK_VK_TO_VSC) } as u16;
    INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 {
            ki: KEYBDINPUT {
                wVk: vk,
                wScan: scan,
                dwFlags: if up {
                    KEYEVENTF_KEYUP
                } else {
                    KEYBD_EVENT_FLAGS(0)
                },
                time: 0,
                dwExtraInfo: 0,
            },
        },
    }
}

/// Sends the actions in one `SendInput` call, so nothing else is interleaved.
pub fn send(actions: &[KeyAction]) -> Result<(), String> {
    let mut inputs: Vec<INPUT> = Vec::with_capacity(actions.len() + 1);
    for a in actions {
        match a {
            KeyAction::ShiftUp => {
                let (l, r) = (is_down(VK_LSHIFT), is_down(VK_RSHIFT));
                if r {
                    inputs.push(key_input(VK_RSHIFT, true));
                }
                if l || !r {
                    inputs.push(key_input(VK_LSHIFT, true));
                }
            }
            KeyAction::CtrlDown => inputs.push(key_input(VK_LCONTROL, false)),
            KeyAction::CtrlUp => inputs.push(key_input(VK_LCONTROL, true)),
            KeyAction::CDown => inputs.push(key_input(VK_C, false)),
            KeyAction::CUp => inputs.push(key_input(VK_C, true)),
        }
    }
    // SAFETY: `inputs` is a valid slice of fully initialised INPUT structs and the size is that of one INPUT.
    let sent = unsafe { SendInput(&inputs, std::mem::size_of::<INPUT>() as i32) };
    if sent as usize == inputs.len() {
        Ok(())
    } else {
        Err(format!("SendInput sent {sent} of {} events", inputs.len()))
    }
}

#[cfg(test)]
mod tests {
    use super::{plan_copy_keys, KeyAction::*};

    #[test]
    fn neither_shift_nor_ctrl_down() {
        assert_eq!(
            plan_copy_keys(false, false),
            vec![CtrlDown, CDown, CUp, CtrlUp]
        );
    }

    #[test]
    fn ctrl_already_down_sends_only_c() {
        assert_eq!(plan_copy_keys(false, true), vec![CDown, CUp]);
    }

    #[test]
    fn shift_down_is_released_first_and_never_pressed_again() {
        assert_eq!(plan_copy_keys(true, true), vec![ShiftUp, CDown, CUp]);
        assert_eq!(
            plan_copy_keys(true, false),
            vec![ShiftUp, CtrlDown, CDown, CUp, CtrlUp]
        );
        for plan in [plan_copy_keys(true, true), plan_copy_keys(true, false)] {
            assert_eq!(plan.iter().filter(|a| **a == ShiftUp).count(), 1);
            assert_eq!(plan[0], ShiftUp);
        }
    }

    #[test]
    fn exactly_one_c_press() {
        for (s, c) in [(false, false), (false, true), (true, false), (true, true)] {
            let plan = plan_copy_keys(s, c);
            assert_eq!(plan.iter().filter(|a| **a == CDown).count(), 1);
            assert_eq!(plan.iter().filter(|a| **a == CUp).count(), 1);
        }
    }
}
