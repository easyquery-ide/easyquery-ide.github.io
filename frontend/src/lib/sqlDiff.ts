/** Line diff for AI SQL proposals (Edit with AI): what the editor shows before Accept, and the minimal change Accept applies. */

export type Hunk = {
  /** 1-based old lines removed (inclusive); `delTo < delFrom` when nothing is removed. */
  delFrom: number;
  delTo: number;
  /** New lines shown after old line `after` (0 = before the first line). */
  after: number;
  added: string[];
};

const lines = (text: string) => (text === "" ? [] : text.split("\n"));

// Past this many line pairs the LCS table gets large; fall back to one hunk for the changed middle.
const MAX_CELLS = 250_000;

/** Hunks turning `before` into `after`, by longest common subsequence of lines (common prefix and suffix first). */
export function lineHunks(before: string, after: string): Hunk[] {
  const a = lines(before);
  const b = lines(after);
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA--;
    endB--;
  }
  const midA = a.slice(start, endA);
  const midB = b.slice(start, endB);
  if (!midA.length && !midB.length) return [];
  if (midA.length * midB.length > MAX_CELLS) {
    return [{ delFrom: start + 1, delTo: endA, after: midA.length ? endA : start, added: midB }];
  }
  // lcs[i][j]: common lines of midA[i:] and midB[j:].
  const lcs = Array.from({ length: midA.length + 1 }, () => new Array<number>(midB.length + 1).fill(0));
  for (let i = midA.length - 1; i >= 0; i--) {
    for (let j = midB.length - 1; j >= 0; j--) {
      lcs[i][j] = midA[i] === midB[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
    }
  }
  const hunks: Hunk[] = [];
  let current: Hunk | null = null;
  const flush = () => {
    if (current) hunks.push(current);
    current = null;
  };
  let i = 0;
  let j = 0;
  while (i < midA.length || j < midB.length) {
    const oldLine = start + i + 1;
    if (i < midA.length && j < midB.length && midA[i] === midB[j]) {
      flush();
      i++;
      j++;
    } else if (j < midB.length && (i >= midA.length || lcs[i][j + 1] >= lcs[i + 1][j])) {
      current ??= { delFrom: oldLine, delTo: oldLine - 1, after: oldLine - 1, added: [] };
      current.added.push(midB[j++]);
    } else {
      current ??= { delFrom: oldLine, delTo: oldLine - 1, after: oldLine - 1, added: [] };
      current.delTo = oldLine;
      current.after = oldLine;
      i++;
    }
  }
  flush();
  return hunks;
}

export function diffStats(hunks: Hunk[]): { added: number; removed: number } {
  return hunks.reduce(
    (s, h) => ({ added: s.added + h.added.length, removed: s.removed + Math.max(0, h.delTo - h.delFrom + 1) }),
    { added: 0, removed: 0 },
  );
}

/** The smallest single replacement turning `before` into `after` (keeps the cursor and undo step tight). */
export function minimalChange(before: string, after: string): { from: number; to: number; insert: string } {
  let start = 0;
  const max = Math.min(before.length, after.length);
  while (start < max && before[start] === after[start]) start++;
  let endA = before.length;
  let endB = after.length;
  while (endA > start && endB > start && before[endA - 1] === after[endB - 1]) {
    endA--;
    endB--;
  }
  return { from: start, to: endA, insert: after.slice(start, endB) };
}

/** The selection's range in a proposal made by replacing only that selection (Refine keeps editing the same part). */
export function selectionInProposal(base: string, from: number, to: number, proposal: string): { from: number; to: number } {
  return { from, to: Math.max(from, proposal.length - (base.length - to)) };
}

/** `before` with only the hunks where `keep(i)` applied: per-change Accept (onto the editor) and Reject (off the proposal). */
export function applyHunks(before: string, hunks: Hunk[], keep: (index: number) => boolean): string {
  const a = lines(before);
  const out: string[] = [];
  let next = 0;
  hunks.forEach((h, i) => {
    const removes = h.delTo >= h.delFrom;
    const start = removes ? h.delFrom - 1 : h.after;
    const end = removes ? h.delTo : start;
    out.push(...a.slice(next, start));
    out.push(...(keep(i) ? h.added : a.slice(start, end)));
    next = end;
  });
  out.push(...a.slice(next));
  return out.join("\n");
}

/** The SQL written so far in a streaming reply ("summary line, then a ```sql block"); null before the block starts. */
export function streamedSql(reply: string): { summary: string; sql: string } | null {
  const open = reply.search(/```[a-zA-Z]*\n/);
  if (open < 0) return null;
  const body = reply.slice(reply.indexOf("\n", open) + 1);
  const close = body.indexOf("```");
  // Drop a closing fence that is still arriving ("`" or "``").
  const sql = (close >= 0 ? body.slice(0, close) : body.replace(/`{1,2}$/, "")).replace(/\s+$/, "");
  return { summary: reply.slice(0, open).trim(), sql };
}

/**
 * What the editor shows while a rewrite streams in: the lines written so far, then the old lines after the last one the
 * new text has already reproduced, so lines it hasn't reached yet don't flash as deleted.
 */
export function streamingPreview(before: string, partial: string): string {
  const a = lines(before);
  const written = new Set(lines(partial).map((l) => l.trim()).filter(Boolean));
  let last = -1;
  for (let i = a.length - 1; i >= 0; i--) {
    if (a[i].trim() && written.has(a[i].trim())) {
      last = i;
      break;
    }
  }
  return [...lines(partial), ...a.slice(last + 1)].join("\n");
}
