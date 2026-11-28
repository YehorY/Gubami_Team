import { afterEach, describe, expect, it, vi } from "vitest";
import {
  backendFromLocation,
  checkViewUrl,
  createHttpBackend,
  createSnapshotBackend,
  forgetToken,
  readToken,
  saveToken,
  tokenKey,
} from "./backend";

// Task 31: the access token belongs to the backend it was entered for, and a view_url only reaches files.

function fakeStorage() {
  const store = new Map<string, string>();
  const storage = {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
  };
  vi.stubGlobal("window", { sessionStorage: storage });
  return store;
}

function recordFetch() {
  const calls: { url: string; auth: string | undefined }[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const headers = (init.headers ?? {}) as Record<string, string>;
    calls.push({ url, auth: headers.authorization });
    return new Response(JSON.stringify({ run_id: "r1" }));
  });
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

describe("access token storage", () => {
  it("is keyed by the backend's origin and only for http(s)", () => {
    expect(tokenKey("https://tunnel.example/")).toBe("auditclue.token@https://tunnel.example");
    expect(tokenKey("http://127.0.0.1:8000")).toBe("auditclue.token@http://127.0.0.1:8000");
    expect(tokenKey("javascript:alert(1)")).toBeNull();
    expect(tokenKey("not a url")).toBeNull();
  });

  it("never sends a token entered for one backend to another ?api=", async () => {
    fakeStorage();
    saveToken("https://real-tunnel.example", "the-real-token-123456");
    const calls = recordFetch();
    await backendFromLocation("?api=https%3A%2F%2Fattacker.example").load();
    expect(calls.length).toBeGreaterThan(0);
    expect(calls.every((c) => c.auth === undefined)).toBe(true);

    const own = recordFetch();
    await backendFromLocation("?api=https%3A%2F%2Freal-tunnel.example%2F").load();
    expect(own.every((c) => c.auth === "Bearer the-real-token-123456")).toBe(true);
  });

  it("is forgotten for that backend only", () => {
    fakeStorage();
    saveToken("http://127.0.0.1:8000", "a".repeat(20));
    saveToken("https://other.example", "b".repeat(20));
    forgetToken("http://127.0.0.1:8000/");
    expect(readToken("http://127.0.0.1:8000")).toBeNull();
    expect(readToken("https://other.example")).toBe("b".repeat(20));
  });

  it("is not stored for an address that is not http(s)", () => {
    const store = fakeStorage();
    saveToken("javascript:alert(1)", "c".repeat(20));
    expect(store.size).toBe(0);
  });
});

describe("view_url", () => {
  it("only reaches /documents/ and /records/ on the backend", () => {
    expect(checkViewUrl("/documents/doc-99990000000000000a01")).toBe("/documents/doc-99990000000000000a01");
    expect(checkViewUrl("/records/company/staff-directory.csv")).toBe("/records/company/staff-directory.csv");
    for (const bad of [
      "/../engine",
      "/documents/../engine",
      "/records/%2e%2e/snapshot",
      "/records/a/%2E%2E/%2e%2e/runlog",
      "/engine",
      "/snapshot",
      "/records/a\\b",
      "//evil.example/documents/x",
      "/records/%zz",
    ]) {
      expect(() => checkViewUrl(bad), bad).toThrow();
    }
  });

  it("documentUrl applies the same rule", () => {
    const backend = createHttpBackend("http://x", "secret");
    expect(backend.documentUrl("/records/company/a.csv")).toBe("http://x/records/company/a.csv");
    expect(backend.documentUrl("/records/a\\b")).toBeNull();
    expect(backend.documentUrl("/../engine")).toBeNull();
  });

  it("the snapshot backend applies it too", async () => {
    const calls = recordFetch();
    const backend = createSnapshotBackend("/golden/snapshot.json", null, "/golden");
    expect(backend.documentUrl("/../snapshot.json")).toBeNull();
    await expect(backend.fetchDocument("/../snapshot.json")).rejects.toThrow();
    expect(calls).toHaveLength(0);
  });
});
