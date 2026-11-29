import { describe, expect, it } from "vitest";
import { createMockSnapshot } from "../data/mock";
import { AI_LABEL, citationParts, mockBriefing } from "./briefing";

const A = "doc-0123456789abcdef0123";
const B = "doc-ffffffffffffffffffff";

describe("citationParts", () => {
  it("makes a citation of each cited id, a link only for a document of the case", () => {
    const parts = citationParts({ text: "He changed the account.", cites: [A, B] }, new Set([A]));
    expect(parts).toEqual([
      { kind: "text", text: "He changed the account." },
      { kind: "cite", id: A, known: true },
      { kind: "cite", id: B, known: false },
    ]);
  });

  it("keeps an id written in the text in place and does not repeat it", () => {
    const parts = citationParts({ text: `The record ${A} shows it.`, cites: [A] }, new Set([A]));
    expect(parts).toEqual([
      { kind: "text", text: "The record " },
      { kind: "cite", id: A, known: true },
      { kind: "text", text: " shows it." },
    ]);
  });

  it("a sentence without citations is plain text", () => {
    expect(citationParts({ text: "Plain.", cites: [] }, new Set())).toEqual([{ kind: "text", text: "Plain." }]);
  });
});

describe("mockBriefing", () => {
  it("labels the AI part and cites only documents of the case", () => {
    const snapshot = createMockSnapshot();
    const h = snapshot.findings[0].hypothesis_id;
    const b = mockBriefing(snapshot, h);
    expect(b.ai_label).toBe(AI_LABEL);
    expect(b.deterministic.elements.map((e) => e.element)).toEqual(["contradiction", "own_benefit", "knowledge"]);
    const ids = new Set(b.deterministic.documents.map((d) => d.document_id));
    for (const s of b.ai?.explanation ?? []) for (const c of s.cites) expect(ids.has(c)).toBe(true);
  });
});
