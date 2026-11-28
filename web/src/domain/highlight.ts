import type { Ref } from "./contract";

// Finding the place a reference points to inside a file's own content.

/** A small CSV reader: quoted cells, doubled quotes, commas and line breaks inside quotes. */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') {
        cell += '"';
        i++;
      } else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === ",") {
      row.push(cell);
      cell = "";
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else cell += ch;
  }
  if (cell !== "" || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }
  return rows;
}

/** A piece of text in one node: `[node index, start offset, end offset)`. */
export type TextSpan = [number, number, number];

/**
 * Where a passage sits in a page's text nodes, by the contract's passage rule: a trailing `…` is
 * dropped, all whitespace is removed from both sides, and the text may run across tags. Returns the
 * spans to mark (one per text node it touches), or null.
 */
export function locatePassage(texts: string[], passage: string | null | undefined): TextSpan[] | null {
  const wanted = (passage ?? "").replace(/…\s*$/, "").replace(/\s+/g, "");
  if (!wanted) return null;
  // The squashed page text, with the node and offset of every character kept.
  const where: [number, number][] = [];
  let squashed = "";
  texts.forEach((text, n) => {
    for (let i = 0; i < text.length; i++) {
      if (/\s/.test(text[i])) continue;
      squashed += text[i];
      where.push([n, i]);
    }
  });
  const at = squashed.indexOf(wanted);
  if (at < 0) return null;
  const spans: TextSpan[] = [];
  for (let k = at; k < at + wanted.length; k++) {
    const [n, i] = where[k];
    const last = spans[spans.length - 1];
    if (last && last[0] === n) last[2] = i + 1;
    else spans.push([n, i, i + 1]);
  }
  return spans;
}

export interface CsvHit {
  /** Index of the header row; rows above it are the file's preamble. */
  header: number;
  row: number | null;
  column: number | null;
  /** The row `row` points to does not start with `row_key`: the file and the reference disagree. */
  keyMismatch?: boolean;
}

const loose = (value: string) => value.trim().toLowerCase().replace(/[\s_-]+/g, " ");

/**
 * Which row and cell a reference means. `row_key` (the row's first cell) wins over `row`
 * (the 1-based data row after the header), because it survives a miscounted preamble.
 */
/**
 * The header row: `ref.header_line` when sent; otherwise the row after the first empty record, as
 * API_CONTRACT.md defines the records CSVs (`Key,Value` preamble, one blank line, header, rows; the
 * golden document CSVs have the same shape); otherwise line 0.
 */
export function headerRow(rows: string[][], ref?: Ref | null): number {
  const last = Math.max(rows.length - 1, 0);
  if (ref?.header_line != null) return Math.min(Math.max(ref.header_line, 0), last);
  const blank = rows.findIndex((r) => r.every((c) => c.trim() === ""));
  return blank >= 0 && blank + 1 < rows.length ? blank + 1 : 0;
}

export function locateCsv(rows: string[][], ref: Ref | null | undefined): CsvHit {
  const header = headerRow(rows, ref);
  // API_CONTRACT.md 0.3: `row` finds the row; `row_key` (its first cell, which may repeat, e.g. a
  // date) only checks it. The key is searched for only when there is no usable row number.
  let row: number | null = null;
  let keyMismatch = false;
  if (ref?.row != null && header + ref.row < rows.length) {
    row = header + ref.row;
    keyMismatch = !!ref.row_key && rows[row][0]?.trim() !== ref.row_key.trim();
  } else if (ref?.row_key) {
    const i = rows.findIndex((r, index) => index > header && r[0]?.trim() === ref.row_key);
    if (i >= 0) row = i;
  }
  // A `field` ref into a CSV names its row only in the free-text note ("row 9 (...) vs row 3 (...)").
  const noted = ref?.type === "field" ? /\brow (\d+)\b/.exec(ref.note ?? "") : null;
  if (row == null && noted && header + Number(noted[1]) < rows.length) row = header + Number(noted[1]);

  let column: number | null = null;
  if (ref?.field) {
    const i = (rows[header] ?? []).findIndex((c) => loose(c) === loose(ref.field!));
    if (i >= 0) column = i;
  }
  // Task 40: a key of the preamble above the header (`Supplier onboarded by,<value>`): its value cell.
  if (row == null && column == null && ref?.type === "field" && ref.field) {
    const i = rows.findIndex((r, index) => index < header && r.length > 1 && loose(r[0]) === loose(ref.field!));
    if (i >= 0) return { header, row: i, column: 1 };
  }
  const value = ref?.quote ?? ref?.document_value;
  if (value && column == null) {
    if (row != null) {
      const i = rows[row].findIndex((c) => c.trim() === value);
      if (i >= 0) column = i;
    } else {
      for (let r = header + 1; r < rows.length && row == null; r++) {
        const i = rows[r].findIndex((c) => c.trim() === value);
        if (i >= 0) {
          row = r;
          column = i;
        }
      }
    }
  }
  return keyMismatch ? { header, row, column, keyMismatch } : { header, row, column };
}
