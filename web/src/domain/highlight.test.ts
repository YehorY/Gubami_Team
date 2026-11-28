import { describe, expect, it } from "vitest";
import { locateCsv, locatePassage, parseCsv } from "./highlight";

const csv = [
  "employee_id,name,department,bank_account",
  'p-99412,"Sampleton, Robin X.",Finance,…3318',
  'p-99917,"Vacant ""seat""",Operations,…4471',
  "p-99655,Morgan A. Testwell,Payroll,…4471",
].join("\r\n");

describe("parseCsv", () => {
  it("reads quoted cells with commas and doubled quotes", () => {
    const rows = parseCsv(csv);
    expect(rows).toHaveLength(4);
    expect(rows[1][1]).toBe("Sampleton, Robin X.");
    expect(rows[2][1]).toBe('Vacant "seat"');
  });
});

describe("locatePassage", () => {
  it("matches across tags and whitespace and drops a trailing ellipsis", () => {
    const texts = ["Limit: ", "500", ".00 per claim (", "see", " POL-EXP)."];
    expect(locatePassage(texts, "Limit: 500.00 per claim (see POL-EXP).")).toEqual([
      [0, 0, 6],
      [1, 0, 3],
      [2, 0, 15],
      [3, 0, 3],
      [4, 1, 10],
    ]);
    expect(locatePassage(["A", "B"], "A B")).toEqual([
      [0, 0, 1],
      [1, 0, 1],
    ]);
    expect(locatePassage(["Supplier invoices are paid"], "Supplier  invoices…")).toEqual([[0, 0, 17]]);
    expect(locatePassage(["nothing"], "else")).toBeNull();
  });
});

describe("locateCsv", () => {
  const rows = parseCsv(csv);

  it("finds the row by its first cell and the cell by the field name", () => {
    expect(locateCsv(rows, { type: "row", row_key: "p-99917", field: "bank account" })).toEqual({
      header: 0,
      row: 2,
      column: 3,
    });
  });

  // API_CONTRACT.md 0.3: "row_key ... is a check, not an ID, and may repeat in other files. Use row to find the row."
  it("finds the row by its number and reports a row key that disagrees", () => {
    expect(locateCsv(rows, { type: "row", row: 1, row_key: "p-99655" })).toMatchObject({ row: 1, keyMismatch: true });
    expect(locateCsv(rows, { type: "row", row: 3, row_key: "p-99655" })).toEqual({ header: 0, row: 3, column: null });
  });

  it("uses the row key only when there is no row number", () => {
    expect(locateCsv(rows, { type: "row", row_key: "p-99655" }).row).toBe(3);
  });

  it("counts the row number from the header, after a preamble", () => {
    const withPreamble = [["Staff directory"], ["as of 2025-12-31"], ...rows];
    expect(locateCsv(withPreamble, { type: "row", row: 2, header_line: 2 })).toMatchObject({
      header: 2,
      row: 4,
    });
  });

  it("takes the first empty record as the end of a records preamble (CRLF)", () => {
    const records = parseCsv(
      ["Record,Register of disclosed outside interests", 'Source,"Mockridge Fabrication, Inc."', "", "Filed on,Person,Interest", "2024-01-02,A,x", "2024-04-15,B,y"].join("\r\n"),
    );
    expect(locateCsv(records, { type: "row", row: 2, row_key: "2024-04-15" })).toMatchObject({ header: 3, row: 5 });
  });

  it("reads the row of a field ref into a CSV from its note", () => {
    const doc = parseCsv(["Record,Payroll register", "", "Employee no,Name,Pay account", "1,A,x", "2,B,y"].join("\n"));
    expect(locateCsv(doc, { type: "field", field: "Pay account", document_value: "…y", note: "row 2 (B) vs row 1 (A)" })).toEqual({
      header: 2,
      row: 4,
      column: 2,
    });
  });

  it("finds a cell by its value when nothing else is given", () => {
    expect(locateCsv(rows, { type: "field", quote: "…3318" })).toEqual({ header: 0, row: 1, column: 3 });
  });

  // Task 40: the change-history shape: a key/value preamble, a table, then a titled second table.
  const history = parseCsv(
    [
      "Record,Change history about a ledger entry",
      'Source,"Mockridge Fabrication, Inc."',
      "Journal entry,GJ-2025-0099001",
      "Supplier onboarded by,Morgan E. Phantomly (p-99001)",
      "",
      "Changed at,Changed by,Record,Record type,Field,Old value,New value",
      "2025-05-07 17:07,Casey L. Placeholder (p-99002),p-99003,people,record,-,created",
      "",
      "HR actions on the employee record",
      "HR action,Effective on,Amount,Approved by,Reference",
      "None recorded,-,-,-,-",
    ].join("\n"),
  );

  it("marks the cell a field ref names by header_line, row and column, below a preamble", () => {
    const ref = {
      type: "field",
      field: "Changed by",
      quote: "Casey L. Placeholder (p-99002)",
      row: 1,
      row_key: "2025-05-07 17:07",
      header_line: 5,
    };
    expect(locateCsv(history, ref)).toEqual({ header: 5, row: 6, column: 1 });
    expect(history[6][1]).toBe("Casey L. Placeholder (p-99002)");
  });

  it("marks a row of the second, titled table by its own header line", () => {
    expect(locateCsv(history, { type: "field", field: "HR action", row: 1, row_key: "None recorded", header_line: 9 })).toEqual({
      header: 9,
      row: 10,
      column: 0,
    });
  });

  it("marks a preamble key's value when the ref names a key above the header", () => {
    expect(locateCsv(history, { type: "field", field: "Supplier onboarded by", quote: "Morgan E. Phantomly (p-99001)" })).toEqual({
      header: 5,
      row: 3,
      column: 1,
    });
  });

  it("points at nothing when the reference says there is no matching row", () => {
    expect(locateCsv(rows, { type: "row", row: null, note: "no matching row" })).toEqual({
      header: 0,
      row: null,
      column: null,
    });
  });
});
