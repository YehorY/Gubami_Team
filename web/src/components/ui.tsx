import type { Ref } from "@/domain/contract";
import { stateStyle } from "@/domain/view";

export function StateChip({ state, large }: { state: string; large?: boolean }) {
  const s = stateStyle(state);
  return (
    <span
      className={`inline-flex items-center whitespace-nowrap rounded-[3px] font-semibold ${
        large ? "gap-1.5 px-2.5 py-[3px] text-[13px]" : "gap-[5px] px-2 py-px text-xs"
      }`}
      style={{
        background: s.bg,
        color: s.fg,
        border: `1px ${s.borderStyle} ${s.border}`,
        textDecoration: s.strike ? "line-through" : "none",
      }}
    >
      <span className={large ? "text-[10px]" : "text-[9px]"}>{s.glyph}</span>
      {s.label}
    </span>
  );
}

export function Caps({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return (
    <span className={`text-[11px] uppercase tracking-[.07em] text-ink3 ${className}`}>{children}</span>
  );
}

export function SectionTitle({ title, sub }: { title: string; sub?: string }) {
  return (
    <div>
      <div className="text-[15px] font-semibold">{title}</div>
      {sub && <div className="text-[12.5px] text-ink3">{sub}</div>}
    </div>
  );
}

export const smallButton =
  "rounded border border-line2 bg-surface px-2.5 py-1 text-[13px] text-ink";

/** What the document viewer is asked to show. */
export interface ViewerTarget {
  ref?: Ref | null;
  entryId?: string;
  documentId?: string;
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
