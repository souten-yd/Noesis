import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** 世代のバックアップ（backend/noesis/backup_router.py）。管理者だけ。 */
export interface BackupConfig { enabled: boolean; dir: string; time: string; daily_keep: number; weekly_keep: number; include_secrets: boolean }
export interface BackupView {
  dir: string;
  diagnostics: Omit<BackupConfig, "dir"> & {
    configured: boolean; last_success: string | null; last_attempt: string | null; last_ok: boolean | null; last_error: string; last_size: number | null; last_seconds: number | null;
    total_bytes: number; test: { at: string | null; ok: boolean | null; error: string; name: string | null };
  };
  generations: { name: string; kind: "gen" | "pre"; at: string; size: number; source: string }[];
}

const key = ["backup"] as const;
export const useBackup = () => useQuery({ queryKey: key, queryFn: () => api<BackupView>("/backup") });

/** 操作のあとは、失敗でも状態（最後の結果）と要対応を読み直す。 */
function useAction<V, R>(fn: (v: V) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSettled: () => { void qc.invalidateQueries({ queryKey: key }); void qc.invalidateQueries({ queryKey: ["diag"] }); } });
}
export const useSaveBackup = () => useAction((patch: Partial<BackupConfig>) => api<BackupConfig>("/backup/config", { method: "PUT", json: patch }));
export const useRunBackup = () => useAction(() => api<{ name: string; size: number }>("/backup/run", { method: "POST" }));
export const useTestBackup = () => useAction(() => api<{ name: string }>("/backup/restore-test", { method: "POST" }));
export const useRestoreBackup = () => useAction((name: string) => api<{ restart_hint: string }>("/backup/restore", { method: "POST", json: { name } }));
