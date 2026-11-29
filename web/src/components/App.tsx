"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, backendFromLocation, backendKey, forgetToken, type Backend } from "@/data/backend";
import { defaultCase, orderCases } from "@/domain/cases";
import type { RunEvent, Snapshot } from "@/domain/contract";
import { buildSteps } from "@/domain/view";
import { AccuseDialog } from "./AccuseDialog";
import { DocViewer } from "./DocViewer";
import { CaseList } from "./CaseList";
import { Header, type View } from "./Header";
import { MainViews } from "./MainViews";
import { Panel, type PanelActions } from "./Panel";
import { RunFeed } from "./RunFeed";
import { OperatorBar } from "./Operator";
import { VoiceAnnouncer } from "./VoiceAnnouncer";
import { fetchOperator } from "@/data/operator";
import type { OperatorStatus } from "@/domain/operator";
import type { ViewerTarget } from "./ui";

const POLL_MS = 5000;

const urlParam = (key: string) =>
  typeof window === "undefined" ? null : new URLSearchParams(window.location.search).get(key);

/** The start screen, keeping the backend address so the auditor only re-enters the token. */
function startScreenUrl(backend: Backend): string {
  const params = new URLSearchParams();
  if (backend.kind === "live") params.set("api", backend.address);
  params.set("reason", "unauthorized");
  return `/?${params}`;
}

/**
 * The board for the backend the address names. The address is read from the router, not from
 * `window.location`: right after the start screen's `router.push` the window still shows the start
 * page's query, and the board would fall back to the build-time backend (task 35 B1). A new backend
 * address mounts a new board, so nothing from the old backend is shown under the new one.
 */
export function Board() {
  const params = useSearchParams();
  const key = backendKey(params.toString());
  return <App key={key} backendSearch={key} initialCase={params.get("case")} />;
}

export function App({ backendSearch, initialCase }: { backendSearch: string; initialCase: string | null }) {
  const [backend] = useState<Backend | null>(() =>
    typeof window === "undefined" ? null : backendFromLocation(backendSearch),
  );
  const [data, setData] = useState<{ snapshot: Snapshot; runlog: RunEvent[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The case on screen stays put while the run reorders the list; it lives in the URL (?case=, ?view=).
  const [selectedId, setSelectedId] = useState<string | null>(() => initialCase);
  const [stepIndex, setStepIndex] = useState<number | null>(null);
  const [source, setSource] = useState<ViewerTarget | null>(null);
  const [trayOpen, setTrayOpen] = useState(false);
  const [operator, setOperator] = useState<OperatorStatus | null>(null);
  const [view, setView] = useState<View>(() => {
    const v = urlParam("view");
    return v === "scatter" || v === "graph" ? v : "cases";
  });
  // One load at a time, in order: a slow poll never overwrites a newer answer.
  const queue = useRef<Promise<void>>(Promise.resolve());
  const stopped = useRef(false);

  const reload = useCallback(() => {
    const next = queue.current.then(async () => {
      if (!backend || stopped.current) return;
      try {
        const loaded = await backend.load();
        setData(loaded);
        setOperator(await fetchOperator(backend, loaded.snapshot)); // task 64: what the agent is doing
        setError(null);
        // Pin the first case that carries a finding (the strongest ready one), once.
        setSelectedId(
          (prev) =>
            prev ??
            defaultCase(loaded.snapshot, orderCases(loaded.snapshot, loaded.snapshot.hypotheses))?.hypothesis_id ??
            null,
        );
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) {
          // contract: on 401 go back to the start screen, and stop asking.
          stopped.current = true;
          // The stored token was refused: drop it, so it is neither offered again nor resent.
          if (backend.kind === "live") forgetToken(backend.address);
          window.location.assign(startScreenUrl(backend));
          return;
        }
        setError(e instanceof Error ? e.message : String(e));
      }
    });
    queue.current = next;
    return next;
  }, [backend]);

  useEffect(() => {
    if (!backend) return;
    let alive = true;
    let timer: number | null = null;
    // A live run replaces the snapshot after every step; the mock never changes on its own.
    const tick = () =>
      void reload().then(() => {
        if (alive && backend.kind !== "mock" && !stopped.current) timer = window.setTimeout(tick, POLL_MS);
      });
    tick();
    return () => {
      alive = false;
      if (timer) window.clearTimeout(timer);
    };
  }, [backend, reload]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (selectedId) params.set("case", selectedId);
    else params.delete("case");
    if (view !== "cases") params.set("view", view);
    else params.delete("view");
    const query = params.toString();
    window.history.replaceState(null, "", `${window.location.pathname}${query ? `?${query}` : ""}`);
  }, [selectedId, view]);

  const hypotheses = useMemo(
    () => (data ? orderCases(data.snapshot, data.snapshot.hypotheses ?? []) : []),
    [data],
  );
  const steps = useMemo(() => (data ? buildSteps(data.runlog, data.snapshot) : []), [data]);
  const closeSource = useCallback(() => setSource(null), []);
  const closeTray = useCallback(() => setTrayOpen(false), []);

  if (!backend || !data) {
    return (
      <div className="flex h-screen flex-col items-center justify-center gap-2 text-base text-ink2">
        {error ? (
          <>
            <p className="font-semibold text-red">Could not load the investigation</p>
            <p className="font-mono text-xs">{error}</p>
          <Link href="/" className="text-sm underline underline-offset-2">
              Back to the start screen
            </Link>
          </>
        ) : (
          <p>Loading investigation…</p>
        )}
      </div>
    );
  }

  const { snapshot, runlog } = data;
  const selected = hypotheses.find((h) => h.hypothesis_id === selectedId) ?? hypotheses[0];
  // Reload after a refusal too: a 409 often means the snapshot on screen is out of date.
  const run = async (action: () => Promise<unknown>) => {
    try {
      await action();
    } finally {
      await reload();
    }
  };
  const actions: PanelActions = {
    review: (id, decision, reason, fingerprint, notes) =>
      run(() => backend.review(id, decision, reason, fingerprint, notes)),
    run,
    openSource: setSource,
    select: (id) => {
      setSelectedId(id);
      setView("cases");
    },
  };
  const end = runlog.find((e) => e.type === "run_end");
  // The replay opens on the last step that concerns a hypothesis, not on a trailing manual request (task 40).
  const lastWithHypothesis = steps.findLastIndex((st) => st.hypothesisIds.some(Boolean));
  const lastWithHypothesisOrEnd = lastWithHypothesis >= 0 ? lastWithHypothesis : steps.length - 1;
  const live = backend.kind === "live" && !end;

  return (
    <div className="relative flex h-screen min-w-[1024px] flex-col overflow-hidden bg-bg text-ink">
      <Header
        snapshot={snapshot}
        backend={backend}
        view={view}
        onView={setView}
        onOpenTray={() => setTrayOpen(true)}
      />
      <OperatorBar
        snapshot={snapshot}
        status={operator}
        onSelect={(id) => {
          setSelectedId(id);
          setView("cases");
        }}
      />
      <VoiceAnnouncer backend={backend} snapshot={snapshot} status={operator} />
      {error && (
        <div className="flex-none bg-red px-6 py-1 text-sm font-semibold text-on-red">
          Showing the last snapshot that loaded. Reload failed: {error}
        </div>
      )}
      <div className="flex min-h-0 flex-1">
        {view === "cases" && hypotheses.length > 0 ? (
          <>
            <CaseList
              snapshot={snapshot}
              hypotheses={hypotheses}
              selectedId={selected?.hypothesis_id ?? null}
              onSelect={setSelectedId}
            />
            <Panel
              key={selected?.hypothesis_id}
              snapshot={snapshot}
              runlog={runlog}
              hypothesis={selected}
              backend={backend}
              actions={actions}
            />
          </>
        ) : (
          <MainViews
            live={live}
            view={view === "graph" ? "graph" : "scatter"}
            snapshot={snapshot}
            runlog={runlog}
            hypotheses={hypotheses}
            selectedId={selected?.hypothesis_id ?? null}
            onSelect={(id) => {
              // Picking a point or a node opens its case.
              setSelectedId(id);
              setView("cases");
            }}
          />
        )}
      </div>
      <RunFeed
        steps={steps}
        live={live}
        stopReason={typeof end?.stop_reason === "string" ? end.stop_reason : null}
        spent={snapshot.budget.spent}
        current={Math.min(stepIndex ?? lastWithHypothesisOrEnd, steps.length - 1)}
        onStep={setStepIndex}
      />
      {source && <DocViewer snapshot={snapshot} backend={backend} target={source} onClose={closeSource} />}
      {trayOpen && <AccuseDialog snapshot={snapshot} backend={backend} run={run} onClose={closeTray} />}
    </div>
  );
}
