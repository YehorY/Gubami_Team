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

export interface CsvHit {
  /** Index of the header row; rows above it are the file's preamble. */
  header: number;
  row: number | null;
  column: number | null;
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
  let row: number | null = null;
  if (ref?.row_key) {
    const i = rows.findIndex((r, index) => index > header && r[0]?.trim() === ref.row_key);
    if (i >= 0) row = i;
  }
  if (row == null && ref?.row != null && header + ref.row < rows.length) row = header + ref.row;
  // A `field` ref into a CSV names its row only in the free-text note ("row 9 (...) vs row 3 (...)").
  const noted = ref?.type === "field" ? /\brow (\d+)\b/.exec(ref.note ?? "") : null;
  if (row == null && noted && header + Number(noted[1]) < rows.length) row = header + Number(noted[1]);

  let column: number | null = null;
  if (ref?.field) {
    const i = (rows[header] ?? []).findIndex((c) => loose(c) === loose(ref.field!));
    if (i >= 0) column = i;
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
  return { header, row, column };
}
