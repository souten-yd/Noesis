import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** 正本と写しの同期（backend/noesis/replication_router.py・replication_switch.py。設計は docs/REPLICATION.md）。 */
export type ReplRole = "none" | "primary" | "replica";
export interface ReplPeerInfo { role?: ReplRole; epoch?: number; platform?: string; name?: string; fingerprint?: string; latest?: number; applied_seq?: number | null; outbox_pending?: number; at?: string; version?: string }
export interface ReplReport { added?: Record<string, number>; duplicate?: Record<string, number>; unresolved?: Record<string, number>; not_merged?: Record<string, number>; config_conflicts?: string[] }
export interface ReplLast { at: string; kind: string; result?: string; reason?: string; epoch?: number; report?: ReplReport }
export interface ReplDiverged { name: string; at: string; expires: string; path: string }
export interface ReplMe { items?: number; platform: string; name: string; fingerprint: string; version: string; cluster_id: string; latest: number; floor: number; applied_seq: number | null; outbox: { pending: number; failed: number; oldest_at: string; last_error: string; last_ok: string } }
export interface ReplState {
  role: ReplRole; epoch: number; preferred: string; promote_seconds: number; fence: { kind: "switch" | "yield"; until?: number } | null; promoted_at: string; last_seen_primary_seq: number;
  switch: { phase: string; error: string; at: string }; switching: boolean; peer: ReplPeerInfo | null; peer_error: string; unreachable_seconds: number;
  last: ReplLast | null; notice: { at: string; text: string } | null; merge: unknown; me: ReplMe; diverged: ReplDiverged[]; i_am_preferred: boolean; attention: string[];
}
export interface ReplBanner { role: ReplRole; fence: "switch" | "yield" | null; switching: boolean; phase: string; my_platform: string; my_name: string; peer_platform: string; peer_name: string; pending: number }
export interface OutboxOp { id: string; at: string; kind: string; method: string; path: string; username: string; state: string; tries: number; status: number | null; detail: string; failed_at: string }

const KEY = ["replication"] as const;
/** 切り替えの最中は 3 秒、ふだんは 15 秒ごとに読む（進み具合を見せる）。 */
export const useReplState = () => useQuery({ queryKey: [...KEY, "state"], queryFn: () => api<ReplState>("/replication/state"), refetchInterval: (q) => (q.state.data?.switching || q.state.data?.fence ? 3000 : 15000) });
/** 全部の利用者の画面の上の帯。写し・切り替え中・書き込み停止中のときだけ中身がある。
 *  どの画面でも読み続けるので、落ち着いた写し（送る待ち 0）は 20 秒ごと。切り替え中・書き込み停止中・送る待ちがある間だけ 5 秒ごと（以前は写しなら常に 5 秒）。 */
export const useReplBanner = () => useQuery({ queryKey: [...KEY, "banner"], queryFn: () => api<ReplBanner>("/replication/banner"), refetchInterval: (q) => { const b = q.state.data; return b?.fence || b?.switching || (b?.pending ?? 0) > 0 ? 5000 : b?.role === "replica" ? 20000 : 30000; }, staleTime: 4000 });
export const useOutbox = (enabled: boolean) => useQuery({ queryKey: [...KEY, "outbox"], queryFn: () => api<{ counts: ReplMe["outbox"]; ops: OutboxOp[] }>("/replication/outbox"), enabled, refetchInterval: 30000 });

function useAct<T, V = void>(fn: (v: V) => Promise<T>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSettled: () => { void qc.invalidateQueries({ queryKey: KEY }); void qc.invalidateQueries({ queryKey: ["peer"] }); void qc.invalidateQueries({ queryKey: ["diag"] }); } });
}
export const useReplSwitch = () => useAct(() => api<{ started: boolean; by: string }>("/replication/switch", { method: "POST" }));
export const useReplSettings = () => useAct((v: { preferred?: "self" | "peer" | "auto"; promote_minutes?: number }) => api<ReplState>("/replication/settings", { method: "PUT", json: v }));
export const useReplDismissNotice = () => useAct(() => api<{ ok: boolean }>("/replication/notice", { method: "DELETE" }));
export const useOutboxDismiss = () => useAct((id: string) => api<{ dismissed: boolean }>(`/replication/outbox/${encodeURIComponent(id)}`, { method: "DELETE" }));
