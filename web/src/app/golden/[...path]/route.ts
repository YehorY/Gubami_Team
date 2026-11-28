import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { parseCsv } from "../../../domain/highlight";
import { inside } from "./inside";

// Serves the backend's golden mocks (tests/golden at the repo root) so the UI can be
// checked against the exact files the backend validates: /golden/snapshot.json,
// /golden/run.jsonl, /golden/documents/<document_id> and /golden/records/<path>.

const GOLDEN = path.join(process.cwd(), "..", "tests", "golden");

const TYPES: Record<string, string> = {
  ".json": "application/json",
  ".jsonl": "application/x-ndjson",
  ".html": "text/html; charset=utf-8",
  ".csv": "text/csv; charset=utf-8",
  ".pdf": "application/pdf",
};

// Golden files are the repo's synthetic test data. They are served inert: never sniffed, and an
// HTML page is sandboxed so it cannot run script in the app's origin.
const HEADERS = {
  "x-content-type-options": "nosniff",
  "content-security-policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:",
  "cache-control": "no-store",
};

async function locate(parts: string[]): Promise<string | null> {
  if (parts.length === 1 && (parts[0] === "snapshot.json" || parts[0] === "run.jsonl")) {
    return path.join(GOLDEN, parts[0]);
  }
  // Documents are stored as <document_id>__<kind>-<subject>.<ext>.
  if (parts.length === 2 && parts[0] === "documents" && /^[\w-]+$/.test(parts[1])) {
    const dir = path.join(GOLDEN, "documents");
    const file = (await readdir(dir).catch(() => [])).find((f) => f.startsWith(`${parts[1]}__`));
    return file ? path.join(dir, file) : null;
  }
  // Records (contract 0.3): like GET /records/{path}, only index.csv and the paths it lists, exactly.
  if (parts[0] === "records" && parts.length > 1) {
    let wanted: string;
    try {
      wanted = parts.slice(1).map(decodeURIComponent).join("/");
    } catch {
      return null; // a malformed %-escape is a missing file, not a 500
    }
    const index = await readFile(path.join(GOLDEN, "records", "index.csv"), "utf8").catch(() => "");
    const listed = parseCsv(index)
      .slice(1)
      .map((row) => row[0])
      .filter(Boolean);
    if (wanted !== "index.csv" && !listed.includes(wanted)) return null;
    return inside(path.join(GOLDEN, "records"), wanted);
  }
  return null;
}

export async function GET(_request: Request, ctx: RouteContext<"/golden/[...path]">) {
  const { path: parts } = await ctx.params;
  const file = await locate(parts);
  // Turbopack warns that this read is dynamic: `file` is from locate() (fixed names, the documents
  // directory listing, or an index.csv path checked by inside()), so it cannot leave tests/golden.
  const body = file ? await readFile(file).catch(() => null) : null;
  if (!file || !body) return new Response("Not found", { status: 404, headers: HEADERS });
  return new Response(body, {
    headers: { ...HEADERS, "content-type": TYPES[path.extname(file)] ?? "application/octet-stream" },
  });
}
