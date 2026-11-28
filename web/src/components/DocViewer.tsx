"use client";

import { useEffect, useState } from "react";
import type { Backend } from "@/data/backend";
import type { Snapshot } from "@/domain/contract";
import { formatRef, humanize, money } from "@/domain/view";
import { Caps, docStatus, smallButton, type ViewerTarget } from "./ui";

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
  const doc = snapshot.documents.find((d) =>
    ref?.document_id || target.documentId
      ? d.document_id === (ref?.document_id ?? target.documentId)
      : target.entryId
        ? d.entry_id === target.entryId
        : false,
  );
  const status = docStatus(doc?.status ?? "served");
  const unavailable = doc?.status === "unavailable";
  // A requested document, or (contract 0.3) a file from the company records by its path.
  const viewUrl = doc && !unavailable ? doc.view_url : ref?.view_url;
  const url = viewUrl ? backend.documentUrl(viewUrl) : null;
  // With an access token the file is fetched with the header and shown from memory.
  const [loaded, setLoaded] = useState<{ viewUrl: string; url: string } | null>(null);
  useEffect(() => {
    if (!viewUrl || !backend.loadDocument) return;
    let alive = true;
    let made: string | null = null;
    backend.loadDocument(viewUrl).then(
      (objectUrl) => {
        made = objectUrl;
        if (alive) setLoaded({ viewUrl, url: objectUrl });
        else URL.revokeObjectURL(objectUrl);
      },
      () => {},
    );
    return () => {
      alive = false;
      if (made) URL.revokeObjectURL(made);
    };
  }, [viewUrl, backend]);
  const src = backend.loadDocument ? (loaded && loaded.viewUrl === viewUrl ? loaded.url : null) : url;
  const id = doc?.document_id ?? ref?.document_id ?? ref?.file ?? target.entryId ?? "reference";
  const entries = ref?.type === "entries" ? (ref.entry_ids ?? []) : [];
  const currency = snapshot.labels.currency;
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
          <span className="flex-1" />
          <button type="button" className={smallButton} onClick={onClose}>
            Close
          </button>
        </div>
        <div className="grid min-h-0 flex-1 grid-cols-[1fr_360px]">
          <div className="flex items-start justify-center overflow-auto bg-bg p-6">
            {url && !src ? (
              <p className="self-center text-sm text-ink3">Loading the document…</p>
            ) : src ? (
              <iframe
                title={id}
                src={ref?.page != null ? `${src}#page=${ref.page}` : src}
                className="h-full w-full border border-line2 bg-white"
              />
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
              <div className="w-full bg-paper font-mono text-xs shadow-sheet">
                <div className="grid grid-cols-[1.5fr_1fr_1fr_1fr] border-b border-line bg-paper2 font-semibold">
                  {["entry_id", "date", "invoice_no", "amount"].map((h) => (
                    <span key={h} className="px-2 py-1.5">
                      {h}
                    </span>
                  ))}
                </div>
                {entries.map((entryId) => {
                  const e = snapshot.entries.find((x) => x.entry_id === entryId);
                  return (
                    <div key={entryId} className="grid grid-cols-[1.5fr_1fr_1fr_1fr] border-b border-line">
                      <span className="px-2 py-1.5">{entryId}</span>
                      <span className="px-2 py-1.5">{e?.date ?? "—"}</span>
                      <span className="px-2 py-1.5">{e?.invoice_no ?? "—"}</span>
                      <span className="px-2 py-1.5">{e ? money(e.amount, currency, true) : "—"}</span>
                    </div>
                  );
                })}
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
                  {backend.kind === "live"
                    ? "This source has no cached file to open. The highlight shows what the reference points to."
                    : "No backend is connected, so the cached file cannot be opened here. The highlight shows what the reference points to."}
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
