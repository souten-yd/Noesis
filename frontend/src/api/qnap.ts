import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import type { LoadSummary } from "./peer";

/** QNAP の機械（QnapAssistant）の API（backend/qnapnewshub/qnap_router.py）。管理者だけ。token は出てこない。負荷の要約は peer と同じ形（LoadSummary）。 */
export interface QnapStatus {
  paired: boolean; enabled: boolean; url: string; name: string; scopes: string[]; qnap_version: string; paired_at: string; last_ok: string; last_attempt: string; last_error: string;
  last_seconds: number | null; running: boolean; interval_minutes: number; load: { samples: number; latest: number };
  recorder: { pending_samples?: number; flush_minutes?: number; disk_bytes?: number; keep_days?: number; max_mb?: number };
  history: { at: string; step: string; ok: number; detail: string }[]; has_export: boolean;
}
export interface QnapUpdateInfo {
  current_version: string; previous_version: string; status: string; target_version: string; message: string; latest_version?: string; available?: boolean; latest_error?: string; release_url?: string;
}
export interface QnapData { fetched_at?: string; version?: string; models?: { name: string; size: number; selected: boolean }[]; recent_jobs?: unknown[]; config?: Record<string, string> }
const KEY = ["qnap"] as const;

export const useQnap = () => useQuery({ queryKey: KEY, queryFn: () => api<QnapStatus>("/qnap"), refetchInterval: (q) => (q.state.data?.running ? 5000 : 30000) });
export const useQnapLoad = (enabled: boolean) => useQuery({ queryKey: [...KEY, "load"], queryFn: () => api<LoadSummary>("/qnap/load"), enabled, staleTime: 30_000 });
export const useQnapData = (enabled: boolean) => useQuery({ queryKey: [...KEY, "data"], queryFn: () => api<QnapData>("/qnap/data"), enabled, staleTime: 30_000 });
export const useQnapUpdateInfo = (enabled: boolean) => useQuery({ queryKey: [...KEY, "update"], queryFn: () => api<QnapUpdateInfo>("/qnap/update/progress"), enabled, refetchInterval: (q) => (["downloading", "verifying", "installing", "restarting", "starting"].includes(q.state.data?.status ?? "") ? 3000 : false) });

function useAct<T, V = void>(fn: (v: V) => Promise<T>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSuccess: () => { void qc.invalidateQueries({ queryKey: KEY }); } });
}
export const useQnapPair = () => useAct((v: { url: string; code: string; name?: string }) => api<QnapStatus>("/qnap/pair", { method: "POST", json: v }));
export const useQnapSync = () => useAct(() => api<{ ok?: boolean; busy?: boolean }>("/qnap/sync", { method: "POST" }));
export const useQnapEnabled = () => useAct((enabled: boolean) => api<QnapStatus>("/qnap/enabled", { method: "PUT", json: { enabled } }));
export const useQnapUnpair = () => useAct(() => api<QnapStatus>("/qnap", { method: "DELETE" }));
export const useQnapCheckUpdate = () => useAct(() => api<QnapUpdateInfo>("/qnap/update"));
export const useQnapApplyUpdate = () => useAct((version: string) => api<{ ok: boolean; target_version: string }>("/qnap/update", { method: "POST", json: { confirm: true, version } }));

/** ベンチマーク（QNAP の /api/remote/bench*。QNAP 側は token 不要・LAN だけ。backend/qnapnewshub/qnap_bench.py）。ペアリングしていなくても住所だけで測れる。 */
export interface BenchResult {
  id: string; kind: string; title?: string; ok: boolean; error?: string; seconds: number; prompt_tokens: number; prompt_tps: number; gen_tokens: number; gen_tps: number; cached_tokens: number;
  answer: string; server_rss_peak_bytes: number; mem_available_min_bytes: number; temp_max_c: number;
}
export interface BenchRun {
  id: string; label?: string; status: string; error?: string; started_at: number; finished_at?: number; model: string; device?: string; device_note?: string; effective?: Record<string, string>;
  load_seconds: number; total: number; done: number; current?: string; results: BenchResult[]; restored: boolean; restore_error?: string;
  summary?: { tasks: number; ok_tasks: number; seconds: number; prompt_tps: number; gen_tps: number; temp_max_c: number; server_rss_peak_bytes: number; mem_available_min_bytes: number };
}
export interface BenchRow { id: string; label: string; model: string; device: string; status: string; prompt_tps: number | null; gen_tps: number | null; seconds: number | null; temp_max_c: number | null; rss: number | null; settings: Record<string, string>; started_at: number }
export interface BenchOverview { address: string; paired: boolean; models: { path: string; name: string; size: number; selected: boolean }[]; runs: BenchRun[]; running: BenchRun | null; table: BenchRow[] }
export interface BenchStartBody { model: string; settings: Record<string, unknown>; sets: string[]; articles: number; label: string }
export interface BenchDownloadState { status?: string; active?: boolean; name?: string; written_bytes?: number; total_bytes?: number; error?: string }

export const useBench = () => useQuery({ queryKey: [...KEY, "bench"], queryFn: () => api<BenchOverview>("/qnap/bench"), retry: false, refetchInterval: (q) => (q.state.data?.running ? 2500 : 30000) });
export const useBenchDownload = (enabled: boolean) => useQuery({ queryKey: [...KEY, "bench-dl"], queryFn: () => api<BenchDownloadState>("/qnap/bench/download"), enabled, refetchInterval: (q) => (q.state.data?.active ? 2500 : false) });
export const useBenchStart = () => useAct((v: BenchStartBody) => api<{ id: string; total: number }>("/qnap/bench", { method: "POST", json: v }));
export const useBenchCancel = () => useAct((id: string) => api<{ ok: boolean }>(`/qnap/bench/${id}`, { method: "DELETE" }));
export const useBenchAddress = () => useAct((url: string) => api<{ address: string }>("/qnap/bench/address", { method: "POST", json: { url } }));
export const useBenchModelDownload = () => useAct((v: { url: string; filename: string; sha256: string }) => api<{ ok: boolean }>("/qnap/bench/download", { method: "POST", json: v }));
export const useBenchRun = (id: string | null) => useQuery({ queryKey: [...KEY, "bench-run", id], queryFn: () => api<BenchRun>(`/qnap/bench/${id}`), enabled: !!id, staleTime: 60_000 });
