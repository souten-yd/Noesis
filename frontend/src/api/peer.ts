import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** 追う側（follower）の API（backend/noesis/peer_router.py）と、負荷の記録（loadlog.py）。管理者だけ。トークンは出てこない。 */
export interface PeerSettings { stop_own_fetch: boolean; interval_minutes: number; sync_news: boolean; sync_things: boolean; sync_load: boolean; shards: string[]; sync_all_shards: boolean }
export interface PeerStatus {
  peer_platform: string; my_platform: string;
  paired: boolean; enabled: boolean; url: string; name: string; peer_fingerprint: string; my_fingerprint: string; paired_at: string; sensitivities: string[];
  last_ok: string; last_attempt: string; last_error: string; last_seconds: number | null; running: boolean; stop_own_fetch: boolean; fetch_paused: boolean;
  lag: { news: number }; cursors: { news: number; load: number }; counts: { items: number; entities: number; events: number; rels: number; docs: number };
  load: { samples: number; latest: number }; attention?: string;
  replication?: { role: string; epoch: number; cluster_id: string; attention: string; error: string; fails: number; last_ok: string; caught_up_at: string; pages: number; rows: number; resets: number; reset_seconds: number; fk_violations: number | null; fk_checked_at: string; page_ms: number };
  history: { at: string; step: string; ok: number; detail: string }[]; settings: PeerSettings;
}
export interface LoadPoint { t: number; cpu_proc: number; cpu_mach: number; cpu_max: number; rss: number; mem_avail: number; io_wb: number; io_rb: number; disk_wb: number; disk_rb: number; sql_ms: number; queue: number }
export interface LoadDaily {
  day: string; n: number; cpu_avg: number; cpu_max: number; mach_avg: number; mach_max: number; rss_max: number; rss_avg: number; avail_min: number; io_rb: number; io_wb: number; io_rc: number; io_wc: number;
  disk_rb: number; disk_wb: number; disk_rio: number; disk_wio: number; db_bytes: number; sql_n: number; sql_ms: number; queue_max: number; self_ms: number;
}
/** 1 時間あたりの書き込み・読み込み（loadlog.io_hourly）。process = このプロセス（/proc/self/io）、disk = 機械全体（/proc/diskstats） */
export interface LoadIoGroup { process: { write_bytes: number; write_calls: number; read_bytes: number; read_calls: number }; disk: { write_bytes: number; write_ops: number; read_bytes: number; read_ops: number }; flushes: number }
export interface LoadIo { hours: (LoadIoGroup & { hour: number; samples: number; flush_ms: number })[]; last_hour: LoadIoGroup & { samples: number; flush_ms: number }; avg_per_hour: LoadIoGroup; measured_hours: number }
export interface LoadSummary {
  io?: LoadIo;
  series: LoadPoint[]; daily: LoadDaily[]; ops: { name: string; n: number; ms: number; max_ms: number }[]; slow: { sql: string; n: number; ms: number; max_ms: number }[];
  funnel: Record<string, number>; cost: { samples: number; self_ms_avg: number; hook_ms_per_min: number; cpu_share_pct: number }; info: { samples: number; file_bytes: number; latest: number }; peer?: { name: string };
}
const KEY = ["peer"] as const;

/** 同期中・つないだ直後は 5 秒、ふだんは 30 秒ごとに読む。 */
export const usePeer = () => useQuery({ queryKey: KEY, queryFn: () => api<PeerStatus>("/peer"), refetchInterval: (q) => (q.state.data?.running ? 5000 : 30000) });
export const usePeerLoad = (enabled: boolean) => useQuery({ queryKey: [...KEY, "load"], queryFn: () => api<LoadSummary>("/peer/load"), enabled, staleTime: 30_000 });
export const useOwnLoad = (enabled: boolean) => useQuery({ queryKey: ["load", "own"], queryFn: () => api<LoadSummary>("/load/summary"), enabled, staleTime: 30_000 });

function useAct<T, V = void>(fn: (v: V) => Promise<T>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSuccess: () => { void qc.invalidateQueries({ queryKey: KEY }); } });
}
export const usePeerPair = () => useAct((v: { url: string; code: string; name?: string }) => api<PeerStatus>("/peer/pair", { method: "POST", json: v }));
export const usePeerSync = () => useAct(() => api<{ ok?: boolean; busy?: boolean }>("/peer/sync", { method: "POST" }));
export const usePeerEnabled = () => useAct((enabled: boolean) => api<PeerStatus>("/peer/enabled", { method: "PUT", json: { enabled } }));
export const usePeerResync = () => useAct(() => api<{ ok: boolean }>("/peer/resync", { method: "POST" }));
export const usePeerUnpair = () => useAct((purge: boolean) => api<PeerStatus>(`/peer?purge=${purge}`, { method: "DELETE" }));
