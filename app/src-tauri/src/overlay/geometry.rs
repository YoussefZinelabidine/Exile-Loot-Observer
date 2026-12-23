//! Coordinates. Everything the web layer sees is in **logical pixels** (decision P3-34, answer 1): physical pixels
//! divided by the scale factor of the monitor the game is on, the same space as the CSS pixels the overlay lays out
//! with. The overlay window is placed on that monitor in physical pixels, so one logical pixel here is exactly one
//! CSS pixel there. The panel's hit test runs the same way.

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Point {
    pub x: f64,
    pub y: f64,
}

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Rect {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

impl Rect {
    /// Finite numbers and a non-negative size.
    pub fn is_valid(&self) -> bool {
        [self.x, self.y, self.width, self.height]
            .iter()
            .all(|v| v.is_finite())
            && self.width >= 0.0
            && self.height >= 0.0
    }

    fn contains(&self, x: f64, y: f64) -> bool {
        x >= self.x && x < self.x + self.width && y >= self.y && y < self.y + self.height
    }
}

/// The game's monitor: its rectangle in physical pixels and its scale factor (1.0 = 96 dpi, 1.5 = 144 dpi).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct MonitorGeom {
    pub x: i32,
    pub y: i32,
    pub width: i32,
    pub height: i32,
    pub scale: f64,
}

/// A scale factor from the monitor's effective dpi. A missing or absurd value counts as 1.0.
pub fn scale_from_dpi(dpi: u32) -> f64 {
    if (48..=960).contains(&dpi) {
        dpi as f64 / 96.0
    } else {
        1.0
    }
}

impl MonitorGeom {
    /// The monitor rectangle in logical pixels.
    pub fn logical_bounds(&self) -> Rect {
        Rect {
            x: self.x as f64 / self.scale,
            y: self.y as f64 / self.scale,
            width: self.width as f64 / self.scale,
            height: self.height as f64 / self.scale,
        }
    }

    /// A physical screen point in the same logical space as `logical_bounds`.
    pub fn logical_point(&self, px: i32, py: i32) -> Point {
        Point {
            x: px as f64 / self.scale,
            y: py as f64 / self.scale,
        }
    }

    /// A physical screen point in the overlay window's CSS pixels (the window covers this monitor).
    pub fn window_point(&self, px: i32, py: i32) -> Point {
        Point {
            x: (px - self.x) as f64 / self.scale,
            y: (py - self.y) as f64 / self.scale,
        }
    }
}

/// Decides, from the cursor position, whether the overlay window takes mouse input (the cursor is inside the
/// panel rectangle) or is click-through (everywhere else, and whenever no rectangle is set).
#[derive(Debug)]
pub struct PanelWatch {
    rect: Option<Rect>,
    /// What the window is set to right now. The window starts click-through.
    ignoring: bool,
    /// The newest `overlay_set_panel_rect` number applied so far.
    last_seq: u64,
}

impl Default for PanelWatch {
    fn default() -> Self {
        PanelWatch {
            rect: None,
            ignoring: true,
            last_seq: 0,
        }
    }
}

impl PanelWatch {
    /// `set_rect` for a numbered call: a call that is not newer than the last applied one is ignored (the async
    /// commands can run out of order, and a stale rectangle would leave an invisible area eating game clicks).
    pub fn set_rect_seq(&mut self, seq: u64, rect: Option<Rect>) -> Option<bool> {
        if seq <= self.last_seq {
            return None;
        }
        self.last_seq = seq;
        self.set_rect(rect)
    }

    pub fn has_rect(&self) -> bool {
        self.rect.is_some()
    }

    /// A new rectangle (window CSS pixels) or `None` (panel hidden). Returns the new "ignore cursor events" state
    /// when the window has to change; without a rectangle it must be click-through.
    pub fn set_rect(&mut self, rect: Option<Rect>) -> Option<bool> {
        self.rect = rect;
        if rect.is_none() {
            return self.apply(true);
        }
        None // the next tick looks at the cursor
    }

    /// One look at the cursor (physical screen coordinates). Returns the new "ignore cursor events" state when it
    /// changed.
    pub fn tick(&mut self, geom: &MonitorGeom, cursor: (i32, i32)) -> Option<bool> {
        let rect = self.rect?;
        let p = geom.window_point(cursor.0, cursor.1);
        self.apply(!rect.contains(p.x, p.y))
    }

    /// The window could not be set to `ignore`: forget the change, the next tick tries again.
    pub fn revert(&mut self, ignore: bool) {
        self.ignoring = !ignore;
    }

    /// The window was just made click-through by hand (shown): forget what it was set to, keep the rectangle. The
    /// web layer may report the rectangle before the show command runs; the next tick sets the window right.
    pub fn window_is_click_through(&mut self) {
        self.ignoring = true;
    }

    /// The window was hidden: back to click-through with no rectangle. Returns whether the window must
    /// be told.
    pub fn reset(&mut self) -> Option<bool> {
        self.rect = None;
        self.apply(true)
    }

    fn apply(&mut self, ignore: bool) -> Option<bool> {
        if self.ignoring == ignore {
            None
        } else {
            self.ignoring = ignore;
            Some(ignore)
        }
    }
}

/// Runs `op` on the panel state and applies the resulting click-through change **while the lock is held**, so the
/// window and `PanelWatch` can never disagree, whichever thread gets there first. If `apply` fails the change is
/// taken back and the next call tries again.
pub fn update_locked(
    panel: &std::sync::Mutex<PanelWatch>,
    op: impl FnOnce(&mut PanelWatch) -> Option<bool>,
    apply: impl FnOnce(bool) -> bool,
) {
    let mut p = panel.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(ignore) = op(&mut p) {
        if !apply(ignore) {
            p.revert(ignore);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn geom(x: i32, y: i32, w: i32, h: i32, scale: f64) -> MonitorGeom {
        MonitorGeom {
            x,
            y,
            width: w,
            height: h,
            scale,
        }
    }

    #[test]
    fn scale_from_dpi_values() {
        assert_eq!(scale_from_dpi(96), 1.0);
        assert_eq!(scale_from_dpi(120), 1.25);
        assert_eq!(scale_from_dpi(144), 1.5);
        assert_eq!(scale_from_dpi(192), 2.0);
        assert_eq!(scale_from_dpi(0), 1.0);
        assert_eq!(scale_from_dpi(100_000), 1.0);
    }

    #[test]
    fn logical_pixels_are_physical_divided_by_the_scale() {
        let g = geom(0, 0, 2880, 1620, 1.5);
        assert_eq!(
            g.logical_bounds(),
            Rect {
                x: 0.0,
                y: 0.0,
                width: 1920.0,
                height: 1080.0
            }
        );
        assert_eq!(g.logical_point(1440, 810), Point { x: 960.0, y: 540.0 });
        // a second monitor to the right of a 1.5x one: its origin is physical, converted with its own scale
        let g2 = geom(2880, 0, 1920, 1080, 1.0);
        assert_eq!(g2.logical_bounds().x, 2880.0);
        assert_eq!(g2.logical_bounds().width, 1920.0);
        // a monitor left of the primary one has a negative origin
        let g3 = geom(-1920, 100, 1920, 1080, 1.0);
        assert_eq!(g3.logical_bounds().x, -1920.0);
    }

    #[test]
    fn cursor_minus_bounds_origin_is_the_window_position() {
        // The controller computes position.x - bounds.x; that must equal the window point.
        for g in [
            geom(0, 0, 1920, 1080, 1.0),
            geom(2880, -200, 2880, 1620, 1.5),
            geom(-1920, 0, 1920, 1080, 1.25),
        ] {
            let (cx, cy) = (g.x + 600, g.y + 450);
            let b = g.logical_bounds();
            let p = g.logical_point(cx, cy);
            let w = g.window_point(cx, cy);
            assert!((p.x - b.x - w.x).abs() < 1e-9);
            assert!((p.y - b.y - w.y).abs() < 1e-9);
        }
    }

    #[test]
    fn rect_validation() {
        assert!(Rect {
            x: 1.0,
            y: 2.0,
            width: 3.0,
            height: 4.0
        }
        .is_valid());
        assert!(!Rect {
            x: f64::NAN,
            y: 0.0,
            width: 1.0,
            height: 1.0
        }
        .is_valid());
        assert!(!Rect {
            x: 0.0,
            y: 0.0,
            width: -1.0,
            height: 1.0
        }
        .is_valid());
        assert!(!Rect {
            x: 0.0,
            y: 0.0,
            width: f64::INFINITY,
            height: 1.0
        }
        .is_valid());
    }

    #[test]
    fn panel_hit_test_uses_window_css_pixels() {
        let g = geom(2880, 0, 2880, 1620, 1.5); // game monitor at physical x = 2880
        let mut w = PanelWatch::default();
        assert_eq!(
            w.set_rect(Some(Rect {
                x: 100.0,
                y: 50.0,
                width: 480.0,
                height: 300.0
            })),
            None
        );
        // physical (2880 + 150, 75) is css (100, 50): the top-left corner is inside
        assert_eq!(w.tick(&g, (2880 + 150, 75)), Some(false));
        assert_eq!(w.tick(&g, (2880 + 160, 90)), None); // still inside: no change
                                                        // the right edge is exclusive: css x = 580
        assert_eq!(w.tick(&g, (2880 + 870, 100)), Some(true));
        assert_eq!(w.tick(&g, (2880 + 869, 100)), Some(false));
        // above the panel
        assert_eq!(w.tick(&g, (2880 + 300, 74)), Some(true));
        // another monitor far to the left: outside
        assert_eq!(w.tick(&g, (-500, 100)), None);
    }

    #[test]
    fn panel_watch_without_a_rectangle_is_click_through() {
        let g = geom(0, 0, 1920, 1080, 1.0);
        let mut w = PanelWatch::default();
        assert_eq!(w.tick(&g, (10, 10)), None);
        assert!(!w.has_rect());
        w.set_rect(Some(Rect {
            x: 0.0,
            y: 0.0,
            width: 100.0,
            height: 100.0,
        }));
        assert_eq!(w.tick(&g, (10, 10)), Some(false));
        // the panel is hidden while the cursor is inside: back to click-through at once
        assert_eq!(w.set_rect(None), Some(true));
        assert_eq!(w.set_rect(None), None);
        w.set_rect(Some(Rect {
            x: 0.0,
            y: 0.0,
            width: 100.0,
            height: 100.0,
        }));
        w.tick(&g, (10, 10));
        assert_eq!(w.reset(), Some(true));
        assert!(!w.has_rect());
    }

    #[test]
    fn update_locked_applies_under_the_lock_and_reverts_on_failure() {
        use std::sync::Mutex;
        let g = geom(0, 0, 1920, 1080, 1.0);
        let panel = Mutex::new(PanelWatch::default());
        let rect = Rect {
            x: 0.0,
            y: 0.0,
            width: 100.0,
            height: 100.0,
        };
        update_locked(&panel, |p| p.set_rect(Some(rect)), |_| unreachable!());
        // the apply closure runs while the lock is held: try_lock from inside must fail
        let mut applied = None;
        update_locked(
            &panel,
            |p| p.tick(&g, (10, 10)),
            |ignore| {
                assert!(panel.try_lock().is_err());
                applied = Some(ignore);
                true
            },
        );
        assert_eq!(applied, Some(false));
        // a failing apply is taken back: the same change is requested again on the next tick
        update_locked(&panel, |p| p.tick(&g, (500, 500)), |_| false);
        let mut again = None;
        update_locked(
            &panel,
            |p| p.tick(&g, (500, 500)),
            |ignore| {
                again = Some(ignore);
                true
            },
        );
        assert_eq!(again, Some(true));
    }

    #[test]
    fn a_late_older_call_is_ignored() {
        let g = geom(0, 0, 1920, 1080, 1.0);
        let r = Rect {
            x: 0.0,
            y: 0.0,
            width: 100.0,
            height: 100.0,
        };
        let mut w = PanelWatch::default();
        assert_eq!(w.set_rect_seq(10, Some(r)), None);
        assert_eq!(w.tick(&g, (10, 10)), Some(false));
        // the panel hides (seq 11) ...
        assert_eq!(w.set_rect_seq(11, None), Some(true));
        // ... and the older rectangle (seq 10, delayed) arrives afterwards: it must not come back
        assert_eq!(w.set_rect_seq(10, Some(r)), None);
        assert!(!w.has_rect());
        assert_eq!(w.tick(&g, (10, 10)), None);
        // the same number twice is also ignored; a newer one applies
        assert_eq!(w.set_rect_seq(11, Some(r)), None);
        assert!(!w.has_rect());
        w.set_rect_seq(12, Some(r));
        assert!(w.has_rect());
        // hiding the window keeps the number
        w.reset();
        assert_eq!(w.set_rect_seq(12, Some(r)), None);
        assert!(!w.has_rect());
    }

    #[test]
    fn show_keeps_a_rectangle_reported_before_it() {
        let g = geom(0, 0, 1920, 1080, 1.0);
        let mut w = PanelWatch::default();
        w.set_rect(Some(Rect {
            x: 0.0,
            y: 0.0,
            width: 100.0,
            height: 100.0,
        }));
        assert_eq!(w.tick(&g, (10, 10)), Some(false)); // window takes input
        w.window_is_click_through(); // overlay_show made it click-through by hand
        assert!(w.has_rect());
        assert_eq!(w.tick(&g, (10, 10)), Some(false)); // the next tick turns input on again
    }
}
