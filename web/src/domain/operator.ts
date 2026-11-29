/**
 * Task 64: the board while an AI agent operates the tool. Pure selectors over the snapshot and the live
 * `GET /operator` status (auditclue/status.py; API_CONTRACT.md "Additions 2026-11-29 (task 64)").
 * Nothing here approves or promotes: the humans do that in the case panel and the candidates list.
 */
import type { Alert, AlertCase, CaseSeverity, OperatorNote, PlanItem, Snapshot } from "./contract";

/** The day's fixed points (RUNBOOK.md "Seats and timeline"), local time. */
export const DAY_POINTS: { at: string; label: string }[] = [
  { at: "11:30", label: "Wave 1" },
  { at: "12:00", label: "stop buying" },
  { at: "12:45", label: "Wave 2" },
  { at: "13:45", label: "hard stop" },
  { at: "14:00", label: "close" },
];

export interface StatusItem {
  person: string;
  person_id: string;
  employee_no?: string | null;
  title?: string | null;
  hypothesis_id?: string | null;
  scheme?: string | null;
  amount?: number | null;
  entries?: number;
  scale?: string;
  finding_id?: string;
}

/** The subset of `GET /operator` the board reads (every key optional: an older backend may lack some). */
export interface OperatorStatus {
  dataset: string;
  at: string;
  loop: {
    alive: boolean;
    phase: string;
    since?: string | null;
    last_tick?: string | null;
    tick_age_seconds?: number | null;
    step?: number | null;
    batch?: number | null;
    last_batch_timing?: Record<string, number>;
  };
  units: {
    local: number;
    cap: number | null;
    left: number | null;
    per_tier: Record<string, number>;
    server?: { transaction_units: number; local_at_that_time: number; at: string; matches: boolean } | null;
    to_find?: number | null;
  };
  buying?: { on: boolean; stop_reason: string; paused: Record<string, string> };
  review?: Record<string, StatusItem[]>;
  cases?: { counts: Record<string, number>; strong: StatusItem[]; accomplices: StatusItem[]; held: StatusItem[] };
  reader?: { read: number; pending: number; unreadable: { filename: string; reason: string }[]; llm_calls: number; llm_failures: number };
  efficiency?: {
    tiers: Record<string, { units: number; productive: number; dry: number; pending: number; ready: number; strong: number; cleared: number; contradictions: number }>;
    units: number;
    ready: number;
    units_per_ready: number | null;
    batches: number;
    seconds_per_batch: number | null;
    last_batch_seconds: number | null;
  };
  notes?: { id: string; at: string; by: string; text: string }[];
  plan?: PlanItem[];
  actions?: { at: string; kind: string; tier?: string; text: string }[];
  alerts?: (Omit<Alert, "alert_id" | "raised_at"> & { id: string; key: string; raised_at: string; case?: AlertCase | null })[];
}

const LEVEL = { urgent: 0, action: 1, info: 2 } as const;

/** What an alert asks of the human, in two or three words, from its key. */
export function askOf(key: string): string {
  const kind = key.split(":")[0];
  return (
    {
      ready: "review",
      authorise: "authorise (SMS code)",
      stale: "approve again",
      candidate: "decide on promotion",
      unknown_send: "send outcome unknown",
      register_hold: "answer a register question",
      stopped: "budget decision",
      ingest_stop: "choose a setting",
      sent: "sent",
      withdrawn: "withdrawn",
    } as Record<string, string>
  )[kind] ?? kind.replace(/_/g, " ");
}

export interface NeedRow {
  id: string;
  level: Alert["level"];
  person: string;
  ask: string;
  message: string;
  scale: string;
  hypothesisId: string | null;
  amount: number;
  acked: boolean;
}

/** Normalised alerts: the live status when there is one, else the snapshot's mirror. */
export function openAlerts(snapshot: Snapshot, status: OperatorStatus | null): (Alert & { key: string })[] {
  if (status?.alerts) {
    return status.alerts.map((a) => ({ ...a, alert_id: a.id, key: a.key }));
  }
  return (snapshot.alerts ?? []).map((a) => ({ ...a, key: "" }));
}

/** (b) "Needs you now": every open alert for a human, urgent first, then by amount; info last. */
export function needsYou(snapshot: Snapshot, status: OperatorStatus | null): NeedRow[] {
  const byPerson = new Map(snapshot.findings.map((f) => [f.person_id, f.hypothesis_id]));
  // Task 75: the alert's text is frozen when it is raised; the snapshot's case has the current scale.
  const current = new Map<string, CaseSeverity>();
  for (const c of snapshot.candidates ?? []) if (c.severity?.sentence) current.set(c.hypothesis_id, c.severity);
  for (const f of snapshot.findings) if (f.severity?.sentence) current.set(f.hypothesis_id, f.severity);
  return openAlerts(snapshot, status)
    .filter((a) => a.who === "human")
    .map((a) => {
      const c = a.case ?? {};
      const hypothesisId = c.hypothesis_id ?? (c.person_id ? (byPerson.get(c.person_id) ?? null) : null);
      const now = hypothesisId ? current.get(hypothesisId) : undefined;
      return {
        id: a.alert_id,
        level: a.level,
        person: c.person ?? "the run",
        ask: a.key ? askOf(a.key) : a.message.split(":")[0].slice(0, 40),
        message: a.message,
        scale:
          now?.sentence ??
          c.scale ??
          (c.amount != null ? `${c.amount.toLocaleString("en")} over ${c.entries ?? "?"} entries` : ""),
        hypothesisId,
        amount: now?.documented_amount ?? c.amount ?? 0,
        acked: Boolean(a.acked_at),
      };
    })
    .sort((x, y) => LEVEL[x.level] - LEVEL[y.level] || y.amount - x.amount || x.id.localeCompare(y.id));
}

/**
 * Task 75: the MCP server echoes every tool call as a note, `agent <tool>: <summary>` (auditclue/mcp_server.py),
 * e.g. "agent tell_note: queued note (…) in …/inbox.jsonl; …". That is plumbing, not the agent speaking.
 */
export function isToolEcho(text: string): boolean {
  return /^agent [a-z][a-z0-9_]*: /.test(text);
}

/** A clock time in the viewer's local time zone (like the run bar's clock), "–" when unknown. */
export function hhmmss(iso: string | null | undefined): string {
  if (!iso) return "–";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "–" : d.toTimeString().slice(0, 8);
}

/** The operator strip: "Operated by agent · <phase> · batch N · units x of cap · last tick hh:mm:ss". */
export function operatorStrip(status: OperatorStatus | null): { text: string; stale: boolean; known: boolean } {
  if (!status) return { text: "Operated by agent · no live status (snapshot only)", stale: false, known: false };
  const l = status.loop;
  const stale = !l.alive;
  const parts = [
    "Operated by agent",
    stale ? (l.phase === "stopped" ? "loop stopped" : `LOOP NOT RESPONDING (${l.phase})`) : l.phase,
    l.step != null ? `batch ${l.step}` : null,
    `units ${status.units.local} of ${status.units.cap ?? "?"}`,
    `last tick ${hhmmss(l.last_tick)}`,
  ];
  return { text: parts.filter(Boolean).join(" · "), stale, known: true };
}

/**
 * Task 75: the desk's sign that the loop is not working for you: the board's strip text when the loop is
 * lost or stopped, or when it is alive but has stopped buying (with the reason's first clause). Else null.
 */
export function loopSign(status: OperatorStatus | null): string | null {
  if (!status) return null;
  const strip = operatorStrip(status);
  if (strip.stale) return strip.text;
  if (status.buying && !status.buying.on) {
    const why = status.buying.stop_reason.split(" - ")[0].trim();
    return `${strip.text} · not buying${why ? ` (${why})` : ""}`;
  }
  return null;
}

/** Minutes until each fixed point of the day still ahead of `now` (local time). */
export function countdown(now: Date, points = DAY_POINTS): { label: string; at: string; minutes: number }[] {
  return points
    .map((p) => {
      const [h, m] = p.at.split(":").map(Number);
      const t = new Date(now);
      t.setHours(h, m, 0, 0);
      return { ...p, minutes: Math.round((t.getTime() - now.getTime()) / 60000) };
    })
    .filter((p) => p.minutes >= 0);
}

/** "20 to find: N sent · N authorised waiting · N ready for you · N candidates for you · N held". */
export function toFind(snapshot: Snapshot, status: OperatorStatus | null) {
  const r = status?.review ?? {};
  const n = (k: string) => (r[k] ?? []).length;
  const sentFromSnapshot = snapshot.accusations.filter((a) => a.status === "sent").length;
  return {
    toFind: snapshot.budget.floor ?? status?.units.to_find ?? null,
    sent: status ? n("sent") : sentFromSnapshot,
    authorisedWaiting: n("authorised_waiting"),
    readyForYou: status ? n("to_review") + n("approved_not_authorised") + n("stale") : snapshot.findings.length - sentFromSnapshot,
    candidatesForYou: status
      ? [...(status.cases?.strong ?? []), ...(status.cases?.accomplices ?? [])].filter(
          (c) => !(c as { promoted?: boolean }).promoted,
        ).length
      : (snapshot.candidates ?? []).filter((c) => !c.promoted).length,
    held: status?.cases?.held.length ?? 0,
  };
}

export interface FeedLine {
  at: string;
  kind: "note" | "request" | "send" | "sent" | "withdrawal" | "stop" | "inbox" | "unpause" | string;
  text: string;
  tier?: string;
  speech: boolean;
}

/** (c) What the agent is doing: its notes (speech) and the loop's last actions, newest first. */
export function agentFeed(snapshot: Snapshot, status: OperatorStatus | null, limit = 20): FeedLine[] {
  const notes: OperatorNote[] = status?.notes
    ? status.notes.map((n) => ({ note_id: n.id, at: n.at, by: n.by === "operator" ? "operator" : "agent", text: n.text }))
    : (snapshot.notes ?? []);
  const lines: FeedLine[] = [
    ...notes.map((n) =>
      isToolEcho(n.text)
        ? { at: n.at, kind: "tool", text: n.text, speech: false }
        : { at: n.at, kind: "note", text: n.text, speech: true },
    ),
    ...(status?.actions ?? []).map((a) => ({ at: a.at, kind: a.kind, text: a.text, tier: a.tier, speech: false })),
  ];
  return lines.sort((a, b) => b.at.localeCompare(a.at)).slice(0, limit);
}

/** The next planned batch: live when there is a status, else the snapshot's copy. */
export function nextBatch(snapshot: Snapshot, status: OperatorStatus | null): PlanItem[] {
  return status?.plan ?? snapshot.plan ?? [];
}

/** (e) Units and outcome per tier, sorted by tier name, plus the totals a judge asks for. */
export function efficiencyRows(status: OperatorStatus | null) {
  const tiers = status?.efficiency?.tiers ?? {};
  return Object.entries(tiers)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    .map(([tier, t]) => ({ tier, ...t, share: t.units ? Math.round((100 * t.productive) / t.units) : 0 }));
}
