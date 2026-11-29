"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, backendFromLocation, forgetToken, type Backend } from "@/data/backend";
import { fetchOperator } from "@/data/operator";
import type { RunEvent, Snapshot } from "@/domain/contract";
import type { OperatorStatus } from "@/domain/operator";

const POLL_MS = 5000;

/**
 * The board's loading rules for the desk (components/App.tsx): the same backend from the same query
 * (`?api=` with the tab's token, `?snapshot=`, `?mock`), one load at a time, a poll every 5 s on a live
 * backend, and on 401 back to the start screen with the refused token dropped.
 */
export function useDeskData(backendSearch: string) {
  const [backend] = useState<Backend | null>(() =>
    typeof window === "undefined" ? null : backendFromLocation(backendSearch),
  );
  const [data, setData] = useState<{ snapshot: Snapshot; runlog: RunEvent[] } | null>(null);
  const [operator, setOperator] = useState<OperatorStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const stopped = useRef(false);

  const reload = useCallback(() => {
    const next = queue.current.then(async () => {
      if (!backend || stopped.current) return;
      try {
        const loaded = await backend.load();
        setData(loaded);
        setOperator(await fetchOperator(backend, loaded.snapshot));
        setError(null);
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) {
          stopped.current = true;
          if (backend.kind === "live") forgetToken(backend.address);
          const params = new URLSearchParams();
          if (backend.kind === "live") params.set("api", backend.address);
          params.set("reason", "unauthorized");
          window.location.assign(`/?${params}`);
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

  return { backend, data, operator, error, reload };
}
