"use client";

import { autocompletion, closeBrackets, closeBracketsKeymap, closeCompletion, completionKeymap, type Completion } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap, indentWithTab, toggleComment } from "@codemirror/commands";
import { sql, type SQLNamespace } from "@codemirror/lang-sql";
import { bracketMatching, foldGutter, foldKeymap, indentOnInput, syntaxHighlighting } from "@codemirror/language";
import { highlightSelectionMatches, search, searchKeymap } from "@codemirror/search";
import { Compartment, EditorState, StateEffect, StateField, type Range } from "@codemirror/state";
import {
  crosshairCursor,
  Decoration,
  type DecorationSet,
  drawSelection,
  EditorView,
  highlightActiveLine,
  highlightActiveLineGutter,
  keymap,
  lineNumbers,
  placeholder as placeholderExt,
  rectangularSelection,
  WidgetType,
} from "@codemirror/view";
import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { lineHunks, minimalChange } from "../lib/sqlDiff";
import { DIALECTS, highlightSql, sqlHighlighter, type SqlDialectId } from "../lib/sqlSyntax";

export { DIALECT_LABEL, type SqlDialectId } from "../lib/sqlSyntax";

export type SqlSchema = { tables: { path: string[]; columns: { name: string; type: string }[] }[] };

/** Nested namespace (project → dataset → table → columns) so `proj.ds.` completes tables and `t.` completes columns. */
function namespace(schema: SqlSchema | undefined): { ns: SQLNamespace; defaultTable?: string } {
  const root: Record<string, SQLNamespace> = Object.create(null);
  for (const table of schema?.tables ?? []) {
    let level = root;
    table.path.slice(0, -1).forEach((part) => {
      level[part] = (level[part] as Record<string, SQLNamespace>) ?? Object.create(null);
      level = level[part] as Record<string, SQLNamespace>;
    });
    level[table.path[table.path.length - 1]] = table.columns.map(
      (c): Completion => ({ label: c.name, type: "property", detail: c.type.toLowerCase(), boost: 1 }),
    );
  }
  // lang-sql resolves `defaultTable` as one top-level name, so also register the opened table under its short name:
  // its columns then complete unqualified (`SELECT clip_c…`), while `proj.ds.` still walks the nested levels.
  const first = schema?.tables.find((tbl) => tbl.columns.length > 0);
  if (!first) return { ns: root };
  const short = first.path[first.path.length - 1];
  if (!(short in root)) root[short] = first.columns.map((c): Completion => ({ label: c.name, type: "property", detail: c.type.toLowerCase(), boost: 1 }));
  return { ns: root, defaultTable: short };
}

/**
 * Edit with AI inside the editor: the prompt bar (a React node portalled into a block widget, so it pushes lines down
 * rather than covering them), a shimmer over the lines being rewritten, and the proposal as an inline diff (removed
 * lines struck through, added lines shown highlighted below them). The document itself only changes on Accept.
 */
export type AiOverlay = {
  /** A new nonce re-anchors the bar at `anchor` (a document position); otherwise it follows the text. */
  nonce: number;
  anchor: number;
  pending: { from: number; to: number } | null;
  proposal: string | null;
  /** The proposal is still streaming in: no per-change buttons yet. */
  streaming?: boolean;
  /** Accept (onto the editor) or reject (off the proposal) one change; shown when a proposal has several. */
  onHunk?: (index: number, accept: boolean) => void;
  bar: ReactNode;
};

type HunkAction = (index: number, accept: boolean) => void;

type AiState = {
  host: HTMLElement;
  anchor: number;
  pending: { from: number; to: number } | null;
  proposal: string | null;
  dialect: SqlDialectId;
  controls: boolean;
  onHunk: HunkAction;
};

const setAi = StateEffect.define<AiState | null>();

class BarWidget extends WidgetType {
  readonly host: HTMLElement;
  constructor(host: HTMLElement) {
    super();
    this.host = host;
  }
  eq(other: BarWidget) {
    return other.host === this.host;
  }
  toDOM() {
    return this.host;
  }
  ignoreEvent() {
    return true;
  }
}

/** One change of the proposal: its added lines and, when there are several changes, its own Accept / Reject. */
class HunkWidget extends WidgetType {
  readonly lines: string[];
  readonly dialect: SqlDialectId;
  readonly index: number;
  readonly removed: number;
  readonly controls: boolean;
  readonly onHunk: HunkAction;
  constructor(
    lines: string[],
    dialect: SqlDialectId,
    index: number,
    removed: number,
    controls: boolean,
    onHunk: HunkAction,
  ) {
    super();
    this.lines = lines;
    this.dialect = dialect;
    this.index = index;
    this.removed = removed;
    this.controls = controls;
    this.onHunk = onHunk;
  }
  eq(other: HunkWidget) {
    return other.dialect === this.dialect && other.index === this.index && other.removed === this.removed
      && other.controls === this.controls && other.lines.join("\n") === this.lines.join("\n");
  }
  toDOM() {
    const block = document.createElement("div");
    block.className = this.lines.length ? "cm-ai-added" : "cm-ai-removed-only";
    block.setAttribute("aria-label", this.lines.length
      ? `${this.lines.length} proposed ${this.lines.length === 1 ? "line" : "lines"}`
      : `${this.removed} ${this.removed === 1 ? "line" : "lines"} removed`);
    if (this.controls) {
      const bar = document.createElement("div");
      bar.className = "cm-ai-hunk-actions";
      const button = (label: string, title: string, accept: boolean) => {
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = label;
        b.title = title;
        b.className = accept ? "cm-ai-hunk-accept" : "cm-ai-hunk-reject";
        b.addEventListener("click", () => this.onHunk(this.index, accept));
        return b;
      };
      bar.append(
        button("✓", `Accept this change (${this.index + 1})`, true),
        button("✕", `Reject this change (${this.index + 1})`, false),
      );
      block.append(bar);
    }
    for (const tokens of highlightSql(this.lines.join("\n"), this.dialect)) {
      const line = document.createElement("div");
      line.className = "cm-ai-add";
      for (const token of tokens) {
        const span = document.createElement("span");
        if (token.className) span.className = token.className;
        span.textContent = token.text;
        line.append(span);
      }
      if (!tokens.length) line.append(document.createElement("br"));
      block.append(line);
    }
    return block;
  }
  ignoreEvent() {
    return true;
  }
}

function aiDecorations(state: EditorState, ai: AiState | null): DecorationSet {
  if (!ai) return Decoration.none;
  const doc = state.doc;
  const ranges: Range<Decoration>[] = [];
  let barPos = doc.lineAt(Math.min(ai.anchor, doc.length)).to;
  if (ai.pending && ai.proposal === null) {
    const first = doc.lineAt(Math.min(ai.pending.from, doc.length)).number;
    const last = doc.lineAt(Math.min(Math.max(ai.pending.to - 1, ai.pending.from), doc.length)).number;
    for (let n = first; n <= last; n++) ranges.push(Decoration.line({ class: "cm-ai-pending" }).range(doc.line(n).from));
  }
  if (ai.proposal !== null) {
    const hunks = lineHunks(doc.toString(), ai.proposal);
    const controls = ai.controls && hunks.length > 1;
    hunks.forEach((h, index) => {
      for (let n = h.delFrom; n <= h.delTo; n++) ranges.push(Decoration.line({ class: "cm-ai-del" }).range(doc.line(n).from));
      if (!h.added.length && !controls) return;
      // Before line 1 for an insertion at the top; an empty editor shows its (empty) line first.
      const top = h.after === 0 && doc.length > 0;
      const pos = h.after === 0 ? 0 : doc.line(h.after).to;
      const removed = Math.max(0, h.delTo - h.delFrom + 1);
      const widget = new HunkWidget(h.added, ai.dialect, index, removed, controls, ai.onHunk);
      ranges.push(Decoration.widget({ widget, block: true, side: top ? -1 : 1 }).range(pos));
    });
    const last = hunks.at(-1);
    // Block widgets at position 0 draw above line 1, so a change at the very top keeps the bar under line 1.
    if (last) barPos = doc.line(Math.max(last.after, 1)).to;
  }
  ranges.push(Decoration.widget({ widget: new BarWidget(ai.host), block: true, side: 2 }).range(barPos));
  return Decoration.set(ranges, true);
}

const aiField = StateField.define<{ ai: AiState | null; deco: DecorationSet }>({
  create: () => ({ ai: null, deco: Decoration.none }),
  update(value, tr) {
    let ai = value.ai;
    for (const e of tr.effects) if (e.is(setAi)) ai = e.value;
    if (ai && tr.docChanged) {
      const map = (pos: number) => tr.changes.mapPos(pos);
      ai = { ...ai, anchor: map(ai.anchor), pending: ai.pending && { from: map(ai.pending.from), to: map(ai.pending.to) } };
    }
    if (ai === value.ai) return value;
    return { ai, deco: aiDecorations(tr.state, ai) };
  },
  provide: (f) => EditorView.decorations.from(f, (v) => v.deco),
});

const theme = EditorView.theme(
  {
    "&": { backgroundColor: "var(--code-bg)", color: "var(--code-fg)", fontSize: "13px", height: "100%" },
    "&.cm-focused": { outline: "none" },
    ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "1.55", overflow: "auto" },
    ".cm-content": { caretColor: "var(--code-cursor)", padding: "10px 0" },
    ".cm-cursor, .cm-dropCursor": { borderLeftColor: "var(--code-cursor)", borderLeftWidth: "2px" },
    "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground, ::selection": {
      backgroundColor: "var(--code-selection) !important",
    },
    ".cm-activeLine": { backgroundColor: "var(--code-active-line)" },
    ".cm-selectionMatch": { backgroundColor: "var(--code-match)" },
    ".cm-matchingBracket, &.cm-focused .cm-matchingBracket": { backgroundColor: "var(--code-match)", outline: "1px solid var(--code-gutter-fg)" },
    ".cm-activeLineGutter": { backgroundColor: "var(--code-active-line)", color: "var(--code-fg)" },
    ".cm-lineNumbers .cm-gutterElement": { padding: "0 10px 0 14px", minWidth: "36px" },
    ".cm-foldPlaceholder": { backgroundColor: "var(--code-toolbar-bg)", border: "1px solid var(--code-border)", color: "var(--code-fg)" },
    ".cm-placeholder": { color: "var(--code-gutter-fg)" },
    ".cm-tooltip": { backgroundColor: "var(--code-toolbar-bg)", color: "var(--code-fg)", border: "1px solid var(--code-border)" },
    ".cm-tooltip-autocomplete > ul > li[aria-selected]": { backgroundColor: "var(--code-selection)", color: "var(--code-fg)" },
    ".cm-completionDetail": { color: "var(--code-gutter-fg)", fontStyle: "normal", marginLeft: "1em" },
    ".cm-panels": { backgroundColor: "var(--code-toolbar-bg)", color: "var(--code-fg)", borderColor: "var(--code-border)" },
    ".cm-panels input, .cm-panels button": { color: "var(--code-fg)", backgroundColor: "var(--code-bg)", border: "1px solid var(--code-border)" },
    ".cm-searchMatch": { backgroundColor: "var(--code-search)" },
    ".cm-searchMatch.cm-searchMatch-selected": { backgroundColor: "var(--code-search-current)" },
    ".cm-gutters": { backgroundColor: "var(--code-gutter-bg)", color: "var(--code-gutter-fg)", borderRight: "1px solid var(--code-border)" },
    ".cm-tooltip-autocomplete": { boxShadow: "0 6px 20px rgba(30, 20, 5, 0.14)" },
  },
);

/** `from`/`to`: the main selection (equal when nothing is selected). */
export type EditorStatus = { line: number; col: number; lines: number; chars: number; selection: string; from: number; to: number };

/**
 * IDE-style SQL editor (CodeMirror 6): dialect-aware highlighting and completion (keywords, tables in scope and their
 * columns), brackets, folding, search (⌘F), multi-cursor, ⌘/ comments. ⌘/Ctrl+Enter runs (the selection if any);
 * Shift+Alt+F formats; ⌘/Ctrl+K opens Edit with AI (`onAiEdit`, drawn from `ai`). Controlled: the parent owns the text
 * and the Run/Format/AI actions.
 */
export default function SqlEditor({
  value,
  onChange,
  onRun,
  onFormat,
  onStatus,
  onAiEdit,
  ai = null,
  dialect,
  schema,
  wrap = false,
  insert,
  id,
  ariaLabel = "SQL editor",
  describedBy,
  readOnly = false,
}: {
  value: string;
  onChange: (value: string) => void;
  onRun: (selection: string) => void;
  onFormat?: () => void;
  onStatus?: (status: EditorStatus) => void;
  /** ⌘/Ctrl+K with the main selection. */
  onAiEdit?: (selection: { from: number; to: number }) => void;
  /** The open Edit with AI bar and its proposal; the editor is read-only while a request runs or a proposal shows. */
  ai?: AiOverlay | null;
  dialect: SqlDialectId;
  schema?: SqlSchema;
  wrap?: boolean;
  /** Insert text at the cursor (replacing the selection); a new nonce inserts again. */
  insert?: { text: string; nonce: number } | null;
  id?: string;
  ariaLabel?: string;
  describedBy?: string;
  readOnly?: boolean;
}) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const language = useRef(new Compartment());
  const wrapping = useRef(new Compartment());
  const locking = useRef(new Compartment());
  // The bar's DOM home inside the editor (client only; the bar never shows on the server render).
  const [barHost] = useState(() => {
    if (typeof document === "undefined") return null;
    const el = document.createElement("div");
    el.className = "cm-ai-bar-host";
    return el;
  });
  // Latest callbacks without recreating the editor.
  const callbacks = useRef({ onChange, onRun, onFormat, onStatus, onAiEdit });
  useLayoutEffect(() => {
    callbacks.current = { onChange, onRun, onFormat, onStatus, onAiEdit };
  });

  useEffect(() => {
    if (!host.current) return;
    const status = (v: EditorView) => {
      const s = v.state;
      const head = s.selection.main.head;
      const line = s.doc.lineAt(head);
      const selection = s.selection.ranges.map((r) => s.sliceDoc(r.from, r.to)).join("\n");
      const { from, to } = s.selection.main;
      callbacks.current.onStatus?.({ line: line.number, col: head - line.from + 1, lines: s.doc.lines, chars: s.doc.length, selection, from, to });
    };
    const { ns, defaultTable } = namespace(schema);
    const editor = new EditorView({
      parent: host.current,
      state: EditorState.create({
        doc: value,
        extensions: [
          lineNumbers(),
          highlightActiveLineGutter(),
          foldGutter(),
          history(),
          drawSelection(),
          EditorState.allowMultipleSelections.of(true),
          indentOnInput(),
          bracketMatching(),
          closeBrackets(),
          autocompletion({ activateOnTyping: true, icons: false }),
          rectangularSelection(),
          crosshairCursor(),
          highlightActiveLine(),
          highlightSelectionMatches(),
          search({ top: true }),
          syntaxHighlighting(sqlHighlighter),
          theme,
          placeholderExt("Write SQL (⌘/Ctrl+Enter to run)"),
          aiField,
          locking.current.of([]),
          language.current.of(sql({ dialect: DIALECTS[dialect], schema: ns, defaultTable, upperCaseKeywords: true })),
          wrapping.current.of(wrap ? EditorView.lineWrapping : []),
          keymap.of([
            {
              key: "Mod-Enter",
              preventDefault: true,
              run: (v) => {
                const sel = v.state.selection.main;
                callbacks.current.onRun(sel.empty ? "" : v.state.sliceDoc(sel.from, sel.to));
                return true;
              },
            },
            { key: "Shift-Alt-f", preventDefault: true, run: () => (callbacks.current.onFormat?.(), true) },
            {
              key: "Mod-k",
              preventDefault: true,
              run: (v) => {
                if (!callbacks.current.onAiEdit) return false;
                const { from, to } = v.state.selection.main;
                callbacks.current.onAiEdit({ from, to });
                return true;
              },
            },
            { key: "Mod-/", run: toggleComment },
            ...closeBracketsKeymap,
            ...defaultKeymap,
            ...searchKeymap,
            ...historyKeymap,
            ...foldKeymap,
            ...completionKeymap,
            // Tab indents; Esc then Tab moves focus out of the editor (keyboard users aren't trapped).
            indentWithTab,
          ]),
          EditorView.contentAttributes.of({
            "aria-label": ariaLabel,
            ...(id ? { id } : {}),
            ...(describedBy ? { "aria-describedby": describedBy } : {}),
            spellcheck: "false",
          }),
          EditorView.updateListener.of((u) => {
            if (u.docChanged) callbacks.current.onChange(u.state.doc.toString());
            if (u.docChanged || u.selectionSet) status(u.view);
          }),
        ],
      }),
    });
    view.current = editor;
    status(editor);
    return () => {
      editor.destroy();
      view.current = null;
    };
    // The editor is created once; value, dialect, schema and wrap are synced by the effects below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Text replaced from outside (opened from chat, Preview data, Format, an accepted AI edit): one change covering only
  // what differs, so undo (⌘Z) restores the previous text in one step and the cursor lands after the change.
  useEffect(() => {
    const v = view.current;
    if (!v) return;
    const current = v.state.doc.toString();
    if (current === value) return;
    const change = minimalChange(current, value);
    v.dispatch({
      changes: change,
      selection: { anchor: change.from + change.insert.length },
      scrollIntoView: true,
    });
  }, [value]);

  const aiOpen = !!ai;
  const aiLocked = !!ai && (ai.pending !== null || ai.proposal !== null);
  const anchored = useRef<number | null>(null);
  // Widgets keep one stable handler; it forwards to the latest overlay's.
  const hunkAction = useRef<HunkAction | undefined>(undefined);
  useLayoutEffect(() => {
    hunkAction.current = ai?.onHunk;
  });
  const [onHunk] = useState<HunkAction>(() => (index: number, accept: boolean) => hunkAction.current?.(index, accept));
  // Layout effect: the bar is in the document before its own effects run (it focuses its prompt there).
  useLayoutEffect(() => {
    const v = view.current;
    if (!v || !barHost) return;
    if (!ai) {
      if (anchored.current === null) return;
      anchored.current = null;
      v.dispatch({ effects: setAi.of(null) });
      v.focus();
      return;
    }
    // A new nonce anchors the bar where it was opened; later updates keep the anchor as mapped through edits.
    const current = v.state.field(aiField).ai;
    const anchor = anchored.current === ai.nonce && current ? current.anchor : ai.anchor;
    anchored.current = ai.nonce;
    v.dispatch({
      effects: [
        setAi.of({
          host: barHost, anchor: Math.min(anchor, v.state.doc.length), pending: ai.pending, proposal: ai.proposal, dialect,
          controls: !ai.streaming && !!ai.onHunk, onHunk,
        }),
        EditorView.scrollIntoView(Math.min(ai.pending?.to ?? anchor, v.state.doc.length), { y: "nearest", yMargin: 120 }),
      ],
    });
    // The bar node changes every render; only what the editor draws matters here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ai?.nonce, ai?.anchor, ai?.pending?.from, ai?.pending?.to, ai?.proposal, ai?.streaming, aiOpen, dialect, barHost]);

  useEffect(() => {
    view.current?.dispatch({ effects: locking.current.reconfigure(aiLocked || readOnly ? EditorState.readOnly.of(true) : []) });
  }, [aiLocked, readOnly]);

  useEffect(() => {
    const { ns, defaultTable } = namespace(schema);
    const editor = view.current;
    if (!editor) return;
    closeCompletion(editor);
    editor.dispatch({
      effects: language.current.reconfigure(sql({ dialect: DIALECTS[dialect], schema: ns, defaultTable, upperCaseKeywords: true })),
    });
  }, [dialect, schema]);

  useEffect(() => {
    const v = view.current;
    if (!v || !insert) return;
    v.dispatch(v.state.replaceSelection(insert.text), { scrollIntoView: true });
    v.focus();
  }, [insert]);

  useEffect(() => {
    view.current?.dispatch({ effects: wrapping.current.reconfigure(wrap ? EditorView.lineWrapping : []) });
  }, [wrap]);

  return (
    <>
      <div ref={host} className="sqled-editor" />
      {ai && barHost && createPortal(ai.bar, barHost)}
    </>
  );
}
