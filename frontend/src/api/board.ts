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
export type ThreadStatus = "active" | "gate" | "merged" | "failed" | "done";
export type ThreadFilter = "" | "active" | "done" | "stumble";
/** 開発ごとの 1 行（PR・ブランチ・チーム・仕事。鍵の無い古い書き込みは key=other の「その他」）。 */
export interface BoardThreadRow {
  key: string; category: BoardCategory; label: string; title: string; n: number; last_at: string; last_id: number; machines: string[]; needs_human: boolean; task_uid: string; task_state: string;
  status: ThreadStatus; status_label: string; summary: string; summary_who: string; has_stumble: boolean;
}
export interface BoardThreads { threads: BoardThreadRow[]; counts: Record<BoardCategory, number>; filter_counts: Record<ThreadFilter, number> }
/** 会話の 1 行（backend/noesis/board_story.py humanize）。 */
export interface BoardSaid { id: number; kind: string; at: string; who: string; who_kind: "machine" | "human" | "system"; role: string; text: string; tone: "neutral" | "good" | "bad" | "ask"; fold: boolean }
export interface BoardPostRow { id: number; uid: string; kind: string; machine: string; author: { cli?: string; role?: string; account?: string }; task_uid: string | null; thread: string; refs: string[]; body: Record<string, unknown>; at: string; trust: string; said: BoardSaid }
export type BoardOpenQuestion = Omit<BoardQuestion, "task_uid" | "kind">;
export interface BoardThread { key: string; label: string; status: ThreadStatus; status_label: string; posts: BoardPostRow[]; task: BoardTask | null; needs_human: boolean; open_questions: BoardOpenQuestion[] }

/** 機械の権限（board.py ROLES）。確認の画面で「何ができるようになるか」を 1 行ずつ出す。PRIVILEGED の 3 つは外部の機械へ付けられない（API が 422 で断る）。 */
export const ROLE_INFO: Record<string, string> = {
  read: "板を読めます", post: "連絡・出来事・途中経過を書けます", ask: "質問を書けます", claim: "仕事を取って進められます",
  dispatch: "仕事を配れます（その仕事は指示として扱われます）", gate: "関門・マージの出来事を書けます（完了を決められます）", skills: "スキルの台帳に書けます",
};
export const ROLE_ORDER = ["read", "post", "ask", "claim", "dispatch", "gate", "skills"] as const;
export const PRIVILEGED_ROLES = ["dispatch", "gate", "skills"];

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
export const useBoardThreads = (filter: ThreadFilter) => useQuery({ queryKey: [...KEY, "threads", filter], queryFn: () => api<BoardThreads>(`/board/view/threads?filter=${filter}`), ...poll });
export const useBoardThread = (key: string | null) => useQuery({ queryKey: [...KEY, "thread", key], enabled: !!key, queryFn: () => api<BoardThread>(`/board/view/thread?key=${encodeURIComponent(key ?? "")}`), ...poll });

export function useBoardActions() {
  const qc = useQueryClient();
  const done = () => qc.invalidateQueries({ queryKey: KEY });
  return {
    answer: useMutation({ mutationFn: (v: { thread: string; text: string }) => api<{ id: number }>("/board/view/answer", { method: "POST", json: v }), onSuccess: done }),
    close: useMutation({ mutationFn: (v: { uid: string; to: "canceled" | "completed" }) => api<{ state: string }>(`/board/view/tasks/${v.uid}/close`, { method: "POST", json: { to: v.to } }), onSuccess: done }),
    machine: useMutation({ mutationFn: (v: { name: string; roles: string[] }) => api<{ name: string; roles: string[]; trust: string }>(`/board/machines/${encodeURIComponent(v.name)}`, { method: "PUT", json: { roles: v.roles } }), onSuccess: done }),
    extend: useMutation({ mutationFn: (v: { uid: string; minutes: number }) => api<{ ok: boolean }>(`/board/view/tasks/${v.uid}/extend`, { method: "POST", json: { minutes: v.minutes } }), onSuccess: done }),
  };
}
