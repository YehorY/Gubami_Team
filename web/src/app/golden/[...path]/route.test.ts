import path from "node:path";
import { describe, expect, it } from "vitest";
import { inside } from "./inside";
import { GET } from "./route";

// Task 31: the golden route serves only the listed files, inert, and never a path outside tests/golden.

const call = (...parts: string[]) =>
  GET(new Request("http://localhost/golden"), { params: Promise.resolve({ path: parts }) } as never);

describe("/golden route", () => {
  it("keeps a resolved path inside its base", () => {
    expect(inside("/a/b", "c/d.csv")).toBe(path.resolve("/a/b/c/d.csv"));
    expect(inside("/a/b", "../x")).toBeNull();
    expect(inside("/a/b", "c/../../x")).toBeNull();
    expect(inside("/a/b", "/etc/passwd")).toBe(path.resolve("/a/b/etc/passwd"));
  });

  it("serves a listed record with nosniff and a sandbox CSP", async () => {
    const response = await call("records", "policy", "POL-PAY.html");
    expect(response.status).toBe(200);
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("content-security-policy")).toMatch(/^sandbox;/);
  });

  it("refuses traversal, unlisted files and malformed escapes with 404", async () => {
    for (const parts of [
      ["records", "..", "snapshot.json"],
      ["records", "%2e%2e", "snapshot.json"],
      ["records", "%zz"],
      ["documents", "..%2fsnapshot.json"],
      ["..", "..", "package.json"],
    ]) {
      expect((await call(...parts)).status, parts.join("/")).toBe(404);
    }
  });
});
