"use client";

import { useEffect, useState } from "react";
import { ApiError, type Backend, type LookupResult, type SchemeBrief } from "@/data/backend";
import { humanize } from "@/domain/view";
import { Caps } from "./ui";

// Task 29 research routes. Background for the auditor only: neither changes a case.

const external = { target: "_blank", rel: "noopener noreferrer" } as const;
const isWeb = (url: string) => /^https?:\/\//i.test(url);

/** "Scheme brief & sources": shown only when the backend has a brief for this scheme (404 hides it). */
export function SchemeBriefDrawer({ backend, scheme }: { backend: Backend; scheme: string }) {
  const [briefs, setBriefs] = useState<Record<string, SchemeBrief | null>>({});
  const [openId, setOpenId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    backend.schemeBrief(scheme).then(
      (b) => alive && setBriefs((all) => ({ ...all, [scheme]: b })),
      (e: unknown) => alive && setError(e instanceof Error ? e.message : String(e)),
    );
    return () => {
      alive = false;
    };
  }, [backend, scheme]);

  const openRelated = async (id: string) => {
    setOpenId(id);
    if (id in briefs) return;
    try {
      const b = await backend.schemeBrief(id);
      setBriefs((all) => ({ ...all, [id]: b }));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const main = briefs[scheme];
  if (!main) return null;
  const shown = openId ? briefs[openId] : null;

  return (
    <details className="group max-w-[780px]">
      <summary className="cursor-pointer text-sm text-ink2 underline underline-offset-2">Scheme brief & sources</summary>
      <div className="mt-2 flex flex-col gap-3 rounded border border-line2 bg-surface px-4 py-3">
        <Brief brief={main} onRelated={openRelated} />
        {openId && shown && (
          <div className="border-t border-line pt-3">
            <Brief brief={shown} onRelated={openRelated} />
          </div>
        )}
        {openId && shown === null && <span className="text-sm text-ink3">No brief for that one.</span>}
        {error && <span className="text-sm text-red">{error}</span>}
      </div>
    </details>
  );
}

function Brief({ brief: b, onRelated }: { brief: SchemeBrief; onRelated: (id: string) => void }) {
  return (
    <div className="flex flex-col gap-2 text-sm">
      <div>
        <div className="text-base font-semibold">{b.title}</div>
        <p className="text-pretty text-ink2">{b.description}</p>
      </div>
      {b.ledger_signals.length > 0 && (
        <div>
          <Caps>Signals in a ledger</Caps>
          <ul className="list-disc pl-5">
            {b.ledger_signals.map((s, i) => (
              <li key={i}>
                {s.text}
                {!s.sourced && <span className="ml-1 text-xs text-ink3">(inferred)</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {b.documents.length > 0 && (
        <div>
          <Caps>Documents that settle it</Caps>
          <div>{b.documents.map(humanize).join(", ")}</div>
        </div>
      )}
      {b.innocent_lookalikes.length > 0 && (
        <div>
          <Caps>Innocent look-alikes</Caps>
          <ul className="list-disc pl-5">
            {b.innocent_lookalikes.map((s, i) => (
              <li key={i}>{s}</li>
            ))}
          </ul>
        </div>
      )}
      {b.sources.length > 0 && (
        <div>
          <Caps>Sources</Caps>
          <ul className="flex flex-col gap-0.5">
            {b.sources.filter((s) => isWeb(s.url)).map((s) => (
              <li key={s.url}>
                <a href={s.url} {...external} className="underline underline-offset-2">
                  {s.title}
                </a>
              </li>
            ))}
          </ul>
        </div>
      )}
      {b.practice && <div className="text-ink2">On the practice data: {b.practice}</div>}
      {b.related.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <Caps>Related</Caps>
          {b.related.map((r) => (
            <button key={r.cluster_id} type="button" onClick={() => onRelated(r.cluster_id)} className="underline underline-offset-2">
              {r.title}
            </button>
          ))}
        </div>
      )}
      <p className="text-xs text-ink3">{b.basis ?? "Background from web research. It never changes the case."}</p>
    </div>
  );
}

type Outcome =
  | { kind: "passed"; result: LookupResult }
  | { kind: "blocked"; message: string; rule: string | null }
  | { kind: "note"; message: string };

/** "What else could this be?": a generic description, checked by the server's firewall, then searched. */
export function LookupBox({ backend }: { backend: Backend }) {
  // Never prefilled from the case: the auditor writes the pattern without names, numbers or places.
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [retryAt, setRetryAt] = useState(0);

  async function lookup() {
    setBusy(true);
    try {
      setOutcome({ kind: "passed", result: await backend.researchLookup(text) });
    } catch (e) {
      if (e instanceof ApiError && e.code === "unsafe_query") {
        setOutcome({ kind: "blocked", message: e.message, rule: typeof e.details?.rule === "string" ? e.details.rule : null });
      } else {
        if (e instanceof ApiError && e.status === 429) setRetryAt(Date.now() + 10_000);
        // Task 40: a server without a research key says so plainly, not with its configuration detail.
        const unavailable = e instanceof ApiError && (e.code === "research_unavailable" || e.status === 503);
        setOutcome({
          kind: "note",
          message: unavailable
            ? "Research is not configured on this server. Nothing was searched; the case is unchanged."
            : e instanceof Error
              ? e.message
              : String(e),
        });
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="flex flex-col gap-2">
      <div>
        <div className="text-md font-semibold">What else could this be?</div>
        <div className="text-sm text-ink3">A public web search. It changes no case and no one&apos;s status.</div>
      </div>
      <form
        className="flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (text.trim() && !busy && Date.now() >= retryAt) void lookup();
        }}
      >
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          maxLength={300}
          aria-label="Describe the pattern"
          placeholder="Describe the pattern without names, numbers or places, e.g. payments to a vendor with no registered address approved by the person who prepared them"
          className="min-w-0 flex-1 rounded border border-line2 bg-surface px-2.5 py-1.5 text-sm"
        />
        <button
          type="submit"
          disabled={!text.trim() || busy}
          className="flex-none rounded-md border border-line2 bg-surface px-3 py-1.5 text-sm font-semibold"
        >
          {busy ? "Looking…" : "Look up"}
        </button>
      </form>
      {outcome?.kind === "blocked" && (
        <div className="flex flex-col gap-0.5 rounded border-[1.5px] border-red px-3 py-2 text-sm">
          <span className="self-start rounded-sm bg-red px-1.5 text-xs font-semibold text-on-red">blocked</span>
          <span className="text-red">{outcome.message}</span>
          {outcome.rule && <span className="text-xs text-ink3">rule: {humanize(outcome.rule)} · rephrase and try again</span>}
        </div>
      )}
      {outcome?.kind === "note" && <div className="rounded border border-line2 px-3 py-2 text-sm text-ink2">{outcome.message}</div>}
      {outcome?.kind === "passed" && (
        <div className="flex flex-col gap-1.5 rounded border border-line2 px-3 py-2 text-sm">
          <span className="flex items-center gap-2">
            <span className="rounded-sm bg-green px-1.5 text-xs font-semibold text-surface">passed</span>
            {outcome.result.cached && <span className="text-xs text-ink3">from the cache, no new search</span>}
          </span>
          {outcome.result.summary && <p className="text-pretty">{outcome.result.summary}</p>}
          <ul className="flex flex-col gap-1">
            {outcome.result.results.filter((r) => isWeb(r.url)).map((r) => (
              <li key={r.url}>
                <a href={r.url} {...external} className="font-semibold underline underline-offset-2">
                  {r.title}
                </a>
                <div className="text-xs text-pretty text-ink2">{r.snippet}</div>
              </li>
            ))}
          </ul>
          <p className="text-xs text-ink3">{outcome.result.notice}</p>
        </div>
      )}
    </section>
  );
}
