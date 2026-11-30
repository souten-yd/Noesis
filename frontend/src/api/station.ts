/** ニュースステーション API の型と取得（backend/qnapnewshub/station_router.py と対）。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import type { EntityType } from "./news";

export interface StationThing { id: number; name: string; type: EntityType }
export interface StationCard {
  key: string; headline: string; summary: string; ai: boolean; first_at: string; last_at: string; date: string; n_sources: number; n_articles: number;
  event_id: number | null; has_primary: boolean; watched: boolean; url: string; source: string; title: string; article_ids: number[]; things: StationThing[];
}
export interface StationField {
  id: string; name: string; color: string; flow: string; cards: StationCard[]; model: string; fallback: boolean; error: string; day: string;
  window_from: string; window_to: string; generated_at: string;
}
export interface Station { week: string; weeks: string[]; fields: StationField[]; running: boolean; enabled: boolean; time: string }

const KEY = ["station"] as const;
export const useStation = (week: string) =>
  useQuery({ queryKey: [...KEY, week], queryFn: () => api<Station>(`/station${week ? `?week=${week}` : ""}`), staleTime: 60_000, retry: false,
             refetchInterval: (q) => (q.state.data?.running ? 5_000 : false) });
export function useRebuildStation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (field: string) => api<{ started: boolean; reason?: string }>("/station/rebuild", { method: "POST", json: { field } }),
    onSuccess: () => { window.setTimeout(() => void qc.invalidateQueries({ queryKey: KEY }), 1500); },
  });
}
