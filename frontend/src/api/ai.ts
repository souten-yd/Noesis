import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** AI を使う作業の一覧・入切・行き先（backend/noesis/ai_tasks.py）。鍵の値は出てこない（入っているかだけ）。 */
export type AiRoute = "aonexis_first" | "openrouter_first" | "aonexis" | "openrouter";
export interface AiTask { id: string; label: string; description: string; enabled: boolean; parent: string; blocked: boolean }
export interface AiView {
  paused: boolean; route: AiRoute;
  aonexis: { base_url: string; model: string; key_set: boolean; analysis_model: string; down_seconds: number | null };
  openrouter: { model: string; digest_model: string; gist_model: string; key_set: boolean };
  tasks: AiTask[];
  today: { openrouter: number; openrouter_limit: number; aonexis: number; failed: number; last_error: string };
}
export type AiPatch = Partial<{ paused: boolean; route: AiRoute; tasks: Record<string, boolean>; base_url: string; aonexis_model: string; analysis_model: string; openrouter_model: string }>;

const KEY = ["ai"] as const;
export const AI_ROUTES: { id: AiRoute; title: string; hint: string }[] = [
  { id: "aonexis_first", title: "AONEXIS を先に", hint: "つながらないときは OpenRouter が代わります" },
  { id: "openrouter_first", title: "OpenRouter を先に", hint: "使えないときは AONEXIS が代わります" },
  { id: "aonexis", title: "AONEXIS だけ", hint: "外の AI は使いません。つながらない間は待ちます" },
  { id: "openrouter", title: "OpenRouter だけ", hint: "家の PC の AI は使いません" },
];

export const useAi = () => useQuery({ queryKey: KEY, queryFn: () => api<AiView>("/ai"), staleTime: 15_000 });
export function useSaveAi() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patch: AiPatch) => api<AiView>("/ai", { method: "PUT", json: patch }),
    onMutate: (patch) => {      // 押した瞬間に見た目を変え、断られたら戻す
      const before = qc.getQueryData<AiView>(KEY);
      if (before) qc.setQueryData<AiView>(KEY, { ...before, paused: patch.paused ?? before.paused, route: patch.route ?? before.route, tasks: before.tasks.map((t) => ({ ...t, enabled: patch.tasks?.[t.id] ?? t.enabled })) });
      return { before };
    },
    onError: (_e, _p, ctx) => { if (ctx?.before) qc.setQueryData(KEY, ctx.before); },
    onSuccess: (view) => { qc.setQueryData(KEY, view); qc.invalidateQueries({ queryKey: ["news", "settings"] }); },      // 値の置き場は同じ settings.json
  });
}
