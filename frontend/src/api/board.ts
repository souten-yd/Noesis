/** 掲示板の画面の API の型と取得（backend/noesis/board_router.py の /board/view/* と対）。管理者だけ。読むのは 15 秒ごと（軽い読み取りだけ・書かない）。 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type TaskState = "submitted" | "claimed" | "working" | "input_required" | "blocked" | "review" | "completed" | "failed" | "canceled" | "rejected" | "resume_wait" | "quarantined";
export type BoardCategory = "task" | "question" | "event" | "talk";

export interface BoardTask {
  uid: string; state: TaskState; title: string; priority: number; depends_on: string[]; holder: { cli?: string; model?: string; role?: string }; holder_machine: string; token: number;
  lease_until: string; claimed_at: string; last_progress_at: string; attempts: number; max_attempts: number; escalation: number; checkpoint: { next?: string; done?: string; branch?: string; commit?: string };
  acceptance: { id: string; text: string; passed: boolean }[]; dup_work: unknown[]; created_at: string; scope: { paths?: string[]; contracts?: string[] };
}
export interface BoardQuestion { uid: string; thread: string; task_uid: string; kind: string; text: string; default_action: string; deadline: string; machine: string; at: string }
export interface BoardMachine { name: string; roles: string[]; trust: string; last_seen: string }
export interface BoardHealth {
  expired_now: number; expired_24h: number; resume_wait: number; stalled: number; quarantined_tasks: number; quarantined_posts: number; rejected: number;
  rejected_reasons: Record<string, number>; since: string; posts: number; open_questions: number;
}
export interface BoardOverview { questions: BoardQuestion[]; tasks: BoardTask[]; by_state: Record<string, number>; machines: BoardMachine[]; health: BoardHealth; primary: boolean }
export interface BoardThreadRow { key: string; category: BoardCategory; label: string; title: string; n: number; last_at: string; last_id: number; machines: string[]; needs_human: boolean; task_uid: string; task_state: string }
export interface BoardThreads { threads: BoardThreadRow[]; counts: Record<BoardCategory, number> }
export interface BoardPostRow { id: number; uid: string; kind: string; machine: string; author: { cli?: string; role?: string; account?: string }; task_uid: string | null; thread: string; refs: string[]; body: Record<string, unknown>; at: string; trust: string }
export interface BoardThread { key: string; posts: BoardPostRow[]; task: BoardTask | null; needs_human: boolean }

export const STATE_LABEL: Record<string, string> = {
  submitted: "未着手", claimed: "担当が決まった", working: "作業中", input_required: "人の答え待ち", blocked: "詰まっている", review: "確認待ち", completed: "完了", failed: "失敗",
  canceled: "中止", rejected: "却下", resume_wait: "再開待ち", quarantined: "隔離（失敗が続いた）",
};
export const KIND_LABEL: Record<string, string> = {
  task: "仕事", checkpoint: "途中の記録", message: "連絡", question: "質問", answer: "答え", input_required: "人の答えが要る", decision: "決定", contract: "取り決め", outcome: "出来事",
  stumble: "つまずき", skill_use: "スキルの使用", env: "環境", cost: "費用", machine: "機械", claim: "取得",
};

const KEY = ["board"] as const;
const poll = { refetchInterval: 15_000, retry: false } as const;
export const useBoardOverview = () => useQuery({ queryKey: [...KEY, "overview"], queryFn: () => api<BoardOverview>("/board/view/overview"), ...poll });
export const useBoardThreads = (category: string) => useQuery({ queryKey: [...KEY, "threads", category], queryFn: () => api<BoardThreads>(`/board/view/threads?category=${category}`), ...poll });
export const useBoardThread = (key: string | null) => useQuery({ queryKey: [...KEY, "thread", key], enabled: !!key, queryFn: () => api<BoardThread>(`/board/view/thread?key=${encodeURIComponent(key ?? "")}`), ...poll });

export function useBoardActions() {
  const qc = useQueryClient();
  const done = () => qc.invalidateQueries({ queryKey: KEY });
  return {
    answer: useMutation({ mutationFn: (v: { thread: string; text: string }) => api<{ id: number }>("/board/view/answer", { method: "POST", json: v }), onSuccess: done }),
    close: useMutation({ mutationFn: (v: { uid: string; to: "canceled" | "completed" }) => api<{ state: string }>(`/board/view/tasks/${v.uid}/close`, { method: "POST", json: { to: v.to } }), onSuccess: done }),
    extend: useMutation({ mutationFn: (v: { uid: string; minutes: number }) => api<{ ok: boolean }>(`/board/view/tasks/${v.uid}/extend`, { method: "POST", json: { minutes: v.minutes } }), onSuccess: done }),
  };
}
