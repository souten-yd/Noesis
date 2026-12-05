import { useQuery } from "@tanstack/react-query";
import { api } from "./client";

/** つまずきの台帳（backend/noesis/pitfalls.py）。生の記録を指紋で束ねた 1 件ごと。 */
export interface Pitfall {
  fingerprint: string; symptom: string; etype: string; count: number; episodes: number; repeats: number; after_fix: number;
  status: "open" | "resolved" | "reopened"; files: string[]; first_at: string; last_at: string;
  fix: { commit: string; pr: string; how: string; cause: string; at: string } | null;
  sources?: Record<string, number>; machines?: string[];
}
export interface PitfallOverview { items: Pitfall[]; totals: { pitfalls: number; occurrences: number; episodes: number; repeats: number; after_fix: number; unresolved: number; resolved: number } }
export type PitfallSort = "repeats" | "recent" | "count";

export const usePitfalls = (sort: PitfallSort, status: string) =>
  useQuery({ queryKey: ["pitfalls", sort, status], queryFn: () => api<PitfallOverview>(`/board/pitfalls/overview?sort=${sort}&status=${status}&limit=200`), refetchInterval: 60_000 });
