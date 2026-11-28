// The promotion reason rules from API_CONTRACT.md ("Auditor promotion of a strong candidate").
// The server is the authority and refuses the text (`400 reason_invalid`); this check only lets the
// auditor see the rules up front and fix the text before sending it. It never cleans the text.

export const REASON_RULES = [
  "30 to 400 characters.",
  "Plain characters only: letters, digits, spaces and . , ; : ( ) - ' / %. No quotation marks, line breaks or other symbols.",
  "No document, entry, account or person IDs, and no run of 5 or more digits.",
  "No name of any staff member other than the accused.",
  "No hedging: not probably, I suspect, maybe, possibly, perhaps, I think, believe, seems, might, in my view.",
] as const;

export const REASON_LIMITS = [30, 400] as const;

const ALLOWED = /^[A-Za-z0-9 .,;:()\-'/%]*$/;
const ID_TOKEN = /\b(?:doc-[0-9a-f]|GJ-\d|JEL-\d|EV-\d|H-\d|F-\d|R-\d|p-\d|acc_|ACCT-\d)/i;
const LONG_DIGITS = /\d{5,}/;
const HEDGES = [
  "probably",
  "i suspect",
  "maybe",
  "possibly",
  "perhaps",
  "i think",
  "believe",
  "seems",
  "seem",
  "might",
  "in my view",
  "likely",
  "apparently",
  "allegedly",
  "presumably",
];

const words = (text: string) =>
  text
    .normalize("NFKC")
    .toLowerCase()
    // punctuation between letters is removed, so "may-be" reads as "maybe"
    .replace(/(?<=\p{L})[.,;:()\-'/%]+(?=\p{L})/gu, "")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();

/**
 * What is wrong with a promotion reason, in plain sentences; empty when it passes the rules this
 * page can check. `otherStaff` are the names of every staff member except the accused.
 */
export function reasonProblems(reason: string, otherStaff: string[] = []): string[] {
  const problems: string[] = [];
  const n = reason.length;
  if (n < REASON_LIMITS[0]) problems.push(`Too short: ${n} of at least ${REASON_LIMITS[0]} characters.`);
  if (n > REASON_LIMITS[1]) problems.push(`Too long: ${n} of at most ${REASON_LIMITS[1]} characters.`);
  if (!ALLOWED.test(reason)) {
    const bad = [...new Set([...reason].filter((c) => !ALLOWED.test(c)))].map((c) =>
      c === "\n" || c === "\r" ? "line break" : c.trim() ? c : "an invisible character",
    );
    problems.push(`Characters not allowed: ${bad.join(" ")}`);
  }
  if (ID_TOKEN.test(reason) || LONG_DIGITS.test(reason)) {
    problems.push("Remove IDs and long numbers: name what the documents show, not their IDs.");
  }
  const text = ` ${words(reason)} `;
  const hedge = HEDGES.find((h) => text.includes(` ${h} `));
  if (hedge) problems.push(`No hedging: "${hedge}".`);
  const named = otherStaff.flatMap((full) => {
    const parts = words(full)
      .split(" ")
      .filter((p) => p.length > 2);
    return parts.some((p) => text.includes(` ${p} `)) ? [full] : [];
  });
  if (named.length) problems.push(`Names another staff member: ${named.join(", ")}.`);
  return problems;
}
