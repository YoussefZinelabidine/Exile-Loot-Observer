import type { Point, Rect } from "./bridge";

export interface Size {
  width: number;
  height: number;
}

/** Approximate sizes used for placement (the panel is up to 460 px wide, the bubble a small pill). */
export const BUBBLE_SIZE: Size = { width: 150, height: 40 };
export const PANEL_SIZE: Size = { width: 480, height: 640 };

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(v, Math.max(lo, hi)));

/** Keeps a box of `size` fully inside `bounds`. */
export function clampInto(topLeft: Point, size: Size, bounds: Rect): Point {
  return {
    x: clamp(topLeft.x, bounds.x, bounds.x + bounds.width - size.width),
    y: clamp(topLeft.y, bounds.y, bounds.y + bounds.height - size.height),
  };
}

/** Next to the cursor: right and below it; flips to the other side when it would leave the monitor. */
export function placeNextToCursor(cursor: Point, size: Size, bounds: Rect, offset = { x: 18, y: 22 }): Point {
  let x = cursor.x + offset.x;
  let y = cursor.y + offset.y;
  if (x + size.width > bounds.x + bounds.width) x = cursor.x - offset.x - size.width;
  if (y + size.height > bounds.y + bounds.height) y = cursor.y - offset.y - size.height;
  return clampInto({ x, y }, size, bounds);
}

/** The panel is tall: centred vertically on the cursor, right of it, flipped left when needed. */
export function placePanel(cursor: Point, size: Size, bounds: Rect, gap = 24): Point {
  let x = cursor.x + gap;
  if (x + size.width > bounds.x + bounds.width) x = cursor.x - gap - size.width;
  return clampInto({ x, y: cursor.y - size.height / 2 }, size, bounds);
}

/** A fixed place for the panel: the top right corner of the game's monitor. */
export function placeCorner(size: Size, bounds: Rect, margin = 24): Point {
  return clampInto({ x: bounds.x + bounds.width - size.width - margin, y: bounds.y + margin }, size, bounds);
}

/** True when the point is inside the rectangle grown by `margin` on every side. */
export function insideRect(p: Point, r: Rect, margin = 0): boolean {
  return p.x >= r.x - margin && p.x <= r.x + r.width + margin && p.y >= r.y - margin && p.y <= r.y + r.height + margin;
}

export const distance = (a: Point, b: Point) => Math.hypot(a.x - b.x, a.y - b.y);
