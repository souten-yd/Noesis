import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api } from "./client";

/** データの移行（backend/qnapnewshub/migration_router.py）。管理者だけ。 */
export interface MigrationHighlight { key: string; label: string; count: number }
export interface MigrationInspect {
  ok: boolean; format: number; app_version: string; created_at: string; includes_secrets: boolean; files: number; bytes: number;
  highlights: MigrationHighlight[]; has_settings: boolean; excluded: string[]; skipped: { path: string; reason: string }[];
}
export interface MigrationLast { ok: boolean; at: string; backup?: string; error?: string; failed?: string; app_version?: string; created_at?: string; includes_secrets?: boolean }
export interface MigrationStatus { pending: { staged_at: string; result: MigrationInspect } | null; last: MigrationLast | null; max_upload_bytes: number; restart_hint: string }
export interface MigrationExport { id: string; size: number; files: number; includes_secrets: boolean; name: string }
export interface MigrationUpload { id: string; size: number; inspect: MigrationInspect }

const KEY = ["migration"] as const;
export const useMigration = () => useQuery({ queryKey: KEY, queryFn: () => api<MigrationStatus>("/migration") });
export const useMakeExport = () => useMutation({ mutationFn: (include_secrets: boolean) => api<MigrationExport>("/migration/export", { method: "POST", json: { include_secrets } }) });

/** ファイルをそのまま本文として送る（メモリに載せず、ブラウザがファイルから流す）。 */
export const useUploadArchive = () => useMutation({
  mutationFn: async (file: File) => {
    const res = await fetch("/api/v1/migration/upload", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/octet-stream" }, body: file });
    const body = await res.json().catch(() => null);
    if (!res.ok) throw new ApiError(res.status, typeof body?.detail === "string" ? body.detail : `エラー (${res.status})`);
    return body as MigrationUpload;
  },
});
export function useStage() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (id: string) => api<{ pending: MigrationStatus["pending"] }>("/migration/stage", { method: "POST", json: { id } }), onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
}
export function useCancelPending() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: () => api<{ cancelled: boolean }>("/migration/pending", { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
}
