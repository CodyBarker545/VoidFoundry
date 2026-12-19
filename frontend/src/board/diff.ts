// A small line diff for the compare viewer: the diff library draws a unified diff but does not make one.
const CONTEXT = 3;
const MAX_CELLS = 4_000_000; // bounds the table: beyond it the changed middle is shown as one replacement

const lines = (text: string) => {
  const parts = text.split("\n");
  if (parts.at(-1) === "") parts.pop();
  return parts;
};

type Op = [" " | "-" | "+", string];

function operations(a: string[], b: string[]): Op[] {
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length, endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }
  const head: Op[] = a.slice(0, start).map((l) => [" ", l]);
  const tail: Op[] = a.slice(endA).map((l) => [" ", l]);
  const x = a.slice(start, endA), y = b.slice(start, endB);
  const middle: Op[] = [];
  if (x.length * y.length > MAX_CELLS) {
    x.forEach((l) => middle.push(["-", l]));
    y.forEach((l) => middle.push(["+", l]));
  } else {
    // Longest common subsequence by dynamic programming, read back from the end of the table.
    const w = y.length + 1;
    const t = new Uint32Array((x.length + 1) * w);
    for (let i = x.length - 1; i >= 0; i--) for (let j = y.length - 1; j >= 0; j--) {
      t[i * w + j] = x[i] === y[j] ? t[(i + 1) * w + j + 1] + 1 : Math.max(t[(i + 1) * w + j], t[i * w + j + 1]);
    }
    let i = 0, j = 0;
    while (i < x.length && j < y.length) {
      if (x[i] === y[j]) { middle.push([" ", x[i]]); i++; j++; }
      else if (t[(i + 1) * w + j] >= t[i * w + j + 1]) middle.push(["-", x[i++]]);
      else middle.push(["+", y[j++]]);
    }
    while (i < x.length) middle.push(["-", x[i++]]);
    while (j < y.length) middle.push(["+", y[j++]]);
  }
  return [...head, ...middle, ...tail];
}

/** A unified diff (with 3 lines of context) of two texts; "" when they are the same. */
export function unifiedDiff(before: string, after: string, name: string): string {
  const ops = operations(lines(before), lines(after));
  const changed = ops.flatMap(([op], i) => (op === " " ? [] : [i]));
  if (!changed.length) return "";
  // Group the changes whose context touches into hunks.
  const spans: [number, number][] = [];
  for (const i of changed) {
    const from = Math.max(0, i - CONTEXT), to = Math.min(ops.length, i + CONTEXT + 1);
    const last = spans.at(-1);
    if (last && from <= last[1]) last[1] = to; else spans.push([from, to]);
  }
  // Running line numbers at the start of each op.
  const oldAt: number[] = [], newAt: number[] = [];
  let o = 1, n = 1;
  for (const [op] of ops) { oldAt.push(o); newAt.push(n); if (op !== "+") o++; if (op !== "-") n++; }
  const out = [`--- a/${name}`, `+++ b/${name}`];
  for (const [from, to] of spans) {
    const slice = ops.slice(from, to);
    const oldCount = slice.filter(([op]) => op !== "+").length, newCount = slice.filter(([op]) => op !== "-").length;
    out.push(`@@ -${oldCount ? oldAt[from] : oldAt[from] - 1},${oldCount} +${newCount ? newAt[from] : newAt[from] - 1},${newCount} @@`);
    for (const [op, text] of slice) out.push(op + text);
  }
  return out.join("\n") + "\n";
}
