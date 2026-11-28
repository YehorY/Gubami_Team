import { describe, expect, it } from "vitest";
import { reasonProblems } from "./promotion";

const ok = "Prepared and approved every payment to an employee with no badge, benefits or tax record.";

describe("promotion reason rules", () => {
  it("accepts a plain, specific reason", () => {
    expect(reasonProblems(ok, ["Robin X. Sampleton"])).toEqual([]);
  });

  it("refuses short, quoted, hedged, ID-bearing or naming text", () => {
    expect(reasonProblems("Too short.")).toEqual([expect.stringContaining("Too short")]);
    expect(reasonProblems(`${ok} "quoted"`)).toEqual([expect.stringContaining("not allowed")]);
    expect(reasonProblems(`${ok} It seems so.`)).toEqual([expect.stringContaining("hedging")]);
    expect(reasonProblems(`${ok} May-be.`)).toEqual([expect.stringContaining("hedging")]);
    expect(reasonProblems(`${ok} See GJ-2025-0003318.`)).toEqual([expect.stringContaining("IDs")]);
    expect(reasonProblems(`${ok} Sampleton keyed it.`, ["Robin X. Sampleton"])).toEqual([
      expect.stringContaining("Robin X. Sampleton"),
    ]);
  });
});
