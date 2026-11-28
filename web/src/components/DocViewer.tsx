"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { Backend } from "@/data/backend";
import type { Ref, Snapshot } from "@/domain/contract";
import { locateCsv, locatePassage, parseCsv } from "@/domain/highlight";
import { findNode, formatRef, humanize, money } from "@/domain/view";
import { Caps, docStatus, smallButton, type ViewerTarget } from "./ui";

const PARSER: Record<string, string> = { csv: "CSV", html: "HTML", pdf_text: "PDF text" };

interface Props {
  snapshot: Snapshot;
  backend: Backend;
  target: ViewerTarget;
  onClose: () => void;
}

/** Opens the source a reference names, next to the value it was compared with. */
export function DocViewer({ snapshot, backend, target, onClose }: Props) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const ref = target.ref ?? null;
  // The document the auditor clicked wins; otherwise the one the ref or the id names; an entry's
  // first document only when nothing more precise was given.
  const doc =
    target.document ??
    (ref?.document_id || target.documentId
      ? snapshot.documents.find((d) => d.document_id === (ref?.document_id ?? target.documentId))
      : target.entryId
        ? snapshot.documents.find((d) => d.entry_id === target.entryId)
        : undefined);
  const status = docStatus(doc?.status ?? "served");
  const unavailable = doc?.status === "unavailable";
  // A requested document, or (contract 0.3) a file from the company records by its path.
  const viewUrl = doc && !unavailable ? doc.view_url : ref?.view_url;
  // The file itself: fetched once, then shown with the referenced place marked.
  const [file, setFile] = useState<LoadedFile | null>(null);
  useEffect(() => {
    if (!viewUrl) return;
    let alive = true;
    let objectUrl: string | null = null;
    const contentType = doc?.content_type ?? "";
    (async () => {
      try {
        const blob = await backend.fetchDocument(viewUrl);
        const type = (blob.type || contentType).toLowerCase();
        let next: LoadedFile;
        if (/csv/.test(type) || /\.csv$/i.test(viewUrl)) next = { viewUrl, kind: "csv", text: await blob.text() };
        else if (/html/.test(type)) next = { viewUrl, kind: "html", text: await blob.text() };
        else if (/pdf/.test(type) || /^image\/(png|jpeg|gif)$/.test(type)) {
          // Only a PDF goes into an unsandboxed frame (a sandbox breaks the browser's PDF viewer);
          // images are <img>; everything else is shown as text, never run.
          objectUrl = URL.createObjectURL(new Blob([blob], { type: /pdf/.test(type) ? "application/pdf" : type }));
          next = { viewUrl, kind: /pdf/.test(type) ? "pdf" : "image", url: objectUrl };
        } else next = { viewUrl, kind: "text", text: await blob.text() };
        if (alive) setFile(next);
        else if (objectUrl) URL.revokeObjectURL(objectUrl);
      } catch (e) {
        if (alive) setFile({ viewUrl, kind: "error", text: e instanceof Error ? e.message : String(e) });
      }
    })();
    return () => {
      alive = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [viewUrl, backend, doc?.content_type]);
  const current = file && file.viewUrl === viewUrl ? file : null;
  const loading = !!viewUrl && !current;
  const id = doc?.document_id ?? ref?.document_id ?? ref?.file ?? target.entryId ?? "reference";
  const entries = ref?.type === "entries" ? (ref.entry_ids ?? []) : [];
  const reference = ref
    ? formatRef(ref)
    : `${target.entryId} · ${doc?.request_id ? `request ${doc.request_id}` : "requested document"}`;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Source"
      onClick={onClose}
      className="absolute inset-0 z-20 flex items-center justify-center bg-scrim"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="flex h-[660px] max-h-[92%] w-[1120px] max-w-[94%] flex-col overflow-hidden rounded-md bg-surface shadow-dialog"
      >
        <div className="flex flex-none items-center gap-3 whitespace-nowrap border-b border-line px-4 py-2.5">
          <span className="font-mono text-base font-semibold">{id}</span>
          {doc?.filename && <span className="text-base">{doc.filename}</span>}
          {doc?.content_type && (
            <span className="rounded-sm border border-line2 px-2 py-px text-xs">{doc.content_type}</span>
          )}
          {ref?.page != null && <span className="text-sm text-ink3">page {ref.page}</span>}
          {doc && (
            <span
              className="rounded-sm px-2 py-px text-xs font-semibold"
              style={{ color: status.color, border: `1px ${doc.status === "served" ? "solid" : "dashed"} ${status.color}` }}
            >
              {status.mark} {status.label}
            </span>
          )}
          {doc?.parsed_by && doc.parsed_by !== "none" && (
            <span
              className="rounded-sm border border-line2 px-2 py-px text-xs"
              title="Which reader extracted the facts from this file (documents[].parsed_by)"
            >
              {doc.parsed_by === "gemini" ? "read by Gemini" : `read by the ${PARSER[doc.parsed_by] ?? doc.parsed_by} parser`}
            </span>
          )}
          <span className="flex-1" />
          <button type="button" className={smallButton} onClick={onClose}>
            Close
          </button>
        </div>
        <div className="grid min-h-0 flex-1 grid-cols-[1fr_360px]">
          <div className="flex items-start justify-center overflow-auto bg-bg p-6">
            {loading ? (
              <p className="self-center text-sm text-ink3">Loading the file…</p>
            ) : current?.kind === "csv" ? (
              <CsvTable text={current.text ?? ""} reference={ref} />
            ) : current?.kind === "html" ? (
              <HtmlPage title={id} html={current.text ?? ""} quote={ref?.quote ?? ref?.passage ?? ref?.document_value} />
            ) : current?.kind === "pdf" ? (
              <iframe
                title={id}
                src={ref?.page != null ? `${current.url}#page=${ref.page}` : current.url}
                className="h-full w-full border border-line2 bg-white"
              />
            ) : current?.kind === "image" ? (
              // eslint-disable-next-line @next/next/no-img-element -- a blob URL fetched with the token
              <img src={current.url} alt={id} className="max-h-full max-w-full border border-line2 bg-white" />
            ) : current?.kind === "text" ? (
              <pre className="w-full overflow-auto bg-paper p-4 font-mono text-xs whitespace-pre-wrap shadow-sheet">
                {current.text}
              </pre>
            ) : unavailable ? (
              <div className="flex min-h-[360px] w-[560px] flex-col items-center justify-center gap-2 border-[1.5px] border-dotted border-ink3 bg-surface p-8 text-center">
                <span className="text-3xl text-ink3">✕</span>
                <span className="text-lg font-semibold">Document unavailable</span>
                <span className="max-w-[380px] text-base text-pretty text-ink2">
                  {doc?.reason ?? "The organisers did not serve this document."} Recorded as a gap. This entry
                  cannot support a level 4 claim.
                </span>
              </div>
            ) : entries.length > 0 ? (
              <div className="flex w-full flex-col gap-3">
                {entries.map((entryId) => (
                  <LedgerEntry key={entryId} snapshot={snapshot} entryId={entryId} />
                ))}
              </div>
            ) : (
              <div className="flex min-h-[420px] w-[560px] flex-col gap-3.5 bg-paper px-11 py-10 text-base shadow-sheet">
                <div className="text-lg font-semibold">{doc?.filename ?? ref?.file ?? id}</div>
                {ref?.field && (
                  <div className="grid grid-cols-[150px_1fr] gap-2.5 border-t border-line bg-mark px-1.5 py-2 outline-2 outline-ink">
                    <span className="text-ink3">{humanize(ref.field)}</span>
                    <span className="font-mono font-semibold">{ref.document_value ?? "—"}</span>
                  </div>
                )}
                {ref?.passage && (
                  <div className="border-t border-line bg-mark px-1.5 py-2 font-semibold outline-2 outline-ink">
                    {ref.passage}
                  </div>
                )}
                {ref?.type === "row" && (
                  <div className="grid grid-cols-[150px_1fr] gap-2.5 border-t border-line bg-mark px-1.5 py-2 outline-2 outline-ink">
                    <span className="text-ink3">{ref.row != null ? `row ${ref.row}` : "search"}</span>
                    <span className="font-mono font-semibold">{ref.note ?? "referenced row"}</span>
                  </div>
                )}
                <div className="mt-auto text-xs text-ink3">
                  {current?.kind === "error"
                    ? `The file could not be opened: ${current.text} The highlight shows what the reference points to.`
                    : "This source has no file to open. The highlight shows what the reference points to."}
                </div>
              </div>
            )}
          </div>
          <div className="flex flex-col gap-3.5 overflow-auto border-l border-line p-5">
            <div>
              <Caps>Reference</Caps>
              <div className="font-mono text-sm">{reference}</div>
              {ref?.row_key && (
                <div className="text-xs text-ink3">
                  row starts with <span className="font-mono text-ink">{ref.row_key}</span>
                </div>
              )}
            </div>
            {ref?.type === "field" && (
              <div className="flex flex-col gap-1.5 rounded border border-line2 px-3 py-2.5">
                <span className="text-base font-semibold">{humanize(ref.field ?? "field")}</span>
                {ref.registry_value != null && (
                  <div className="text-sm">
                    <div className="text-ink3">Registry or ledger value</div>
                    <div className="font-mono text-base">{ref.registry_value}</div>
                  </div>
                )}
                <div className="text-sm">
                  <div className="text-ink3">
                    Document · {ref.document_id}
                    {ref.page != null ? ` · page ${ref.page}` : ""}
                  </div>
                  <div className="inline-block bg-mark px-1 font-mono text-base font-semibold">
                    {ref.document_value ?? "—"}
                  </div>
                </div>
              </div>
            )}
            {target.summary && <div className="text-sm font-semibold text-pretty">{target.summary}</div>}
            {doc?.fields && doc.fields.length > 0 && (
              <div className="flex flex-col gap-1.5">
                <Caps>What was read from this document</Caps>
                <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 rounded border border-line2 px-3 py-2 text-sm">
                  {doc.fields.map((f, i) => {
                    const cited = ref?.field === f.field;
                    return (
                      <div key={`${i}-${f.field}`} className="contents">
                        <dt className={cited ? "font-semibold" : "text-ink3"}>{humanize(f.field)}</dt>
                        <dd className={`font-mono ${cited ? "bg-mark px-1 font-semibold" : ""}`}>{f.value}</dd>
                      </div>
                    );
                  })}
                </dl>
              </div>
            )}
            {target.level != null && (
              <div className="text-sm text-pretty text-ink3">
                {target.source === "document"
                  ? `Level ${target.level} evidence from a requested document. Only a requested document can reach level 4.`
                  : `Level ${target.level} evidence from the data. It cannot carry an accusation on its own.`}
              </div>
            )}
            <div className="mt-auto text-xs text-ink3">
              document states: ● served · ◐ partial · ✕ unavailable · ≈ poor quality
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

/** One ledger entry as the ledger holds it: header, the preparer's memo, and every line. */
function LedgerEntry({ snapshot, entryId }: { snapshot: Snapshot; entryId: string }) {
  const e = snapshot.entries.find((x) => x.entry_id === entryId);
  const currency = snapshot.labels.currency;
  const name = (id: string | null | undefined) => (id ? (findNode(snapshot, id)?.label ?? id) : "none on record");
  if (!e) {
    return (
      <div className="bg-paper px-3 py-2 font-mono text-xs shadow-sheet">
        {entryId} · <span className="font-sans text-ink3">not in this snapshot</span>
      </div>
    );
  }
  return (
    <div className="bg-paper text-xs shadow-sheet">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 border-b border-line bg-paper2 px-3 py-1.5">
        <span className="font-mono font-semibold">{e.entry_id}</span>
        <span className="font-mono">{e.date}</span>
        {e.source && <span>{e.source}</span>}
        {e.invoice_no && <span className="font-mono">invoice {e.invoice_no}</span>}
        <span className="flex-1" />
        <span className="font-mono font-semibold">{money(e.amount, currency, true)}</span>
      </div>
      {e.memo && (
        <div className="border-b border-line px-3 py-1.5 text-sm">
          <span className="text-ink3">Memo · </span>“{e.memo}”
          <span className="ml-1 text-xs text-ink3">(what the preparer typed; context, not evidence)</span>
        </div>
      )}
      <div className="flex flex-wrap gap-x-4 border-b border-line px-3 py-1.5 text-ink2">
        <span>preparer {name(e.preparer_id)}</span>
        <span>approver {name(e.approver_id)}</span>
        {e.subject_id && <span>subject {findNode(snapshot, e.subject_id)?.label ?? e.subject_id}</span>}
      </div>
      {e.lines && e.lines.length > 0 && (
        <table className="w-full border-collapse font-mono">
          <tbody>
            {e.lines.map((line) => (
              <tr key={line.line_id} className="border-b border-line last:border-0">
                <td className="px-3 py-1 text-ink3">{line.line_id}</td>
                <td className="px-3 py-1">{line.account}</td>
                <td className="px-3 py-1 text-right">{line.debit != null ? money(line.debit, currency, true) : ""}</td>
                <td className="px-3 py-1 text-right">{line.credit != null ? money(line.credit, currency, true) : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

interface LoadedFile {
  viewUrl: string;
  kind: "csv" | "html" | "pdf" | "image" | "text" | "error";
  text?: string;
  url?: string;
}

/** A CSV as a table, with the referenced row and cell marked and scrolled into view. */
function CsvTable({ text, reference }: { text: string; reference: Ref | null }) {
  const rows = parseCsv(text);
  const hit = locateCsv(rows, reference);
  const marked = useRef<HTMLTableRowElement>(null);
  useEffect(() => {
    marked.current?.scrollIntoView({ block: "center" });
  }, [text, hit.row]);

  return (
    <div className="flex w-full flex-col gap-2">
      {hit.keyMismatch && (
        <div className="rounded border border-red bg-surface px-3 py-2 text-sm font-semibold text-red">
          Row {reference?.row} does not start with “{reference?.row_key}”: the file and the reference disagree.
        </div>
      )}
      {hit.row == null && (
        <div className="rounded border border-dashed border-line2 bg-surface px-3 py-2 text-sm">
          {reference?.note
            ? `Searched this file: ${reference.note}.`
            : "The referenced row could not be found in this file."}
        </div>
      )}
      <table className="w-full border-collapse bg-paper font-mono text-xs shadow-sheet">
        <tbody>
          {rows.map((cells, r) => {
            const isHeader = r === hit.header;
            const isHit = r === hit.row;
            return (
              <tr
                key={r}
                ref={isHit ? marked : undefined}
                className={`border-b border-line ${isHeader ? "bg-paper2 font-semibold" : ""} ${
                  r < hit.header ? "text-ink3" : ""
                } ${isHit ? "bg-mark outline-2 -outline-offset-2 outline-ink" : ""}`}
              >
                <td className="w-10 px-2 py-1.5 text-right text-ink3">
                  {r > hit.header ? r - hit.header : ""}
                </td>
                {cells.map((cell, c) => (
                  <td
                    key={c}
                    className={`px-2 py-1.5 ${isHit && c === hit.column ? "font-semibold underline decoration-2" : ""}`}
                  >
                    {cell}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/**
 * Marks the cited text in the page (the contract's passage rule: whitespace-insensitive, across
 * tags, trailing `…` dropped). Scripts, frames, forms, links and meta refreshes are dropped and a
 * CSP allows no network fetch; the frame cannot run scripts anyway.
 */
function markHtml(html: string, quote: string | null | undefined): { html: string; found: boolean } {
  const parsed = new DOMParser().parseFromString(html, "text/html");
  // The page comes from the company's files: it must not run, load anything from the network
  // (tracking pixels, local-network probes), refresh itself away or submit a form.
  parsed
    .querySelectorAll("script, iframe, frame, object, embed, applet, form, base, link, meta[http-equiv]")
    .forEach((node) => node.remove());
  parsed.querySelectorAll("*").forEach((el) => {
    for (const attr of [...el.attributes]) if (/^on/i.test(attr.name)) el.removeAttribute(attr.name);
  });
  const csp = parsed.createElement("meta");
  csp.setAttribute("http-equiv", "Content-Security-Policy");
  csp.setAttribute("content", "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:");
  parsed.head.prepend(csp);
  const nodes: Text[] = [];
  const walker = parsed.createTreeWalker(parsed.body, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) =>
      n.parentElement?.closest("style, script, noscript, template") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
  });
  for (let node = walker.nextNode(); node; node = walker.nextNode()) nodes.push(node as Text);
  const spans = locatePassage(
    nodes.map((n) => n.nodeValue ?? ""),
    quote,
  );
  // Wrap from the last span backwards, so earlier offsets stay valid.
  for (const [i, [n, start, end]] of [...(spans ?? []).entries()].reverse()) {
    const range = parsed.createRange();
    range.setStart(nodes[n], start);
    range.setEnd(nodes[n], end);
    const mark = parsed.createElement("mark");
    if (i === 0) mark.id = "cited";
    mark.setAttribute("style", "background:#ffe9a3;outline:2px solid #15181c;padding:0 2px");
    range.surroundContents(mark);
  }
  return { html: `<!doctype html>${parsed.documentElement.outerHTML}`, found: !!spans };
}

/** An HTML document in a frame that cannot run scripts, with the cited text marked. */
function HtmlPage({ title, html, quote }: { title: string; html: string; quote: string | null | undefined }) {
  // Computed once per file and quote, so a poll does not reload the frame and lose the scroll.
  const marked = useMemo(() => markHtml(html, quote), [html, quote]);
  return (
    <div className="flex h-full w-full flex-col gap-2">
      {quote && !marked.found && (
        <div className="rounded border border-dashed border-line2 bg-surface px-3 py-2 text-sm">
          The cited text “{quote}” was not found word for word in this file.
        </div>
      )}
      <iframe
        title={title}
        sandbox="allow-same-origin"
        srcDoc={marked.html}
        onLoad={(e) => e.currentTarget.contentDocument?.getElementById("cited")?.scrollIntoView({ block: "center" })}
        className="min-h-0 w-full flex-1 border border-line2 bg-white"
      />
    </div>
  );
}
