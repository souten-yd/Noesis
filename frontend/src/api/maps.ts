import { useQuery } from "@tanstack/react-query";
import { api } from "./client";

/** ルートマップ・機能マップ（backend/noesis/route_map_api.py）。管理者だけ。鍵の値は含まれない。 */
export interface MapRoute { id: string; src: string; dst: string; channel: string; carries: string; guards: string[]; owner: string[]; stage: string; notes: string; status: "active" | "wip"; purposes: string[] }
export interface RouteMapData {
  nodes: { id: string; label: string }[]; routes: MapRoute[];
  channels: { id: string; label: string }[]; guards: { id: string; label: string }[]; 
  /** 情報の流れの段（取得 → 保存 → … → 画面、横に同期・運用）。docs/ROUTE-MAP.md と同じ分け方 */
  stages: { id: string; label: string; note: string }[];
  unguarded: string[];
  verify: { total: number; ok: number; known: number; failed: { target: string; check: string; detail: string }[];
    kinds: Record<string, { ok: number; known: number; failed: number }>; known_gaps: { target: string; check: string; risk: string; reason: string }[] };
}
export interface MapFeature { id: string; label: string; group: string; summary: string; screens: { path: string; file: string; label: string }[]; api: { method: string; path: string; file: string }[];
  files: string[]; tests: string[]; e2e: string[]; docs: string[]; routes: { id: string; stage: string; label: string }[] }
export interface FeatureMapData {
  features: MapFeature[]; groups: { id: string; label: string }[];
  stats: { features: number; api: number; screens: number; files: number; docs: number; routes: number };
  unassigned: { api: string[]; screens: string[]; files: string[]; docs: string[]; tests: string[]; e2e: string[] };
  problems: { target: string; check: string; detail: string; known: boolean; reason: string }[];
}
export const useRouteMap = (enabled: boolean) => useQuery({ queryKey: ["route-map"], queryFn: () => api<RouteMapData>("/route-map"), enabled, staleTime: 300_000 });
export const useFeatureMap = (enabled: boolean) => useQuery({ queryKey: ["feature-map"], queryFn: () => api<FeatureMapData>("/feature-map"), enabled, staleTime: 300_000 });
