import type { MemoryRecord } from '@aegisflow/agent-sdk';

export interface VersionPair {
  older: MemoryRecord;
  newer: MemoryRecord;
}

function timeOf(iso: string): number {
  const t = Date.parse(iso);
  return Number.isNaN(t) ? 0 : t;
}

/** 版本按 valid_from 升序（时间相同按 id 升序）。 */
export function sortVersionsByValidFrom(versions: MemoryRecord[]): MemoryRecord[] {
  return [...versions].sort((a, b) => {
    const ta = timeOf(a.valid_from);
    const tb = timeOf(b.valid_from);
    if (ta !== tb) return ta - tb;
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  });
}

/** 版本链相邻版本对（older → newer），用于 Diff 对照。 */
export function buildVersionPairs(versions: MemoryRecord[]): VersionPair[] {
  const sorted = sortVersionsByValidFrom(versions);
  const pairs: VersionPair[] = [];
  for (let i = 1; i < sorted.length; i += 1) {
    const older = sorted[i - 1];
    const newer = sorted[i];
    if (older !== undefined && newer !== undefined) pairs.push({ older, newer });
  }
  return pairs;
}

/**
 * 双时态闭开区间 [valid_from, valid_to) 内在 t 时刻生效的版本。
 * valid_from <= t 且 (valid_to === null 或 t < valid_to)；多命中取 valid_from 最大者。
 */
export function activeVersionAt(versions: MemoryRecord[], t: number): MemoryRecord | null {
  let best: MemoryRecord | null = null;
  let bestFrom = -Infinity;
  for (const v of versions) {
    const from = Date.parse(v.valid_from);
    if (Number.isNaN(from) || from > t) continue;
    if (v.valid_to !== null) {
      const to = Date.parse(v.valid_to);
      if (Number.isNaN(to) || t >= to) continue;
    }
    if (best === null || from >= bestFrom) {
      best = v;
      bestFrom = from;
    }
  }
  return best;
}
