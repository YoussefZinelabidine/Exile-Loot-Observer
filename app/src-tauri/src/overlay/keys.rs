//! The one Ctrl+C that the copy flow sends. The plan (which key events, in which order) is pure and tested;
//! `send` and `shift_down` / `ctrl_down` are the small Win32 wrappers.

use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, MapVirtualKeyW, SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT,
    KEYBD_EVENT_FLAGS, KEYEVENTF_KEYUP, MAPVK_VK_TO_VSC, VIRTUAL_KEY, VK_A, VK_C, VK_CONTROL, VK_F,
    VK_LCONTROL, VK_LMENU, VK_LSHIFT, VK_MENU, VK_RCONTROL, VK_RETURN, VK_RMENU, VK_RSHIFT, VK_V,
};

/// One key event of the copy keystroke.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum KeyAction {
    /// Release the physically held Shift key(s). Never followed by a Shift down (ELO never re-presses keys).
    ShiftUp,
    /// Release the physically held Alt key(s) (a hotkey with Alt). Never followed by an Alt down.
    AltUp,
    CtrlDown,
    CtrlUp,
    CDown,
    CUp,
    ADown,
    AUp,
    FDown,
    FUp,
    VDown,
    VUp,
    EnterDown,
    EnterUp,
}

/// Like `plan_copy_keys`, for hotkeys that include Alt: a held Alt is released first (Alt+Ctrl+C is not Ctrl+C).
pub fn plan_copy_keys_alt(shift_down: bool, alt_down: bool, ctrl_down: bool) -> Vec<KeyAction> {
    let mut plan = plan_copy_keys(shift_down, ctrl_down);
    if alt_down {
        let at = usize::from(shift_down); // after ShiftUp, which stays the first event
        plan.insert(at, KeyAction::AltUp);
    }
    plan
}

/// The three key batches of "Apply in game", sent one after the other with a short wait in between:
/// Ctrl+F opens the stash search box, Ctrl+A then Ctrl+V replace whatever text is in it, Enter confirms.
/// ELO always sends its own Ctrl: the flow first waits until the player's Ctrl and Alt are up (`stash::apply`), so
/// `ctrl_down` is only true in tests of the plan itself. Shift is released first when held.
pub fn plan_stash_keys(shift_down: bool, ctrl_down: bool) -> [Vec<KeyAction>; 3] {
    let with_ctrl = |keys: &[KeyAction]| -> Vec<KeyAction> {
        if ctrl_down {
            keys.to_vec()
        } else {
            let mut v = vec![KeyAction::CtrlDown];
            v.extend_from_slice(keys);
            v.push(KeyAction::CtrlUp);
            v
        }
    };
    let mut find = Vec::new();
    if shift_down {
        find.push(KeyAction::ShiftUp);
    }
    find.extend(with_ctrl(&[KeyAction::FDown, KeyAction::FUp]));
    [
        find,
        with_ctrl(&[
            KeyAction::ADown,
            KeyAction::AUp,
            KeyAction::VDown,
            KeyAction::VUp,
        ]),
        vec![KeyAction::EnterDown, KeyAction::EnterUp],
    ]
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

pub fn alt_down() -> bool {
    is_down(VK_MENU) || is_down(VK_LMENU) || is_down(VK_RMENU)
}

/// True while the physical key with this virtual-key code is held (the main key of a hotkey).
pub fn key_down(vk: u32) -> bool {
    is_down(VIRTUAL_KEY(vk as u16))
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
            KeyAction::AltUp => {
                let (l, r) = (is_down(VK_LMENU), is_down(VK_RMENU));
                if r {
                    inputs.push(key_input(VK_RMENU, true));
                }
                if l || !r {
                    inputs.push(key_input(VK_LMENU, true));
                }
            }
            KeyAction::CtrlDown => inputs.push(key_input(VK_LCONTROL, false)),
            KeyAction::CtrlUp => inputs.push(key_input(VK_LCONTROL, true)),
            KeyAction::CDown => inputs.push(key_input(VK_C, false)),
            KeyAction::CUp => inputs.push(key_input(VK_C, true)),
            KeyAction::ADown => inputs.push(key_input(VK_A, false)),
            KeyAction::AUp => inputs.push(key_input(VK_A, true)),
            KeyAction::FDown => inputs.push(key_input(VK_F, false)),
            KeyAction::FUp => inputs.push(key_input(VK_F, true)),
            KeyAction::VDown => inputs.push(key_input(VK_V, false)),
            KeyAction::VUp => inputs.push(key_input(VK_V, true)),
            KeyAction::EnterDown => inputs.push(key_input(VK_RETURN, false)),
            KeyAction::EnterUp => inputs.push(key_input(VK_RETURN, true)),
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
    use super::{plan_copy_keys, plan_copy_keys_alt, plan_stash_keys, KeyAction::*};

    #[test]
    fn a_held_alt_is_released_after_shift_and_never_pressed_again() {
        assert_eq!(plan_copy_keys_alt(false, false, true), vec![CDown, CUp]);
        assert_eq!(
            plan_copy_keys_alt(false, true, false),
            vec![AltUp, CtrlDown, CDown, CUp, CtrlUp]
        );
        assert_eq!(
            plan_copy_keys_alt(true, true, true),
            vec![ShiftUp, AltUp, CDown, CUp]
        );
        for (s, a, c) in [(false, true, true), (true, true, false), (true, true, true)] {
            let plan = plan_copy_keys_alt(s, a, c);
            assert_eq!(plan.iter().filter(|k| **k == AltUp).count(), 1);
        }
    }

    #[test]
    fn stash_keys_are_find_select_all_paste_enter() {
        assert_eq!(
            plan_stash_keys(false, false),
            [
                vec![CtrlDown, FDown, FUp, CtrlUp],
                // select all, then paste over it: any text already in the search box is replaced
                vec![CtrlDown, ADown, AUp, VDown, VUp, CtrlUp],
                vec![EnterDown, EnterUp],
            ]
        );
    }

    #[test]
    fn a_held_ctrl_is_never_toggled_and_shift_is_released_first() {
        let plan = plan_stash_keys(true, true);
        assert_eq!(plan[0], vec![ShiftUp, FDown, FUp]);
        assert_eq!(plan[1], vec![ADown, AUp, VDown, VUp]);
        let all: Vec<_> = plan.iter().flatten().collect();
        assert!(!all.contains(&&CtrlDown) && !all.contains(&&CtrlUp));
        assert_eq!(all.iter().filter(|a| ***a == ShiftUp).count(), 1);
    }

    #[test]
    fn every_key_is_released_after_it_is_pressed() {
        for (s, c) in [(false, false), (false, true), (true, false), (true, true)] {
            let all: Vec<_> = plan_stash_keys(s, c).into_iter().flatten().collect();
            for (down, up) in [
                (FDown, FUp),
                (ADown, AUp),
                (VDown, VUp),
                (EnterDown, EnterUp),
            ] {
                let d = all.iter().position(|a| *a == down).unwrap();
                let u = all.iter().position(|a| *a == up).unwrap();
                assert!(d < u);
            }
            // Ctrl+A comes before Ctrl+V
            let a = all.iter().position(|k| *k == ADown).unwrap();
            let v = all.iter().position(|k| *k == VDown).unwrap();
            assert!(a < v);
        }
    }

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
