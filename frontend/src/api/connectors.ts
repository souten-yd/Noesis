import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** 収集の connector（backend/noesis/connectors.py・connectors_router.py）。管理者だけ。鍵の値は返らない（has_key だけ）。 */
export interface ConnectorTerms {
  id: string; status: "confirmed" | "partial" | "per_site" | "unconfirmed"; license: string; storage: string; redistribution: "allowed" | "conditional" | "forbidden" | "unknown";
  rate: string; tos_url: string; notes: string; checked_at: string; ai_use: string;
}
export interface ConnectorLast { at: string; ok: boolean; count: number; error: string; skipped: string; ms: number; note?: string; stopped?: boolean }
export type SettingValue = string[] | number | boolean | string | { name: string; url: string }[];
export interface Connector {
  id: string; kind: string; kind_label: string; label: string; desc: string; adapted: boolean; scheduled: boolean; enabled: boolean; interval_minutes: number;
  daily_items: number; daily_mb: number; settings: Record<string, SettingValue>; has_key_option: boolean; has_key: boolean; key_required: boolean; key_help?: { url: string; text: string } | null; terms_ack: boolean; needs_ack: boolean; terms: ConnectorTerms;
  usage: { day: string; items: number; mb: number; requests: number }; budget_stop: { at: string; reason: string } | null; last: ConnectorLast | null; last_ok_at: string;
}
export interface ConnectorList {
  connectors: Connector[]; kinds: Record<string, string>; promotion: Record<string, boolean | number>; tiers: Record<string, Record<string, number>>; tier_labels: Record<string, string>;
  rest: boolean; limits: { interval: [number, number]; daily_items: number; daily_mb: number };
}
export interface ConnectorPatch {
  enabled?: boolean; interval_minutes?: number; daily_items?: number; daily_mb?: number; terms_ack?: boolean; settings?: Record<string, SettingValue>;
}

const KEY = ["connectors"] as const;
export const useConnectors = () => useQuery({ queryKey: KEY, queryFn: () => api<ConnectorList>("/connectors"), staleTime: 10_000 });

export function useConnectorMutations() {
  const qc = useQueryClient();
  const done = () => qc.invalidateQueries({ queryKey: KEY });
  return {
    patch: useMutation({ mutationFn: (v: { id: string; body: ConnectorPatch }) => api<Connector>(`/connectors/${v.id}`, { method: "PUT", json: v.body }), onSuccess: done }),
    promotion: useMutation({ mutationFn: (body: Record<string, boolean | number>) => api("/connectors/promotion", { method: "PUT", json: body }), onSuccess: done }),
    setKey: useMutation({ mutationFn: (v: { id: string; value: string }) => api(`/connectors/${v.id}/key`, { method: "PUT", json: { value: v.value } }), onSuccess: done }),
    delKey: useMutation({ mutationFn: (id: string) => api(`/connectors/${id}/key`, { method: "DELETE" }), onSuccess: done }),
    run: useMutation({ mutationFn: (id: string) => api<{ ran: boolean; reason: string; count: number; error?: string }>(`/connectors/${id}/run`, { method: "POST" }), onSuccess: done }),
  };
}

/** sitemap の候補（登録済みの取得先のドメイン。通信しない）と、サイトの sitemap を探す（robots.txt を守る・文書は作らない）。 */
export interface SitemapSuggestion { domain: string; url: string; sources: number; has_feed: boolean; added: boolean }
export interface SitemapProbe { host: string; roots: { url: string; kind: string; urls: number; newest: string; news: boolean }[]; notes: string[] }
export const useSitemapSuggestions = (enabled: boolean) => useQuery({ queryKey: [...KEY, "sitemap-suggestions"], enabled, staleTime: 30_000, queryFn: () => api<{ suggestions: SitemapSuggestion[] }>("/connectors/sitemap/suggestions") });
export const useSitemapProbe = () => useMutation({ mutationFn: (url: string) => api<SitemapProbe>("/connectors/sitemap/probe", { method: "POST", json: { url } }) });

/** 国会図書館のデータの取り除き（backend/noesis/source_purge.py）。管理者だけ。見積り（dry_run）→ 確認 → 小分けに裏で実行。写しでは 409。 */
export interface PurgePlan {
  books: { docs: number; body_chars: number; stages: Record<string, number>; vectors: number }; books_other: number; store: { pids: number; files: number; bytes: number };
  jobs: number; documents: number; claims: number; evidences: number; relationships: number; mentions: number; classes: number; demand: number; entities: { touched: number; delete: number; keep: number }; connectors: string[];
}
export interface PurgeStatus {
  state: "idle" | "running" | "done" | "failed" | "interrupted"; phase?: string; started_at?: string; finished_at?: string; error?: string; local_only?: boolean;
  phases?: Record<string, { done: number; total: number }>; result?: { seconds?: number };
}
export interface PurgeInfo { status: PurgeStatus; marker: { id: string; at: string } | null; role: string }
export const usePurgeStatus = (enabled: boolean) => useQuery({ queryKey: [...KEY, "ndl-purge"], enabled, queryFn: () => api<PurgeInfo>("/connectors/ndl/purge"), refetchInterval: (q) => (q.state.data?.status.state === "running" ? 2000 : false) });
export function usePurgeMutations() {
  const qc = useQueryClient();
  const done = () => qc.invalidateQueries({ queryKey: KEY });
  return {
    estimate: useMutation({ mutationFn: () => api<PurgePlan & { dry_run: true }>("/connectors/ndl/purge", { method: "POST", json: { dry_run: true } }) }),
    purge: useMutation({ mutationFn: () => api<PurgeStatus>("/connectors/ndl/purge", { method: "POST", json: { dry_run: false, confirm: "ndl" } }), onSuccess: done }),
  };
}
