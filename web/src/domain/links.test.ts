import { describe, expect, it } from "vitest";
import { linkLabel } from "./view";

describe("linkLabel", () => {
  it("shows a declared link with its date, and late when it was filed late", () => {
    expect(
      linkLabel({ type: "declared_interest", declared: true, declared_on: "2024-04-15", declared_late: false }),
    ).toEqual({ kind: "declared", text: "declared interest: declared on 2024-04-15", late: false });
    expect(
      linkLabel({ type: "declared_interest", declared: true, declared_on: "2025-06-01", declared_late: true }).text,
    ).toBe("declared interest: declared on 2025-06-01 · late");
  });

  it("never says on time when the timing is not known", () => {
    expect(linkLabel({ type: "x", declared: true, declared_on: "2025-06-01" }).text).toContain("timing not determinable");
  });

  it("calls only declared: false hidden, and an absent declared not checked", () => {
    expect(linkLabel({ type: "shares_pay_account", declared: false }).kind).toBe("hidden");
    const unchecked = linkLabel({ type: "shares_pay_account" });
    expect(unchecked.kind).toBe("unchecked");
    expect(unchecked.text).not.toMatch(/hidden/i);
  });
});
