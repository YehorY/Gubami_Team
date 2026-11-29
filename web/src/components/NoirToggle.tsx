"use client";

import { useSyncExternalStore } from "react";
import { SKIN_KEY } from "@/app/skin";

/* Task 66: the header switch of the "noir" skin (app/skin.ts, app/noir.css). */

const listeners = new Set<() => void>();
const subscribe = (fn: () => void) => {
  listeners.add(fn);
  return () => listeners.delete(fn);
};
const read = () => document.documentElement.getAttribute("data-skin") === "noir";

export function setSkin(noir: boolean): void {
  if (noir) document.documentElement.setAttribute("data-skin", "noir");
  else document.documentElement.removeAttribute("data-skin");
  try {
    sessionStorage.setItem(SKIN_KEY, noir ? "noir" : "default");
  } catch {
    // storage unavailable: the choice lasts until reload
  }
  listeners.forEach((fn) => fn());
}

/** The header button: switches the look only; nothing on the board changes. */
export function NoirToggle() {
  const noir = useSyncExternalStore(subscribe, read, () => false);
  return (
    <button
      type="button"
      data-noir="toggle"
      aria-pressed={noir}
      title="Switch the look of the board (noir desk or default). Nothing else changes."
      onClick={() => setSkin(!noir)}
      className="flex-none rounded-md border border-line2 bg-surface px-2.5 py-1.5 text-sm text-ink2"
    >
      {noir ? "Default look" : "Noir look"}
    </button>
  );
}
