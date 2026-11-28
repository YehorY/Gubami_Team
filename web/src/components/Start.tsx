"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, useSyncExternalStore } from "react";
import { forgetToken, probeHealth, readToken, saveToken, tokenKey } from "@/data/backend";
import { Caps } from "./ui";

const delay = (ms: number) => ({ animationDelay: `${ms}ms` });
const noop = () => () => {};

const STEPS: [string, string, string][] = [
  ["1", "Cases", "Every suspicion is a case with a plain reason, grouped by what it needs from you."],
  ["2", "Evidence", "Each claim opens its source: the ledger row, the page, the field."],
  ["3", "Decision", "You read exactly what would be sent. Nothing leaves until you approve it."],
];

/** The first screen: what this is, and the way into the investigation. */
export function Start() {
  // The connection form reads the address bar and the tab's storage, so it renders on the client only.
  const onClient = useSyncExternalStore(noop, () => true, () => false);

  return (
    <div className="guide flex min-h-screen flex-col bg-bg text-ink">
      <header className="flex h-14 flex-none items-center gap-3 px-8">
        <span className="size-2.5 rounded-full bg-red" />
        <span className="text-[15px] font-semibold">Fraud investigation</span>
        <span className="flex-1" />
        <Link href="/guide" className="text-[13.5px] text-ink2 underline underline-offset-2">
          How it works
        </Link>
      </header>

      <main className="mx-auto flex w-full max-w-[860px] flex-1 flex-col justify-center gap-9 px-8 pb-16">
        <div className="flex flex-col gap-4">
          <Caps className="animate-rise">For the auditor</Caps>
          <h1
            className="animate-rise text-[52px] leading-[1.05] font-semibold tracking-[-.02em] text-balance"
            style={delay(60)}
          >
            Find who cooked the books. Prove it.
          </h1>
          <p className="max-w-[640px] animate-rise text-[17px] text-pretty text-ink2" style={delay(160)}>
            The investigation reads the whole ledger, asks only for the documents that decide something,
            and prepares each finding with its evidence. You review it and decide what is sent.
          </p>
        </div>

        <div className="flex animate-rise items-center gap-3" style={delay(260)}>
          {onClient ? <Enter /> : <span className="h-[46px]" />}
        </div>

        <ol className="grid grid-cols-3 gap-4">
          {STEPS.map(([n, title, text], i) => (
            <li
              key={n}
              className="flex animate-rise flex-col gap-1.5 rounded-md border border-line bg-surface px-4 py-3.5"
              style={delay(380 + i * 110)}
            >
              <span className="flex items-center gap-2">
                <span className="flex size-[22px] items-center justify-center rounded-full bg-ink font-mono text-[11.5px] font-semibold text-surface">
                  {n}
                </span>
                <span className="text-[15px] font-semibold">{title}</span>
              </span>
              <span className="text-[13.5px] text-pretty text-ink2">{text}</span>
            </li>
          ))}
        </ol>
      </main>
    </div>
  );
}

function Enter() {
  const router = useRouter();
  const search = window.location.search;
  const [api, setApi] = useState(
    () => new URLSearchParams(search).get("api") ?? process.env.NEXT_PUBLIC_API_URL ?? "",
  );
  // The token is kept per backend origin: it is offered again only for the backend it was entered for.
  const [token, setToken] = useState(() => readToken(api) ?? "");
  const [open, setOpen] = useState(api !== "" || new URLSearchParams(search).has("reason"));
  const address = api.trim();
  const unauthorized = new URLSearchParams(search).get("reason") === "unauthorized";
  const [health, setHealth] = useState<{ address: string; text: string; ok: boolean } | null>(null);

  // GET /health needs no token: say "connected" or "cannot reach the backend" before the board opens.
  useEffect(() => {
    if (!/^https?:\/\/\S+$/.test(address)) return;
    const abort = new AbortController();
    const timer = window.setTimeout(() => {
      probeHealth(address, abort.signal).then(
        (h) =>
          setHealth({
            address,
            ok: h.status === "ok",
            text: `Connected · contract ${h.contract_version ?? "?"} · ${h.profile ?? "no snapshot yet"} · token ${
              h.auth === "disabled" ? "not required (local)" : "required"
            }`,
          }),
        (e: unknown) =>
          !abort.signal.aborted &&
          setHealth({
            address,
            ok: false,
            text: `Cannot reach the backend${e instanceof Error && e.message ? `: ${e.message}` : ""}`,
          }),
      );
    }, 400);
    return () => {
      abort.abort();
      window.clearTimeout(timer);
    };
  }, [address]);
  const shownHealth = health && health.address === address ? health : null;

  function enter() {
    if (!address) {
      const kept = new URLSearchParams(search);
      kept.delete("reason");
      return router.push(`/board${kept.size ? `?${kept}` : ""}`);
    }
    // Only an http(s) address is a backend; a token is never stored for anything else.
    if (!tokenKey(address)) return setHealth({ address, ok: false, text: "The backend address must start with http:// or https://" });
    const secret = token.trim();
    // The token stays in this tab's storage, under this backend's origin. It is never written into the link.
    if (secret) saveToken(address, secret);
    else forgetToken(address);
    router.push(`/board?api=${encodeURIComponent(address)}`);
  }

  return (
    <form
      className="flex w-full flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        enter();
      }}
    >
      <div className="flex items-center gap-3">
        <button
          type="submit"
          className="rounded-md bg-ink px-6 py-3 text-[15.5px] font-semibold text-surface transition-transform duration-150 hover:-translate-y-px"
        >
          Open the investigation →
        </button>
        <Link href="/guide" className="rounded-md border border-line2 bg-surface px-5 py-3 text-[15.5px] font-semibold">
          Take the tour
        </Link>
        <span className="text-[13px] text-ink3">
          {address ? "Connects to your backend." : "Opens with sample data."}
        </span>
      </div>

      {unauthorized && (
        <p className="text-[14px] font-semibold text-red">
          The backend refused the access token (401). Enter it again.
        </p>
      )}
      <div className="flex flex-col gap-3">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="self-start text-[13.5px] text-ink2 underline underline-offset-2"
        >
          {open ? "Hide the connection" : "Connect to a backend"}
        </button>
        {open && (
          <div className="grid max-w-[640px] grid-cols-2 gap-3 rounded-md border border-line bg-surface p-4">
            <label className="flex flex-col gap-1 text-[13px]">
              <span className="font-semibold">Backend address</span>
              <input
                type="url"
                value={api}
                onChange={(e) => setApi(e.target.value)}
                placeholder="https://…"
                autoComplete="off"
                spellCheck={false}
                className="rounded border border-line2 bg-surface px-2.5 py-2 font-mono text-[13px]"
              />
            </label>
            <label className="flex flex-col gap-1 text-[13px]">
              <span className="font-semibold">Access token</span>
              <input
                type="password"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="from your team"
                autoComplete="off"
                className="rounded border border-line2 bg-surface px-2.5 py-2 font-mono text-[13px]"
              />
            </label>
            {shownHealth && (
              <p className={`col-span-2 text-[13px] font-semibold ${shownHealth.ok ? "text-green" : "text-red"}`}>
                {shownHealth.text}
              </p>
            )}
            <p className="col-span-2 text-[12.5px] text-pretty text-ink3">
              The token is kept for this browser tab only and is never put into a link. Leave the
              address empty to look at sample data.
            </p>
          </div>
        )}
      </div>
    </form>
  );
}
