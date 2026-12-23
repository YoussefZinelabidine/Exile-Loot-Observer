/**
 * Item text starts with a "Key: value" header line and has "--------" separators. That also matches
 * copies from a non-English client, which the app notices (and refuses politely).
 * The native copy flow uses the same rule (see src-tauri/OVERLAY.md).
 */
export function looksLikeItemText(text: string): boolean {
  if (!text.includes("--------")) return false;
  const first = text.split(/\r?\n/).find((l) => l.trim() !== "") ?? "";
  return /^[^:{}]{2,40}:\s*\S/.test(first.trim());
}
