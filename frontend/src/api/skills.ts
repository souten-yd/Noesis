/** スキルの台帳の一覧（backend/noesis/skills_router.py と対）。読むだけ。 */
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";

export interface SkillStats { uses: number; results: number; success: number; failure: number; blocked: number; failure_rate: number | null; last_used: string; stumbles: Record<string, number> }
export interface SkillFlag { kind: "often_fails" | "stumble_linked" | "polish_candidate" | "review_only"; why: string }
export interface SkillVersionRow { version: string; tree_sha256: string; verdict: string; approved_by: string; approved_at: string; rewrites: number }
export interface SkillRow {
  id: string; name: string; summary: string; origin: "download" | "own"; source: string; repository: string; installed: boolean; version: string | null; enabled: boolean;
  verdict: string; grants: { scope?: string[]; scripts?: boolean }; approved_by: string; installed_at: string; candidate: string | null;
  versions: SkillVersionRow[]; stats: SkillStats; by_version: Record<string, SkillStats>; flags: SkillFlag[];
}
export interface SkillList { rev: number; migrated: { at: string; by: string; counts: Record<string, number> } | null; window_days: number; skills: SkillRow[]; flagged: number }

export const useSkills = () => useQuery({ queryKey: ["skills"], queryFn: () => api<SkillList>("/skills"), retry: false });
