/** Task 64: the live operator status (`GET /operator`), read with the token the start screen stored. */
import type { Backend } from "./backend";
import { readToken } from "./backend";
import type { Snapshot } from "@/domain/contract";
import type { OperatorStatus } from "@/domain/operator";

/** The live status, a mock one for the mock backend, or null (a read-only snapshot, an older backend). */
export async function fetchOperator(backend: Pick<Backend, "kind" | "address">, snapshot: Snapshot): Promise<OperatorStatus | null> {
  if (backend.kind === "mock") return mockOperatorStatus(snapshot, new Date());
  if (backend.kind !== "live") return null;
  const token = readToken(backend.address);
  try {
    const response = await fetch(`${backend.address}/operator`, {
      headers: token ? { authorization: `Bearer ${token}` } : {},
      cache: "no-store",
    });
    return response.ok ? ((await response.json()) as OperatorStatus) : null;
  } catch {
    return null;
  }
}

/** A status that fills every panel, for the mock board and the tests. */
export function mockOperatorStatus(snapshot: Snapshot, now: Date): OperatorStatus {
  const tick = new Date(now.getTime() - 4000).toISOString();
  const item = (a: NonNullable<Snapshot["alerts"]>[number]) => ({
    person: a.case?.person ?? "",
    person_id: a.case?.person_id ?? "",
    hypothesis_id: a.case?.hypothesis_id,
    amount: a.case?.amount,
    entries: a.case?.entries,
    scale: a.case?.scale,
    finding_id: a.case?.finding_id,
  });
  const alerts = snapshot.alerts ?? [];
  const keyOf = (m: string) =>
    m.includes("unknown outcome") ? "unknown_send" : m.includes("ready") ? "ready" : m.includes("candidate") ? "candidate" : "paused";
  return {
    dataset: snapshot.dataset,
    at: now.toISOString(),
    loop: { alive: true, phase: "reading batch 7", since: tick, last_tick: tick, tick_age_seconds: 4, step: 7, batch: 10,
            last_batch_timing: { request: 6.1, read: 31.4, crosschecks: 18.2, cases: 9.7, export: 12.0 } },
    units: { local: 62, cap: 120, left: 58, per_tier: { T1: 12, T2: 28, T3: 14, T5: 5, T_COVER: 3 },
             server: { transaction_units: 62, local_at_that_time: 62, at: tick, matches: true }, to_find: snapshot.budget.floor ?? null },
    buying: { on: true, stop_reason: "", paused: { "T2:duplicate_payment": "paused: T2:duplicate_payment after 5 dry units" } },
    review: {
      to_review: alerts.filter((a) => keyOf(a.message) === "ready").map(item),
      approved_not_authorised: [],
      authorised_waiting: [],
      stale: [],
      send_blocked: alerts.filter((a) => keyOf(a.message) === "unknown_send").map(item),
      sent: [{ person: "Casey M. Mockwood", person_id: "p-1", finding_id: "F-001" }],
    },
    cases: { counts: { ready: 3, strong_candidate: 1, held: 1, open: 40, cleared: 12 },
             strong: alerts.filter((a) => keyOf(a.message) === "candidate").map(item), accomplices: [],
             held: [{ person: "Jordan P. Mockley", person_id: "p-2", hypothesis_id: "H-033" }] },
    reader: { read: 180, pending: 6, unreadable: [{ filename: "scan-0412.jpg", reason: "no reading after 3 batches" }], llm_calls: 44, llm_failures: 2 },
    efficiency: {
      tiers: {
        T1: { units: 12, productive: 7, dry: 5, pending: 0, ready: 2, strong: 0, cleared: 6, contradictions: 5 },
        T2: { units: 28, productive: 11, dry: 16, pending: 1, ready: 1, strong: 1, cleared: 3, contradictions: 9 },
        T3: { units: 14, productive: 9, dry: 5, pending: 0, ready: 2, strong: 0, cleared: 0, contradictions: 3 },
        T5: { units: 5, productive: 1, dry: 4, pending: 0, ready: 0, strong: 0, cleared: 1, contradictions: 0 },
        T_COVER: { units: 3, productive: 0, dry: 3, pending: 0, ready: 0, strong: 0, cleared: 0, contradictions: 0 },
      },
      units: 62, ready: 5, units_per_ready: 12.4, batches: 7, seconds_per_batch: 74.3, last_batch_seconds: 77.4,
    },
    notes: (snapshot.notes ?? []).map((n) => ({ id: n.note_id, at: n.at, by: n.by, text: n.text })),
    plan: snapshot.plan ?? [],
    actions: [
      { at: "2026-11-29T10:40:30Z", kind: "send", text: "sending Lee R. Mockford (p-99230)" },
      { at: "2026-11-29T10:30:10Z", kind: "request", tier: "T3", text: "bought GJ-2025-0018207: a lease would settle who signed for Northgate" },
      { at: "2026-11-29T10:29:00Z", kind: "inbox", text: "unpause: unpaused T1:fast_payment+duplicate_payment" },
    ],
    alerts: alerts.map((a) => ({ ...a, id: a.alert_id, key: `${keyOf(a.message)}:${a.alert_id}` })),
  };
}
