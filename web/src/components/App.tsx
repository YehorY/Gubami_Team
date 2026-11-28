"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { backendFromLocation, type Backend } from "@/data/backend";
import type { RunEvent, Snapshot } from "@/domain/contract";
import { buildSteps } from "@/domain/view";
import { AccuseDialog } from "./AccuseDialog";
import { DocViewer } from "./DocViewer";
import { CaseList } from "./CaseList";
import { Header, type View } from "./Header";
import { MainViews } from "./MainViews";
import { Panel, type PanelActions } from "./Panel";
import { RunFeed } from "./RunFeed";
import type { ViewerTarget } from "./ui";

const POLL_MS = 5000;

export function App() {
  const [backend] = useState<Backend | null>(() =>
    typeof window === "undefined" ? null : backendFromLocation(window.location.search),
  );
  const [data, setData] = useState<{ snapshot: Snapshot; runlog: RunEvent[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [stepIndex, setStepIndex] = useState<number | null>(null);
  const [source, setSource] = useState<ViewerTarget | null>(null);
  const [trayOpen, setTrayOpen] = useState(false);
  const [view, setView] = useState<View>("cases");

  const reload = useCallback(async () => {
    if (!backend) return;
    try {
      setData(await backend.load());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [backend]);

  useEffect(() => {
    if (!backend) return;
    let alive = true;
    const pull = () =>
      backend.load().then(
        (loaded) => {
          if (!alive) return;
          setData(loaded);
          setError(null);
        },
        (e: unknown) => alive && setError(e instanceof Error ? e.message : String(e)),
      );
    void pull();
    // A live run replaces the snapshot after every step; the mock never changes on its own.
    const timer = backend.kind === "mock" ? null : window.setInterval(pull, POLL_MS);
    return () => {
      alive = false;
      if (timer) window.clearInterval(timer);
    };
  }, [backend]);

  const hypotheses = useMemo(
    () =>
      [...(data?.snapshot.hypotheses ?? [])].sort(
        (a, b) => (a.rank ?? Number.MAX_SAFE_INTEGER) - (b.rank ?? Number.MAX_SAFE_INTEGER),
      ),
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
    review: (id, decision, reason, fingerprint) => run(() => backend.review(id, decision, reason, fingerprint)),
    run,
    openSource: setSource,
  };
  const end = runlog.find((e) => e.type === "run_end");
  const live = backend.kind === "live" && !end;

  return (
    <div className="relative flex h-screen min-w-[1360px] flex-col overflow-hidden bg-bg text-ink">
      <Header
        snapshot={snapshot}
        backend={backend}
        view={view}
        onView={setView}
        onOpenTray={() => setTrayOpen(true)}
      />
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
        current={Math.min(stepIndex ?? steps.length - 1, steps.length - 1)}
        onStep={setStepIndex}
      />
      {source && <DocViewer snapshot={snapshot} backend={backend} target={source} onClose={closeSource} />}
      {trayOpen && <AccuseDialog snapshot={snapshot} backend={backend} run={run} onClose={closeTray} />}
    </div>
  );
}
