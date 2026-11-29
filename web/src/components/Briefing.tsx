"use client";

/**
 * Task 65: "Brief me" on the case panel. A drawer under the case header: the case file's own facts first
 * (deterministic, from the snapshot), then the labelled AI briefing whose every sentence cites a document of the
 * case (click a citation to open the document), then a question box. It reads only; deciding stays with the buttons
 * of the case.
 */
import { useState } from "react";
import type { Backend } from "@/data/backend";
import {
  citationParts,
  type BriefSentence,
  type Briefing as BriefingData,
  type CaseAnswer,
  type DeterministicBrief,
} from "@/domain/briefing";
import type { ViewerTarget } from "./ui";
import { PushToTalk } from "./PushToTalk";
import { ReadAloud } from "./ReadAloud";

interface Props {
  backend: Backend;
  hypothesisId: string;
  openSource: (target: ViewerTarget) => void;
}

const money = (n: number | null | undefined, currency: string) =>
  n == null ? "—" : `${n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${currency}`;

export function Sentence({
  sentence,
  caseIds,
  open,
}: {
  sentence: BriefSentence;
  caseIds: ReadonlySet<string>;
  open: (id: string) => void;
}) {
  return (
    <>
      {citationParts(sentence, caseIds).map((p, i) =>
        p.kind === "text" ? (
          <span key={i}>{p.text}</span>
        ) : p.known ? (
          <button
            key={i}
            type="button"
            onClick={() => open(p.id)}
            className="mx-0.5 rounded-sm bg-surface2 px-1 font-mono text-xs text-accent underline underline-offset-2"
            title="Open the cited document"
          >
            [{p.id}]
          </button>
        ) : (
          <span key={i} className="mx-0.5 font-mono text-xs text-ink3 line-through" title="not a document of this case">
            [{p.id}]
          </span>
        ),
      )}
    </>
  );
}

function Facts({ d, open }: { d: DeterministicBrief; open: (id: string) => void }) {
  const period = d.scale.period.filter(Boolean).join(" – ");
  return (
    <div className="flex flex-col gap-3 text-sm text-ink2">
      <p className="text-base text-ink">
        <strong className="font-semibold">{d.name ?? "No one yet"}</strong>
        {d.role ? `, ${d.role}` : ""} · <span className="font-mono text-xs">{d.person_id}</span> ·{" "}
        <span className="font-semibold">{d.status.replace(/_/g, " ")}</span>
      </p>
      <p>{d.alleged}</p>
      <p>
        <span className="font-mono text-ink">{money(d.scale.amount, d.scale.currency)}</span>
        {d.scale.entries != null ? ` · ${d.scale.entries} entries` : ""}
        {period ? ` · ${period}` : ""}
        {d.scale.band ? ` · band ${d.scale.band}` : ""}
        {d.scale.sentence ? <span className="block text-xs text-ink3">{d.scale.sentence}</span> : null}
      </p>
      <ul className="flex flex-col gap-1.5" aria-label="The three elements">
        {d.elements.map((e) => (
          <li key={e.element}>
            <span className={`font-semibold ${e.found ? "text-ink" : "text-ink3"}`}>
              {e.found ? "●" : "○"} {e.label}
            </span>
            {e.found ? (
              <>
                {": "}
                {e.quote ? <q className="italic">{e.quote}</q> : null}{" "}
                {e.document_id ? (
                  <button
                    type="button"
                    onClick={() => open(e.document_id!)}
                    className="font-mono text-xs text-accent underline underline-offset-2"
                  >
                    [{e.document_id}]
                  </button>
                ) : null}
                {e.more ? <span className="text-xs text-ink3"> (+{e.more} more)</span> : null}
              </>
            ) : (
              <span className="text-ink3">: not found in the documents</span>
            )}
          </li>
        ))}
      </ul>
      {d.not_to_blame.length > 0 && (
        <div>
          <div className="text-xs font-semibold text-ink3 uppercase">Not to blame</div>
          {d.not_to_blame.map((n, i) => (
            <p key={i}>{n.text}</p>
          ))}
        </div>
      )}
      {(d.open_checks.length > 0 || d.missing.length > 0) && (
        <div>
          <div className="text-xs font-semibold text-ink3 uppercase">Open checks and what is missing</div>
          <ul className="list-disc pl-5">
            {[...d.open_checks, ...d.missing].map((c, i) => (
              <li key={i}>{c}</li>
            ))}
          </ul>
        </div>
      )}
      {d.review_notes.length > 0 && (
        <div>
          <div className="text-xs font-semibold text-ink3 uppercase">Review notes (tick each before approving)</div>
          <ul className="list-disc pl-5">
            {d.review_notes.map((c, i) => (
              <li key={i}>{c}</li>
            ))}
          </ul>
        </div>
      )}
      <p className="rounded-sm border border-line2 bg-bg px-3 py-2 text-ink">
        <span className="font-semibold">You are asked to: </span>
        {d.asked}
      </p>
    </div>
  );
}

function Part({
  title,
  items,
  caseIds,
  open,
}: {
  title: string;
  items: BriefSentence[];
  caseIds: ReadonlySet<string>;
  open: (id: string) => void;
}) {
  if (!items.length) return null;
  return (
    <div>
      <div className="text-xs font-semibold text-ink3 uppercase">{title}</div>
      <p className="text-sm text-ink2">
        {items.map((s, i) => (
          <span key={i}>
            <Sentence sentence={s} caseIds={caseIds} open={open} />{" "}
          </span>
        ))}
      </p>
    </div>
  );
}

export function Briefing({ backend, hypothesisId, openSource }: Props) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<BriefingData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [question, setQuestion] = useState("");
  const [answers, setAnswers] = useState<CaseAnswer[]>([]);
  const [asking, setAsking] = useState(false);

  if (!backend.briefing) return null;
  const openDoc = (id: string) => openSource({ documentId: id });

  const load = async () => {
    setOpen(true);
    if (data?.hypothesis_id === hypothesisId) return;
    setLoading(true);
    setError(null);
    setAnswers([]);
    try {
      setData(await backend.briefing!(hypothesisId));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  const ask = async () => {
    if (!question.trim() || !backend.askCase) return;
    setAsking(true);
    setError(null);
    try {
      const a = await backend.askCase(hypothesisId, question.trim(), data?.person_id);
      setAnswers((all) => [a, ...all]);
      setQuestion("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setAsking(false);
    }
  };

  const current = data?.hypothesis_id === hypothesisId ? data : null;
  const caseIds = new Set((current?.deterministic.documents ?? []).map((d) => d.document_id));

  return (
    <div className="max-w-[780px]">
      {!open ? (
        <button
          type="button"
          onClick={load}
          className="rounded border border-line2 bg-surface px-3 py-1 text-sm font-semibold text-ink hover:bg-surface2"
        >
          Brief me
        </button>
      ) : (
        <section aria-label="Briefing" className="flex flex-col gap-4 rounded border border-line2 bg-surface px-4 py-3">
          <div className="flex items-center justify-between">
            <h3 className="text-md font-semibold">Briefing</h3>
            {current && <ReadAloud backend={backend} hypothesisId={hypothesisId} person={current.person_id} />}
            <button type="button" onClick={() => setOpen(false)} className="text-sm text-ink2 underline">
              Close
            </button>
          </div>
          {loading && <p className="text-sm text-ink3">Preparing the briefing…</p>}
          {error && <p className="text-sm text-red">{error}</p>}
          {current && (
            <>
              <Facts d={current.deterministic} open={openDoc} />
              <div className="flex flex-col gap-3 border-t border-line pt-3">
                <p className="text-xs font-semibold tracking-wide text-amber uppercase" data-testid="ai-label">
                  {current.ai_label}
                </p>
                {current.ai ? (
                  <>
                    <Part title="Explained" items={current.ai.explanation} caseIds={caseIds} open={openDoc} />
                    <Part title="Three things to check before approving" items={current.ai.checks} caseIds={caseIds} open={openDoc} />
                    <Part
                      title="The strongest innocent explanation"
                      items={current.ai.innocent_explanation}
                      caseIds={caseIds}
                      open={openDoc}
                    />
                    <Part title="What the documents say against it" items={current.ai.against_innocent} caseIds={caseIds} open={openDoc} />
                    {current.ai.dropped.length > 0 && (
                      <p className="text-xs text-ink3">
                        {current.ai.dropped.length} AI sentence(s) left out: they cited no document of this case or
                        named something the documents do not.
                      </p>
                    )}
                  </>
                ) : (
                  <p className="text-sm text-ink3">No AI briefing: {current.ai_unavailable ?? "unavailable"}. The facts above stand alone.</p>
                )}
                <p className="text-xs text-ink3">{current.never_sent}</p>
              </div>
              {backend.askCase && (
                <div className="flex flex-col gap-2 border-t border-line pt-3">
                  <label className="text-xs font-semibold text-ink3 uppercase" htmlFor={`ask-${hypothesisId}`}>
                    Ask about this case
                  </label>
                  <div className="flex gap-2">
                    <input
                      id={`ask-${hypothesisId}`}
                      value={question}
                      maxLength={500}
                      onChange={(e) => setQuestion(e.target.value)}
                      onKeyDown={(e) => e.key === "Enter" && ask()}
                      placeholder="e.g. Who changed the bank account, and when?"
                      className="min-w-0 flex-1 rounded border border-line2 bg-bg px-2 py-1 text-sm"
                    />
                    <button
                      type="button"
                      onClick={ask}
                      disabled={asking || !question.trim()}
                      className="rounded border border-line2 px-3 py-1 text-sm font-semibold disabled:opacity-50"
                    >
                      {asking ? "Asking…" : "Ask"}
                    </button>
                    <PushToTalk backend={backend} hypothesisId={hypothesisId} person={data?.person_id} onAnswer={(a) => setAnswers((all) => [a, ...all])} />
                  </div>
                  {answers.map((a, i) => (
                    <div key={i} className="text-sm text-ink2">
                      <p className="font-semibold text-ink">{a.question}</p>
                      {a.decision_refused ? (
                        <>
                          <p className="italic">{a.note}</p>
                          <Part title="For" items={a.for ?? []} caseIds={caseIds} open={openDoc} />
                          <Part title="Against or open" items={a.against ?? []} caseIds={caseIds} open={openDoc} />
                        </>
                      ) : a.answer.length ? (
                        <Part title={a.ai_label} items={a.answer} caseIds={caseIds} open={openDoc} />
                      ) : (
                        <p className="text-ink3">No answer: {a.ai_unavailable ?? "the documents give none"}.</p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </section>
      )}
    </div>
  );
}
