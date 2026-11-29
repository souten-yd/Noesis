import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** 知識の分野（backend/qnapnewshub/knowledge_router.py）。画面は本人のログインなので、守る資料の分野（金庫）も include_vault=true で読む。 */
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
  useQuery({ queryKey: [...KEY, detail], queryFn: () => api<ShardList>(`/knowledge/shards?include_vault=true${detail ? "&detail=true" : ""}`) });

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
