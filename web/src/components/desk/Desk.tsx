"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { backendKey, type Backend } from "@/data/backend";
import type { Finding, Snapshot } from "@/domain/contract";
import {
  boardCandidates,
  clockText,
  CLOSED_TEXT,
  closedTray,
  deferFile,
  deskStack,
  exhibits,
  INSPECT_MS,
  LAMP_LABEL,
  LAMPS,
  lightLamp,
  lockState,
  parseShift,
  partnerLine,
  progressOf,
  pulledSlips,
  queuedSlips,
  recordClosed,
  requisitionViews,
  tierWords,
  shiftReport,
  startFile,
  toggleNote,
  tryStamp,
  type DeskFile,
  type Exhibit,
  type LampKey,
  type Requisition,
  type Shift,
} from "@/domain/desk";
import { countdown, loopSign, nextBatch, type OperatorStatus } from "@/domain/operator";
import { findNode, money, sendNote } from "@/domain/view";
import { Briefing } from "../Briefing";
import { DocViewer } from "../DocViewer";
import type { ViewerTarget } from "../ui";
import { knockSound, playBlob, stampSound, unlockAudio } from "./sound";
import { RequisitionSlip } from "./Requisition";
import { StampDialog } from "./StampDialog";
import { useDeskData } from "./useDeskData";
import "./desk.css";

type Tab = LampKey;
const SHIFT_KEY = "auditclue.desk.shift";
const SOUND_KEY = "auditclue.desk.sound";
const STAMP_MS = 1500;

const storage = {
  get(key: string): string | null {
    try {
      return window.sessionStorage.getItem(key);
    } catch {
      return null;
    }
  },
  set(key: string, value: string) {
    try {
      window.sessionStorage.setItem(key, value);
    } catch {
      // storage unavailable: progress lasts until reload
    }
  },
};

export function DeskPage() {
  const params = useSearchParams();
  const key = backendKey(params.toString());
  return <Desk key={key} backendSearch={key} />;
}

function useNow(ms = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(t);
  }, [ms]);
  return now;
}

function Desk({ backendSearch }: { backendSearch: string }) {
  const { backend, data, operator, error, reload } = useDeskData(backendSearch);
  if (!backend || !data) {
    return (
      <div className="desk-root desk-loading">
        {error ? (
          <>
            <p>Could not load the investigation</p>
            <p className="font-mono text-sm">{error}</p>
            <Link href="/">Back to the start screen</Link>
          </>
        ) : (
          <p>Lights on. Pulling the files…</p>
        )}
      </div>
    );
  }
  const units = operator?.units?.local ?? data.snapshot.budget.spent;
  return (
    <DeskTable
      backend={backend}
      snapshot={data.snapshot}
      units={units}
      operator={operator}
      cap={operator?.units?.cap ?? data.snapshot.budget.cap}
      error={error}
      reload={reload}
      backendSearch={backendSearch}
    />
  );
}

interface TableProps {
  backend: Backend;
  snapshot: Snapshot;
  operator: OperatorStatus | null;
  units: number;
  cap: number;
  error: string | null;
  reload: () => Promise<void>;
  backendSearch: string;
}

function DeskTable({ backend, snapshot, operator, units, cap, error, reload, backendSearch }: TableProps) {
  const now = useNow();
  const [shift, setShiftState] = useState<Shift>(() => parseShift(storage.get(SHIFT_KEY), Date.now(), units));
  const setShift = useCallback((next: (s: Shift) => Shift) => {
    setShiftState((s) => {
      const n = next(s);
      if (n !== s) storage.set(SHIFT_KEY, JSON.stringify(n));
      return n;
    });
  }, []);
  const [sound, setSound] = useState(() => storage.get(SOUND_KEY) === "on");
  const stack = useMemo(() => deskStack(snapshot, shift.deferred), [snapshot, shift.deferred]);
  const tray = useMemo(() => closedTray(snapshot), [snapshot]);
  const [currentId, setCurrentId] = useState<string | null>(null);
  const [stamped, setStamped] = useState<DeskFile | null>(null);
  const current = stamped ?? stack.find((x) => x.finding.finding_id === currentId) ?? stack[0] ?? null;
  const [tab, setTab] = useState<Tab | null>(null);
  const [viewer, setViewer] = useState<{ lamp: LampKey | null; target: ViewerTarget } | null>(null);
  const [slip, setSlip] = useState<{ text: string; n: number } | null>(null);
  const [stamping, setStamping] = useState(false);
  const [rundown, setRundown] = useState(false);
  const [requisition, setRequisition] = useState(false);
  const [rules, setRules] = useState(false);
  const [report, setReport] = useState(false);
  const [pulse, setPulse] = useState<string[]>([]);
  const autoReported = useRef(false);

  const f = current?.finding ?? null;
  const fileId = f?.finding_id ?? null;
  const fileText = f ? (f.fingerprint ?? "-") : null;
  const person = f ? findNode(snapshot, f.person_id) : undefined;
  const exs = useMemo(
    () => (current ? exhibits(current.hypothesis, f?.accusation.name ?? null, backend.kind === "mock") : []),
    [current, f, backend.kind],
  );
  const progress = f ? progressOf(shift, f) : null;
  const notes = f?.review_notes ?? [];
  const lock = progress ? lockState(progress, notes, exs) : null;

  // A file on the desk starts its clock once.
  useEffect(() => {
    if (!fileId || !fileText || stamped) return;
    const file = { finding_id: fileId, fingerprint: fileText === "-" ? undefined : fileText };
    const t = window.setTimeout(() => setShift((s) => startFile(s, file, Date.now())), 0);
    return () => window.clearTimeout(t);
  }, [fileId, fileText, stamped, setShift]);

  // A stamp the server confirmed: the snapshot carries the authorisation.
  useEffect(() => {
    const done = tray.filter(
      (c) =>
        c.finding.authorization &&
        progressOf(shift, c.finding).startedAt != null &&
        !shift.closed.some((x) => x.findingId === c.finding.finding_id),
    );
    if (!done.length) return;
    const t = window.setTimeout(
      () => setShift((s) => done.reduce((acc, c) => recordClosed(acc, c.finding, Date.now()), s)),
      0,
    );
    return () => window.clearTimeout(t);
  }, [tray, shift, setShift]);

  // New files slide in (and knock, or the partner's voice says it, when sound is on).
  const known = useRef<Set<string> | null>(null);
  useEffect(() => {
    const ids = stack.map((x) => x.finding.finding_id);
    if (known.current === null) {
      known.current = new Set(ids);
      return;
    }
    const fresh = ids.filter((id) => !known.current!.has(id));
    ids.forEach((id) => known.current!.add(id));
    if (!fresh.length) return;
    setPulse(fresh);
    const t = window.setTimeout(() => setPulse([]), 1200);
    if (sound) {
      const alert = (snapshot.alerts ?? []).find((a) => a.who === "human" && a.case?.finding_id && fresh.includes(a.case.finding_id));
      if (alert && backend.alertAudio) {
        backend.alertAudio(alert.alert_id).then(playBlob, () => knockSound());
      } else knockSound();
    }
    return () => window.clearTimeout(t);
  }, [stack, sound, snapshot.alerts, backend]);

  // A sheet open long enough lights its lamp (the viewer scrolls the cited place into view as it opens).
  const lampOpen: LampKey | null = viewer ? viewer.lamp : tab === "blame" || tab === "words" ? tab : null;
  useEffect(() => {
    // Keyed by the finding and its text, not the object: a poll that brings the same text keeps the timer.
    if (!fileId || !fileText || !lampOpen || stamped) return;
    const file = { finding_id: fileId, fingerprint: fileText === "-" ? undefined : fileText };
    const t = window.setTimeout(() => setShift((s) => lightLamp(s, file, lampOpen, INSPECT_MS)), INSPECT_MS);
    return () => window.clearTimeout(t);
  }, [fileId, fileText, lampOpen, stamped, setShift]);

  // An exception slip is read in a few seconds, then it goes (it is counted in the shift report).
  useEffect(() => {
    if (!slip) return;
    const t = window.setTimeout(() => setSlip(null), 4500);
    return () => window.clearTimeout(t);
  }, [slip]);

  // The stack ran out after at least one stamp: the shift report comes up by itself, once.
  useEffect(() => {
    if (!stack.length && !stamped && shift.closed.length && !autoReported.current) {
      autoReported.current = true;
      setReport(true);
    }
  }, [stack.length, stamped, shift.closed.length]);

  const openExhibit = useCallback(
    (ex: Exhibit) => {
      setTab(ex.key);
      if (ex.evidence) {
        setViewer({
          lamp: ex.key,
          target: { ref: ex.evidence.ref, summary: ex.evidence.summary, level: ex.evidence.level, source: ex.evidence.source },
        });
      }
    },
    [],
  );

  const pick = (id: string) => {
    setCurrentId(id);
    setTab(null);
    setViewer(null);
    setSlip(null);
    setRundown(false);
    setRequisition(false);
  };

  const accuse = () => {
    if (!f || !lock || stamped) return;
    const r = tryStamp(shift, lock);
    if (r.slip) {
      setShift(() => r.shift);
      setSlip({ text: r.slip, n: r.shift.slips });
      return;
    }
    setStamping(true);
  };

  const notYet = () => {
    if (!f || stamped) return;
    setShift((s) => deferFile(s, f.finding_id));
    const next = stack.find((x) => x.finding.finding_id !== f.finding_id);
    pick(next?.finding.finding_id ?? f.finding_id);
  };

  const run = async (action: () => Promise<unknown>) => {
    try {
      await action();
    } finally {
      await reload();
    }
  };

  const onAuthorised = () => {
    if (!current) return;
    setStamping(false);
    setSlip(null);
    setStamped(current);
    if (sound) stampSound();
    window.setTimeout(() => {
      setStamped(null);
      setCurrentId(null);
      setTab(null);
      setViewer(null);
      setSlip(null);
    }, STAMP_MS);
  };

  // Keyboard: 1/2/3 exhibits, B blame, W words, R rundown, A accuse, N not yet, ? rules.
  const keys = useRef<(e: KeyboardEvent) => void>(() => {});
  const onKey = (e: KeyboardEvent) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const el = e.target as HTMLElement | null;
    if (el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable)) return;
    if (stamping || report) return;
    const k = e.key.toLowerCase();
    if (k === "escape") {
      setRules(false);
      setRundown(false);
      return;
    }
    if (viewer && k !== "escape") {
      // keys still work over an open document: they close it first
      if (["1", "2", "3", "b", "w", "a", "n", "r"].includes(k)) setViewer(null);
    }
    if (k === "1" || k === "2" || k === "3") {
      const ex = exs[Number(k) - 1];
      if (ex) openExhibit(ex);
    } else if (k === "b") setTab("blame");
    else if (k === "w") setTab("words");
    else if (k === "r") setRundown((v) => !v);
    else if (k === "q" && backend.operatorRequest && !backend.readOnly) setRequisition((v) => !v);
    else if (k === "a") accuse();
    else if (k === "n") notYet();
    else if (k === "?") setRules((v) => !v);
    else return;
    e.preventDefault();
  };
  useEffect(() => {
    keys.current = onKey;
  });
  useEffect(() => {
    const on = (e: KeyboardEvent) => keys.current(e);
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, []);

  const next = countdown(new Date(now));
  const deadline = next[next.length - 1];
  const candidates = boardCandidates(snapshot);
  const boardHref = (h?: string) => {
    const q = new URLSearchParams(backendSearch);
    if (h) q.set("case", h);
    const s = q.toString();
    return `/board${s ? `?${s}` : ""}`;
  };
  const rep = shiftReport(shift, units);
  const lit = progress ? LAMPS.filter((l) => progress.lamps[l]).length : 0;

  return (
    <div className="desk-root">
      {/* THE SHIFT */}
      <header className="desk-shift">
        <span className="desk-shift-title">NIGHT SHIFT · {snapshot.dataset.toUpperCase()}</span>
        <span className="desk-chip" title={next.map((p) => `${p.label} ${p.at}`).join(" · ")}>
          {deadline ? `${deadline.label} ${deadline.at} · ${clockText(deadline.minutes * 60 - new Date(now).getSeconds())}` : "accusations frozen"}
        </span>
        <span className="desk-chip">FILES ON THE DESK {stack.length}</span>
        <span className="desk-chip">CLOSED {tray.length}</span>
        <span className="desk-chip" title="Units your partner has spent of the cap">
          UNITS SPENT {units} / {cap}
        </span>
        <span className="flex-1" />
        <button
          type="button"
          className="desk-btn-quiet"
          aria-pressed={sound}
          onClick={() => {
            const on = !sound;
            if (on) unlockAudio();
            setSound(on);
            storage.set(SOUND_KEY, on ? "on" : "off");
          }}
        >
          {sound ? "Sound on" : "Sound off"}
        </button>
        <button type="button" className="desk-btn-quiet" onClick={() => setReport(true)}>
          Shift report
        </button>
        <Link href={boardHref(f?.hypothesis_id)} className="desk-btn-quiet">
          Board
        </Link>
      </header>
      <div className="desk-partner" title="The operating agent's latest note: speech, never an approval">
        <span className="desk-label">your partner</span> {partnerLine(snapshot)}
      </div>
      {loopSign(operator) && (
        <div className="desk-error-strip" data-testid="desk-loop-sign" role="status">
          {loopSign(operator)} · see the board
        </div>
      )}
      {error && <div className="desk-error-strip">Showing the last snapshot that loaded. Reload failed: {error}</div>}

      <div className="desk-body">
        {/* THE STACK */}
        <aside className="desk-stack" aria-label="Files on the desk">
          <div className="desk-label">The stack</div>
          {stack.length === 0 && !stamped && (
            <p className="desk-empty">Quiet night. Your partner is still out pulling files.</p>
          )}
          {stack.map((x, i) => {
            const id = x.finding.finding_id;
            const on = current?.finding.finding_id === id;
            const p = progressOf(shift, x.finding);
            const n = LAMPS.filter((l) => p.lamps[l]).length;
            return (
              <button
                key={id}
                type="button"
                data-testid={`folder-${id}`}
                onClick={() => pick(id)}
                className={`desk-folder ${on ? "is-on" : ""} ${pulse.includes(id) ? "is-new" : ""}`}
                style={{ ["--tilt" as string]: `${((i * 37) % 5) - 2}deg` }}
              >
                <span className="desk-folder-tab">{id}</span>
                <span className="desk-folder-name">{x.finding.accusation.name}</span>
                <span className="desk-folder-meta">
                  {money(x.amount, snapshot.labels.currency)} · {n}/5 lamps{x.approved ? " · approved" : ""}
                </span>
              </button>
            );
          })}
          {candidates > 0 && (
            <Link href={boardHref()} className="desk-board-note">
              {candidates} candidate{candidates === 1 ? "" : "s"} need a promotion decision: they open on the board, not on the desk.
            </Link>
          )}
        </aside>

        {/* THE FILE */}
        <main className="desk-table" aria-label="The file">
          {!current ? (
            <div className="desk-empty-table">
              <p>Quiet night. Your partner is still out pulling files.</p>
              {shift.closed.length > 0 && (
                <button type="button" className="desk-btn-quiet" onClick={() => setReport(true)}>
                  Shift report
                </button>
              )}
            </div>
          ) : (
            <>
              <section className="desk-card" aria-label="Case card">
                <div className="desk-card-top">
                  <div>
                    <div className="desk-card-name">{f!.accusation.name}</div>
                    <div className="desk-card-role">
                      {person?.title ?? "role not on record"} · <span className="font-mono">{f!.accusation.employee_id}</span> ·{" "}
                      <span className="font-mono">{f!.finding_id}</span>
                    </div>
                  </div>
                  <div className="flex flex-none gap-2">
                    {backend.operatorRequest && !backend.readOnly && (
                      <button type="button" className="desk-btn-quiet" onClick={() => setRequisition((v) => !v)}>
                        Requisition (Q)
                      </button>
                    )}
                    <button type="button" className="desk-btn-quiet" onClick={() => setRundown((v) => !v)}>
                      Rundown (R)
                    </button>
                  </div>
                </div>
                {sendNote(f!) && (
                  <div className="desk-card-stale" role="status">
                    {sendNote(f!)!.title}
                  </div>
                )}
                {f!.severity?.sentence && <div className="desk-card-scale">{f!.severity.sentence}</div>}
                <div className="desk-card-alleged">{f!.accusation.reasoning.split("\n")[0]}</div>
              </section>

              <nav className="desk-tabs" aria-label="Exhibits">
                {exs.map((ex, i) => (
                  <TabButton
                    key={ex.key}
                    label={ex.label}
                    hint={String(i + 1)}
                    active={tab === ex.key}
                    lit={!!progress?.lamps[ex.key]}
                    missing={!ex.evidence}
                    onClick={() => openExhibit(ex)}
                  />
                ))}
                <TabButton label="Not to blame" hint="B" active={tab === "blame"} lit={!!progress?.lamps.blame} onClick={() => setTab("blame")} />
                <TabButton label="Exact words" hint="W" active={tab === "words"} lit={!!progress?.lamps.words} onClick={() => setTab("words")} />
              </nav>

              <div className="desk-sheet-area">
                {tab === null && progress && (
                  <div className="desk-checklist" aria-label="Inspection card">
                    <div className="desk-paper-head">Inspection card · {f!.finding_id}</div>
                    {LAMPS.map((l, i) => (
                      <button
                        key={l}
                        type="button"
                        className={`desk-check ${progress.lamps[l] ? "is-lit" : ""}`}
                        onClick={() => (i < 3 ? openExhibit(exs[i]) : setTab(l))}
                      >
                        <i />
                        <span>{LAMP_LABEL[l]}</span>
                        <kbd>{["1", "2", "3", "B", "W"][i]}</kbd>
                        <span className="desk-check-state">{progress.lamps[l] ? "inspected" : exs[i] && !exs[i].evidence ? "no document" : "not read"}</span>
                      </button>
                    ))}
                    {notes.length > 0 && (
                      <div className="desk-check-notes">
                        {notes.length} review note{notes.length === 1 ? "" : "s"} to tick under the exact words.
                      </div>
                    )}
                    <p className="desk-muted">
                      A lamp records that its sheet was open for at least {INSPECT_MS / 1000} seconds. It does not prove the sheet
                      was read: that is on you.
                    </p>
                  </div>
                )}
                {tab && tab !== "blame" && tab !== "words" && (
                  <ExhibitSheet
                    ex={exs.find((e) => e.key === tab)!}
                    onPull={() => openExhibit(exs.find((e) => e.key === tab)!)}
                  />
                )}
                {tab === "blame" && (
                  <BlameSheet snapshot={snapshot} finding={f!} current={current} onOpen={(t) => setViewer({ lamp: null, target: t })} />
                )}
                {tab === "words" && (
                  <WordsSheet
                    finding={f!}
                    notes={notes}
                    ticked={progress?.ticked ?? []}
                    onTick={(n) => setShift((s) => toggleNote(s, f!, n))}
                  />
                )}
                {requisition && (
                  <RequisitionSlip
                    key={current.finding.finding_id}
                    snapshot={snapshot}
                    backend={backend}
                    file={current}
                    unitsLeft={operator?.units?.left ?? (cap != null ? cap - units : null)}
                    onSent={(req: Requisition) => {
                      setShift((s) => ({ ...s, requisitions: [...(s.requisitions ?? []), req] }));
                      setRequisition(false);
                    }}
                    onException={(text) => {
                      setShift((s) => ({ ...s, slips: s.slips + 1 }));
                      setSlip({ text: `Exception ${String(shift.slips + 1).padStart(2, "0")}: ${text}`, n: shift.slips + 1 });
                    }}
                    onClose={() => setRequisition(false)}
                  />
                )}
                {stamped && (
                  <div className="desk-authorised" aria-live="polite">
                    <span>AUTHORISED</span>
                  </div>
                )}
                {slip && (
                  <div key={slip.n} role="status" className="desk-slip" onAnimationEnd={undefined}>
                    <span className="desk-slip-head">REVIEW EXCEPTION</span>
                    <span>{slip.text}</span>
                    <button type="button" className="desk-slip-x" onClick={() => setSlip(null)} aria-label="Dismiss the exception">
                      ×
                    </button>
                  </div>
                )}
              </div>

              {/* THE STAMPS */}
              <footer className="desk-stamps">
                <div className="desk-lamps" aria-label={`${lit} of 5 lamps lit`}>
                  {LAMPS.map((l) => (
                    <span key={l} className={`desk-lamp ${progress?.lamps[l] ? "is-lit" : ""}`} title={LAMP_LABEL[l]}>
                      <i />
                      {l === "blame" ? "BLAME" : l === "words" ? "WORDS" : l.toUpperCase().replace("EX", "EX-")}
                    </span>
                  ))}
                  {notes.length > 0 && (
                    <span className={`desk-lamp ${lock?.unticked.length ? "" : "is-lit"}`} title="Review notes ticked">
                      <i />
                      NOTES {notes.length - (lock?.unticked.length ?? 0)}/{notes.length}
                    </span>
                  )}
                </div>
                <span className="flex-1" />
                <Link href={boardHref(f!.hypothesis_id)} className="desk-hold" title="Reject, withdraw and promotion decisions stay on the board">
                  Hold for the board
                  <span>reject · withdraw · promote</span>
                </Link>
                <button
                  type="button"
                  className="desk-stamp-grey"
                  title="Back to the bottom of the stack; nothing changes on the server"
                  onClick={notYet} disabled={!!stamped || backend.readOnly}>
                  NOT YET <kbd>N</kbd>
                </button>
                <button
                  type="button"
                  data-testid="stamp-accuse"
                  className={`desk-stamp-red ${lock?.locked ? "is-locked" : ""}`}
                  aria-disabled={lock?.locked}
                  onClick={accuse}
                  disabled={!!stamped || backend.readOnly}
                  title={lock?.locked ? "Locked: read all five sheets and tick every review note" : "Approve, code, authorise"}
                >
                  ACCUSE <kbd>A</kbd>
                  {lock?.locked && <span className="desk-stamp-lock">locked · {lit}/5</span>}
                </button>
              </footer>
            </>
          )}
        </main>

        {/* House rules and the closed tray */}
        <aside className="desk-side">
          <section
            className={`desk-rules ${rules ? "is-on" : ""}`}
            aria-label="House rules"
            title="These are the review rules of the board, kept as the rules of the desk."
          >
            <div className="desk-label">House rules (?)</div>
            <ol>
              <li>No stamp without all three: contradiction, gain, knowledge.</li>
              <li>Read who is not to blame.</li>
              <li>Your phone decides: no code, no accusation.</li>
            </ol>
          </section>
          <PartnerTray snapshot={snapshot} operator={operator} requisitions={shift.requisitions ?? []} />
          <section className="desk-tray" aria-label="Closed tray">
            <div className="desk-label">Closed tray</div>
            {tray.length === 0 && <p className="desk-empty">Nothing stamped yet tonight.</p>}
            {tray.map((c) => (
              <div key={c.finding.finding_id} className={`desk-closed is-${c.state}`} data-testid={`closed-${c.finding.finding_id}`}>
                <span className="font-mono text-sm">{c.finding.finding_id}</span>
                <span className="font-semibold">{c.finding.accusation.name}</span>
                <span className="text-sm">{CLOSED_TEXT[c.state]}</span>
                {c.note && <span className="text-sm">{c.note.reason}</span>}
              </div>
            ))}
          </section>
          <div className="desk-keys">1 2 3 exhibits · B blame · W words · R rundown · Q requisition · A accuse · N not yet · ? rules</div>
        </aside>

        {rundown && f && (
          <aside className="desk-rundown" aria-label="Rundown">
            <div className="desk-rundown-head">
              <span className="desk-label">Rundown</span>
              <button type="button" className="desk-btn-quiet" onClick={() => setRundown(false)}>
                Close
              </button>
            </div>
            <AutoBriefing backend={backend} hypothesisId={f.hypothesis_id} openSource={(t) => setViewer({ lamp: null, target: t })} />
          </aside>
        )}

        {viewer && <DocViewer snapshot={snapshot} backend={backend} target={viewer.target} onClose={() => setViewer(null)} />}
        {viewer?.lamp && progress && (
          <div className={`desk-viewer-lamp ${progress.lamps[viewer.lamp] ? "is-lit" : ""}`} aria-live="polite">
            <i />
            {LAMP_LABEL[viewer.lamp]} · {progress.lamps[viewer.lamp] ? "inspected" : "inspecting…"} · Esc to put it down
          </div>
        )}
      </div>

      {stamping && f && current && (
        <StampDialog
          snapshot={snapshot}
          backend={backend}
          finding={f}
          approved={current.approved}
          notes={notes}
          run={run}
          onClose={() => setStamping(false)}
          onAuthorised={onAuthorised}
          onTextChanged={() => setTab(null)}
        />
      )}
      {report && <ShiftReportCard report={rep} dataset={snapshot.dataset} profile={snapshot.profile} onClose={() => setReport(false)} />}
    </div>
  );
}

function TabButton(props: { label: string; hint: string; active: boolean; lit: boolean; missing?: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={props.onClick}
      aria-pressed={props.active}
      className={`desk-tab ${props.active ? "is-on" : ""} ${props.lit ? "is-lit" : ""} ${props.missing ? "is-missing" : ""}`}
    >
      <i className="desk-tab-lamp" aria-label={props.lit ? "inspected" : "not inspected"} />
      <span>{props.label}</span>
      <kbd>{props.hint}</kbd>
    </button>
  );
}

function ExhibitSheet({ ex, onPull }: { ex: Exhibit; onPull: () => void }) {
  if (!ex.evidence) {
    return (
      <div className="desk-paper">
        <div className="desk-paper-head">{ex.label}</div>
        <p>This file has no document for this element. It cannot be stamped on the desk; hold it for the board.</p>
      </div>
    );
  }
  return (
    <div className="desk-paper">
      <div className="desk-paper-head">
        {ex.label}
        <span className="font-mono text-sm">{ex.documentId ?? ex.evidence.ref?.file ?? ""}</span>
      </div>
      <p>{ex.evidence.summary}</p>
      {ex.quote && (
        <div className="desk-quote">
          <span className="desk-label">Cited place</span>
          <span className="font-mono">{ex.quote}</span>
        </div>
      )}
      <div className="flex items-center gap-3">
        <button type="button" className="desk-btn-quiet" onClick={onPull}>
          Pull the document
        </button>
        {ex.more > 0 && <span className="desk-muted">{ex.more} more item{ex.more === 1 ? "" : "s"} of this element on the board</span>}
      </div>
    </div>
  );
}

function BlameSheet({
  snapshot,
  finding,
  current,
  onOpen,
}: {
  snapshot: Snapshot;
  finding: Finding;
  current: DeskFile;
  onOpen: (t: ViewerTarget) => void;
}) {
  const rows = finding.not_to_blame ?? [];
  const others = (current.hypothesis?.persons ?? []).filter(
    (p) => p.not_responsible_reason && !rows.some((r) => r.person_ids.includes(p.person_id)),
  );
  return (
    <div className="desk-paper">
      <div className="desk-paper-head">Who is not to blame</div>
      {rows.length === 0 && others.length === 0 && <p>The accusation clears no one by name.</p>}
      {rows.map((r, i) => (
        <div key={i} className="desk-blame">
          <p>{r.text}</p>
          <div className="flex flex-wrap gap-2">
            {r.refs.map((ref, j) => (
              <button key={j} type="button" className="desk-docref" onClick={() => onOpen({ ref })}>
                {ref.document_id ?? ref.file ?? "source"}
              </button>
            ))}
          </div>
        </div>
      ))}
      {others.map((p) => (
        <div key={p.person_id} className="desk-blame">
          <p>
            <b>{findNode(snapshot, p.person_id)?.label ?? p.person_id}</b>: {p.not_responsible_reason}
          </p>
        </div>
      ))}
    </div>
  );
}

function WordsSheet({
  finding,
  notes,
  ticked,
  onTick,
}: {
  finding: Finding;
  notes: string[];
  ticked: string[];
  onTick: (note: string) => void;
}) {
  return (
    <div className="desk-paper">
      <div className="desk-paper-head">The exact words that will be sent</div>
      <p className="whitespace-pre-wrap">{finding.accusation.reasoning}</p>
      <dl className="desk-dl">
        <dt>Name</dt>
        <dd>{finding.accusation.name}</dd>
        <dt>Employee</dt>
        <dd className="font-mono">{finding.accusation.employee_id}</dd>
        <dt>Entries</dt>
        <dd className="font-mono">{finding.accusation.transaction_ids.join(", ")}</dd>
        <dt>Documents</dt>
        <dd className="font-mono">{finding.accusation.document_ids.join(", ") || "none"}</dd>
      </dl>
      {notes.length > 0 && (
        <div className="desk-notes">
          <div className="desk-label">Review notes: tick each one</div>
          {notes.map((n) => (
            <label key={n} className="flex items-start gap-2">
              <input type="checkbox" checked={ticked.includes(n)} onChange={() => onTick(n)} className="mt-1 size-4" />
              <span>{n}</span>
            </label>
          ))}
        </div>
      )}
    </div>
  );
}

/** The board's "Brief me", opened at once. */
function AutoBriefing(props: { backend: Backend; hypothesisId: string; openSource: (t: ViewerTarget) => void }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const button = [...(box.current?.querySelectorAll("button") ?? [])].find((b) => b.textContent?.trim() === "Brief me");
    button?.click();
  }, [props.hypothesisId]);
  return (
    <div ref={box} className="desk-rundown-body">
      <Briefing key={props.hypothesisId} {...props} />
    </div>
  );
}

function ShiftReportCard({
  report,
  dataset,
  profile,
  onClose,
}: {
  report: ReturnType<typeof shiftReport>;
  dataset: string;
  profile: string;
  onClose: () => void;
}) {
  useEffect(() => {
    const on = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [onClose]);
  const tiles: [string, string][] = [
    ["Files closed", String(report.closed)],
    ["Average review time", report.secondsPerFile == null ? "—" : clockText(report.secondsPerFile)],
    ["Sheets inspected", String(report.inspected)],
    ["Review exceptions", String(report.slips)],
    ["Units your partner spent", String(report.units)],
    ["Units per closed file", report.unitsPerClosed == null ? "—" : String(report.unitsPerClosed)],
    ["Requisition slips (1 unit each)", String(report.requisitions)],
  ];
  return (
    <div role="dialog" aria-modal="true" aria-label="Shift report" className="desk-scrim" onClick={onClose}>
      <div className="desk-report" onClick={(e) => e.stopPropagation()} data-testid="shift-report">
        <div className="desk-report-head">
          <span>SHIFT REPORT</span>
          <span className="desk-report-sub">
            {dataset} · this shift
          </span>
        </div>
        <div className="desk-report-grid">
          {tiles.map(([label, value]) => (
            <div key={label} className="desk-report-tile">
              <span className="desk-report-value">{value}</span>
              <span className="desk-report-label">{label}</span>
            </div>
          ))}
        </div>
        <div className="desk-report-wrongful">
          <span className="desk-report-label">Wrongful stamps</span>
          <span>{report.wrongful}</span>
        </div>
        <p className="desk-muted">
          Each closed file was approved on its exact text, confirmed with a one-time code
          {profile === "final" ? "" : " (offline in practice: not a second factor)"} and authorised on the server. Nothing was
          sent from the desk; your partner sends it.
        </p>
        <button type="button" className="desk-btn-quiet" onClick={onClose}>
          Back to the desk
        </button>
      </div>
    </div>
  );
}

/** The partner's tray: what the loop will buy next (each one unit, each with its reason) and what it pulled. */
function PartnerTray({
  snapshot,
  operator,
  requisitions,
}: {
  snapshot: Snapshot;
  operator: OperatorStatus | null;
  requisitions: Requisition[];
}) {
  const queued = queuedSlips(nextBatch(snapshot, operator), 4);
  const pulled = pulledSlips(snapshot, 3);
  // GET /operator lists the inbox lines the loop has not acknowledged yet (absent: no status known).
  const inbox = (operator as (OperatorStatus & { inbox?: { pending?: { id: string }[] } }) | null)?.inbox;
  const mine = requisitionViews(snapshot, requisitions, inbox?.pending ? inbox.pending.map((p) => p.id) : null);
  const mineIds = new Set(mine.filter((m) => m.state === "pulled").map((m) => m.req.entryId));
  return (
    <section className="desk-ptray" aria-label="Your partner's tray" data-testid="partner-tray">
      <div className="desk-label">Your partner&apos;s tray</div>
      {mine.map((m) => (
        <div key={m.req.inboxId} className={`desk-pslip is-mine is-${m.state}`} data-testid={`req-${m.req.inboxId}`}>
          <span className="desk-pslip-stamp">
            {m.state === "pulled" ? "PULLED · YOUR SLIP" : m.state === "acknowledged" ? "TAKEN · BUYING" : "REQUESTED BY YOU"}
          </span>
          <div className="desk-pslip-top">
            <span className="font-mono">{m.req.entryId}</span>
            <span className="desk-pslip-unit">1 unit</span>
          </div>
          <div className="desk-pslip-why">{m.req.reason}</div>
          {m.state === "pulled" && (
            <div className="desk-pslip-back">
              {m.returned.length ? m.returned.map((r) => `${r.label} (${r.status.replaceAll("_", " ")})`).join(" · ") : "nothing came back"}
            </div>
          )}
        </div>
      ))}
      {queued.length === 0 && mine.length === 0 && <p className="desk-empty">Nothing queued. Your partner buys nothing without a reason.</p>}
      {queued.map((q) => (
        <div key={`q-${q.entryId}`} className="desk-pslip">
          <div className="desk-pslip-top">
            <span className="font-mono">{q.entryId}</span>
            <span className="desk-pslip-unit">1 unit</span>
          </div>
          <div className="desk-pslip-tier">{tierWords(q.tier)}</div>
          <div className="desk-pslip-why">{q.why}</div>
        </div>
      ))}
      {pulled.filter((p) => !(p.entryIds.length === 1 && mineIds.has(p.entryIds[0]))).map((p) => (
        <div key={p.requestId} className="desk-pslip is-pulled">
          <span className="desk-pslip-stamp">PULLED</span>
          <div className="desk-pslip-top">
            <span className="font-mono">{p.entryIds.join(", ")}</span>
            <span className="desk-pslip-unit">
              {p.units} unit{p.units === 1 ? "" : "s"}
            </span>
          </div>
          <div className="desk-pslip-why">{p.reason}</div>
          <div className="desk-pslip-back">
            {p.returned.length ? p.returned.map((r) => `${r.label} (${r.status.replaceAll("_", " ")})`).join(" · ") : "nothing came back"}
          </div>
        </div>
      ))}
    </section>
  );
}
