// One-sentence descriptions of the schemes the investigation looks for, in the
// organisers' own terms (audit-clue docs, "what wrongdoing looks like in company books").
// A scheme without an entry here is shown by name only.

const SCHEMES: Record<string, string> = {
  phantom_supplier:
    "Payments to a supplier nobody can find, or one that belongs to an employee: no real address, or bank details that match an employee.",
  fast_payment: "A supplier paid within days although its terms allow much longer.",
  split_purchases: "Several orders just below an approval limit: same supplier, same week.",
  duplicate_payments:
    "The same supplier, order and amount paid a second time, sometimes into a different account.",
  ghost_payroll:
    "Salary going to a person with no manager, no time records, or a shared bank account.",
  expense_claims:
    "A claim for more than was spent: more than the receipt states, or the same receipt claimed twice.",
  self_or_over_limit:
    "An entry approved by the person who prepared it, or above that person's approval limit.",
  period_end_sales: "Revenue booked just before year-end that is reversed or credited just after.",
  costs_as_assets: "Everyday spending booked as equipment or projects, so profit looks higher.",
  price_drift: "The same item costs more each time for one supplier, approved by the same person.",
};

export const schemeDescription = (scheme: string): string | null => SCHEMES[scheme] ?? null;

/** Limits the organisers' API puts on an accusation. */
export const ACCUSATION_LIMITS = {
  entries: [1, 100],
  documents: [1, 20],
  reasoning: [50, 4000],
} as const;
