import { useSyncExternalStore } from "react";
import type { DocumentRecord, Ref } from "@/domain/contract";
import { stateStyle } from "@/domain/view";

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
