import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api } from "./client";

/** 知識の分野（backend/noesis/knowledge_router.py）。画面は本人のログインなので、守る資料の分野（金庫）も include_vault=true で読む。 */
export type ShardState = "resident" | "index_only" | "dormant";
export interface Shard {
  id: string; label: string; vault: boolean; state: ShardState; needs_policy: boolean; builtin: boolean;
  docs: number | null; body_chars: number | null; latest_seq: number | null;
  /** detail=true のときだけ（エキスパート） */
  vectors?: number; meta_only?: number; kinds?: Record<string, number>; index_bytes?: number; body_bytes?: number; index_open?: boolean; body_open?: boolean;
}
export interface ShardList { shards: Shard[]; options: { max_open_bodies: number; idle_seconds: number }; states: ShardState[]; vault_permitted: boolean }

const KEY = ["knowledge-shards"] as const;

export const useShards = (detail: boolean) =>
  useQuery({ queryKey: [...KEY, detail], queryFn: () => api<ShardList>(`/knowledge/shards?include_vault=true${detail ? "&detail=true" : ""}`), staleTime: detail ? 5_000 : 60_000 });

export function useSetShardState() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; state: ShardState }) => api<Shard>(`/knowledge/shards/${v.id}/state`, { method: "PUT", json: { state: v.state } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}
export function useAddShard() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; label: string; vault: boolean }) => api<Shard>("/knowledge/shards", { method: "POST", json: v }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}
export function useSetShardOptions() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { max_open_bodies?: number; idle_seconds?: number }) => api<ShardList["options"]>("/knowledge/options", { method: "PUT", json: v }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}

/** 資料の検索（POST だが読むだけ）。探す画面が使う。画面は本人のログインなので、守る資料の分野（金庫）も含める（鍵の印つきで出す）。 */
export interface KnowledgeHit {
  shard: string; snippet?: string; score?: number;
  doc: { id: number; ident: string; kind: string; title: string; url: string; source: string; published_at: string | null; abstract: string; sensitivity: string };
}
export const useKnowledgeSearch = (q: string, limit = 8) =>
  useQuery({
    queryKey: ["knowledge-search", q, limit],
    enabled: q.trim() !== "",
    // 金庫（守る資料）は読む権限のある人だけ。権限が無ければ 403 になるので、公開の資料だけで探し直す（資料のまとまりを丸ごと失敗にしない）
    placeholderData: keepPreviousData,      // 語を打ち直しても、次の結果が届くまで前の結果を出したまま
    queryFn: async ({ signal }) => {
      type Out = { hits: KnowledgeHit[]; skipped: unknown[]; shards: string[] };
      const run = (include_vault: boolean) => api<Out>("/knowledge/search", { method: "POST", json: { q: q.trim(), limit, include_vault }, signal });
      try {
        return await run(true);
      } catch (e) {
        if (e instanceof ApiError && e.status === 403) return run(false);
        throw e;
      }
    },
    staleTime: 30_000,
    retry: false,
  });
