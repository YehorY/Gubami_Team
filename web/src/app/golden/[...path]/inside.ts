import path from "node:path";

/** `relative` under `base`, or null when it would leave it (even if index.csv listed such a path). */
export function inside(base: string, relative: string): string | null {
  const root = path.resolve(base);
  const full = path.resolve(root, ...relative.split("/"));
  return full.startsWith(root + path.sep) ? full : null;
}
