import { useSyncExternalStore } from "react";
import type { CaseSeverity, DocumentRecord, Ref } from "@/domain/contract";
import { type SendNote, stateStyle } from "@/domain/view";

const noSubscribe = () => () => {};

/**
 * The page's query string (`?api=…`, `?golden`, …), so links between /board and /guide keep the
 * backend they were opened with. Empty during server rendering.
 */
export function useLocationSearch(): string {
  return useSyncExternalStore(noSubscribe, () => window.location.search, () => "");
}

/** `?case=` and `?view=` belong to one board; the backend parameters travel. */
export function backendSearch(search: string): string {
  const params = new URLSearchParams(search);
  for (const key of ["case", "view", "reason"]) params.delete(key);
  const out = params.toString();
  return out ? `?${out}` : "";
}

export function StateChip({ state, large }: { state: string; large?: boolean }) {
  const s = stateStyle(state);
  return (
    <span
      data-noir={`state-${state}`}
      className={`inline-flex items-center whitespace-nowrap rounded-sm font-semibold ${
        large ? "gap-1.5 px-2.5 py-0.5 text-sm" : "gap-1 px-2 py-px text-xs"
      }`}
      style={{
        background: s.bg,
        color: s.fg,
        border: `1px ${s.borderStyle} ${s.border}`,
        textDecoration: s.strike ? "line-through" : "none",
      }}
    >
      <span className={large ? "text-2xs" : "text-2xs"}>{s.glyph}</span>
      {s.label}
    </span>
  );
}

const BAND: Record<string, { label: string; style: React.CSSProperties }> = {
  low: { label: "low", style: { color: "var(--ink2)", borderColor: "var(--line2)" } },
  medium: { label: "medium", style: { color: "var(--amber)", borderColor: "var(--amber)" } },
  high: { label: "high", style: { color: "var(--orange)", borderColor: "var(--orange)" } },
  very_high: { label: "very high", style: { color: "var(--on-red)", background: "var(--red)", borderColor: "var(--red)" } },
};

/** The case's seriousness band (task 25), on this company's own scale. `basis` explains it on hover. */
export function BandChip({ band, basis }: { band: string; basis?: string }) {
  const b = BAND[band] ?? { label: band.replaceAll("_", " "), style: { borderColor: "var(--line2)" } };
  return (
    <span
      title={basis}
      className="inline-flex items-center rounded-sm border px-1.5 py-px text-2xs font-semibold whitespace-nowrap uppercase"
      style={b.style}
    >
      {b.label} seriousness
    </span>
  );
}

/** Band and the backend's one sentence; the basis opens on demand. */
export function SeverityLine({ severity: s }: { severity: CaseSeverity }) {
  return (
    <div className="flex flex-col gap-0.5 text-sm">
      <span className="flex flex-wrap items-center gap-2">
        <BandChip band={s.band} basis={s.band_basis} />
        <span className="text-pretty">{s.sentence}</span>
      </span>
      {s.band_basis && (
        <details className="text-xs text-ink3">
          <summary className="cursor-pointer">why this band</summary>
          <span className="text-pretty">{s.band_basis}</span>
        </details>
      )}
    </div>
  );
}

export function Caps({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return (
    <span className={`text-2xs uppercase tracking-caps text-ink3 ${className}`}>{children}</span>
  );
}

/** The small "?" that says an explanation is one click away. */
export function HintMark() {
  return (
    <span
      aria-hidden
      className="inline-flex size-4 flex-none items-center justify-center rounded-full border border-line2 text-2xs font-semibold text-ink3"
    >
      ?
    </span>
  );
}

/**
 * `sub` is information about the case and always shows. `hint` explains the
 * section itself: it is the same on every case, so it opens on demand.
 */
export function SectionTitle({ title, sub, hint }: { title: string; sub?: string; hint?: string }) {
  if (!hint) {
    return (
      <div>
        <div className="text-md font-semibold">{title}</div>
        {sub && <div className="text-sm text-ink3">{sub}</div>}
      </div>
    );
  }
  return (
    <details>
      <summary className="flex cursor-pointer list-none items-center gap-2 [&::-webkit-details-marker]:hidden">
        <span className="text-md font-semibold">{title}</span>
        <HintMark />
        <span className="sr-only">What this section shows</span>
      </summary>
      <p className="max-w-[640px] text-sm text-pretty text-ink3">{hint}</p>
    </details>
  );
}

export const smallButton =
  "rounded border border-line2 bg-surface px-2.5 py-1 text-sm text-ink";

/** What the document viewer is asked to show. */
export interface ViewerTarget {
  ref?: Ref | null;
  entryId?: string;
  documentId?: string;
  /** The exact document row the auditor clicked (an unavailable one has no id to look it up by). */
  document?: DocumentRecord;
  summary?: string;
  level?: number;
  source?: string;
}

const DOC_STATUS: Record<string, { mark: string; color: string; label: string }> = {
  served: { mark: "●", color: "var(--green)", label: "served" },
  partial: { mark: "◐", color: "var(--amber)", label: "partial" },
  unavailable: { mark: "✕", color: "var(--ink)", label: "unavailable" },
  poor_quality: { mark: "≈", color: "var(--amber)", label: "poor quality" },
};

export const docStatus = (status: string) =>
  DOC_STATUS[status] ?? { mark: "·", color: "var(--ink3)", label: status.replaceAll("_", " ") };

const sinceText = (iso: string | null) => {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
};

/**
 * Task 61: why a finding is not sent. "blocked" (an earlier send's outcome is unknown) is a red warning;
 * "stale" (authorised for an earlier text) is amber. `compact` shows the title only, for the case list.
 */
export function SendNoteBox({ note, compact }: { note: SendNote; compact?: boolean }) {
  const blocked = note.kind === "blocked";
  const since = sinceText(note.since);
  return (
    // A span, so it can sit inside a case-list row (a button).
    <span
      role="status"
      data-testid={`send-note-${note.kind}`}
      className={`flex flex-col gap-0.5 rounded border-[1.5px] text-pretty ${compact ? "px-2 py-1 text-xs" : "px-3 py-2 text-sm"}`}
      style={{
        borderColor: blocked ? "var(--red)" : "var(--amber-line)",
        background: blocked ? "var(--red-bg)" : "var(--amber-bg)",
        color: "var(--ink)",
      }}
    >
      <span className="font-semibold" style={{ color: blocked ? "var(--red)" : "var(--ink)" }}>
        {blocked ? "⚠ " : "◆ "}
        {note.title}
      </span>
      {!compact && (
        <span className="text-ink2">
          {note.reason.charAt(0).toUpperCase() + note.reason.slice(1)}
          {since ? ` · ${blocked ? "attempt" : "earlier authorisation"} at ${since}` : ""}
        </span>
      )}
      {compact && <span className="line-clamp-3 text-ink2" title={note.reason}>{note.reason}</span>}
    </span>
  );
}
