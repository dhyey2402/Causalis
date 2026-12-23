import type { Point } from "./types";

export type SearchHighlight =
  | { kind: "road"; label: string; linkIds: string[] }
  | { kind: "point"; label: string; position: Point };

export function fitSearchGeometry(paths: Point[][], width: number, height: number, fitScale: number) {
  let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
  for (const path of paths) {
    for (const [x, y] of path) {
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
    }
  }
  if (!Number.isFinite(left) || fitScale <= 0) return null;
  const center: Point = [(left + right) / 2, (top + bottom) / 2];
  const zoom = Math.min(24, width * 0.78 / (Math.max(1, right - left) * fitScale),
    height * 0.68 / (Math.max(1, bottom - top) * fitScale));
  return { center, zoom };
}
