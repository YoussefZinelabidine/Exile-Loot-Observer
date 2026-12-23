// Number-range patterns for stash search regexes. Written from scratch for ELO (poe.re's generator is AGPL and is
// not used). A pattern is a regex source (no anchors, no outer group) that matches a run of digits whose value is at
// least X.
//
// It is exact when the number stands alone in the text: an alternative for numbers with the same digit count as X
// matches only digit runs of that exact length (or longer), and a longer run is always a larger number. Because the
// search is not anchored, a longer number such as 182 also contains "82"; that is harmless for "at least" since the
// longer number is larger than anything its parts could be compared against.

const digitClass = (from: number, to = 9): string => {
  if (from > to) return "";
  if (from === to) return String(from);
  if (from === 0 && to === 9) return "\\d";
  return `[${from}-${to}]`;
};

const anyDigits = (n: number): string => (n <= 0 ? "" : n === 1 ? "\\d" : `\\d{${n}}`);

/** Regex source matching an integer >= `x` (x is rounded up to a whole number; x <= 0 matches any number). */
export function atLeastPattern(x: number): string {
  const n = Math.ceil(x);
  if (!Number.isFinite(n) || n <= 0) return "\\d+";
  const s = String(n);
  const len = s.length;
  const alternatives: string[] = [`\\d{${len + 1},}`];
  for (let i = 0; i < len; i++) {
    const d = Number(s[i]);
    const prefix = s.slice(0, i);
    const last = i === len - 1;
    // at the last digit the digit may equal X's own (value == X); before it the digit must be larger
    const from = last ? d : d + 1;
    if (from > 9) continue;
    alternatives.push(`${prefix}${digitClass(from)}${anyDigits(len - i - 1)}`);
  }
  return alternatives.join("|");
}
