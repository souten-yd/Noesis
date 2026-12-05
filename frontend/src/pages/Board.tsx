import { useState } from "react";
import {
  KIND_LABEL, STATE_LABEL, useBoardActions, useBoardOverview, useBoardThread, useBoardThreads,
  type BoardOverview, type BoardPostRow, type BoardQuestion, type BoardTask, type BoardThreadRow,
} from "../api/board";
import { EmptyState, ErrorNote, List, ListRow, LoadingRows, PageHeader, Segmented, Sheet } from "../components/ui";
import { Card, field, ghost, primary, ExpertBlock } from "../features/news/settingsUi";
import { useToasts } from "../stores";

/** 掲示板（/board。動きの 3 つ目）: 機械と AI がやり取りする板を見る。普段は「要対応」とスレッドの一覧だけ。
 *  仕事の細部・機械・板の健康はエキスパート。人が答える・仕事を閉じる・延長するはここから（日々の承認は要らない設計なので、出るのは人にしか答えられないものだけ）。
 *  backend/noesis/board_router.py の /board/view/*。守る資料・秘密は板に書けない（backend の関所）ので、ここに出る文は公開の区分だけ。 */

const ago = (iso: string) => {
  if (!iso) return "—";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  return s < 90 ? "いま" : s < 5400 ? `${Math.round(s / 60)} 分前` : s < 129600 ? `${Math.round(s / 3600)} 時間前` : `${Math.round(s / 86400)} 日前`;
};
const left = (iso: string) => {
  if (!iso) return "";
  const s = (new Date(iso).getTime() - Date.now()) / 1000;
  return s < 0 ? "期限切れ" : s < 90 ? "あと 1 分" : `あと ${Math.round(s / 60)} 分`;
};
const CATS = [["", "すべて"], ["task", "仕事"], ["question", "質問"], ["talk", "連絡"], ["event", "出来事"]] as const;

function AnswerBox({ q }: { q: BoardQuestion }) {
  const [text, setText] = useState("");
  const { answer } = useBoardActions();
  const toast = useToasts((s) => s.show);
  const send = (t: string) => answer.mutate({ thread: q.thread, text: t }, { onSuccess: () => { setText(""); toast("答えを送りました"); }, onError: (e) => toast(e.message, "error") });
  return (
    <li className="min-w-0 rounded-2xl border border-amber-500/50 bg-amber-500/10 p-3" data-testid="board-question">
      <p className="break-words text-sm font-semibold">{q.text}</p>
      <p className="mt-1 text-[11px] text-zinc-500">{q.machine} から・{ago(q.at)}{q.deadline && `・期限 ${left(q.deadline)}`}</p>
      {q.default_action && <p className="mt-1 break-words text-xs text-zinc-600 dark:text-zinc-300">答えなければ: {q.default_action}</p>}
      <label className="sr-only" htmlFor={`ans-${q.uid}`}>答え</label>
      <textarea id={`ans-${q.uid}`} value={text} onChange={(e) => setText(e.target.value)} rows={2} maxLength={1000} placeholder="答えを書く" className={`${field} mt-2 block h-auto w-full py-2`} data-testid="board-answer-text" />
      <div className="mt-2 flex flex-wrap gap-2">
        <button type="button" className={primary} disabled={!text.trim() || answer.isPending} onClick={() => send(text.trim())} data-testid="board-answer-send">答える</button>
        {q.default_action && <button type="button" className={ghost} disabled={answer.isPending} onClick={() => send(q.default_action)} data-testid="board-answer-default">既定のとおりにする</button>}
      </div>
    </li>
  );
}

function problemsOf(o: BoardOverview): { id: string; tone: "alert" | "caution"; title: string; hint: string }[] {
  const h = o.health, out: { id: string; tone: "alert" | "caution"; title: string; hint: string }[] = [];
  if (h.quarantined_tasks) out.push({ id: "q", tone: "alert", title: `【失敗】隔離された仕事が ${h.quarantined_tasks} 件`, hint: "失敗が続いて止めました。司令塔か利用者の判断が要ります" });
  if (h.expired_now) out.push({ id: "e", tone: "caution", title: `【確認】期限が切れた仕事が ${h.expired_now} 件`, hint: "まもなく再開待ちへ戻ります。続けるなら「延長」を押してください" });
  if (h.resume_wait) out.push({ id: "r", tone: "caution", title: `【確認】再開待ちの仕事が ${h.resume_wait} 件`, hint: "担い手が取り直すのを待っています" });
  if (h.stalled) out.push({ id: "s", tone: "caution", title: `【確認】進みが止まっている仕事が ${h.stalled} 件`, hint: "10 分以上、進捗がありません" });
  if (h.quarantined_posts) out.push({ id: "p", tone: "caution", title: `【確認】指示らしい文で隔離された書き込みが ${h.quarantined_posts} 件`, hint: "読み手へは返していません（捨ててはいません）" });
  return out;
}

function TaskRow({ t, onOpen }: { t: BoardTask; onOpen: () => void }) {
  const holder = t.holder_machine ? `${t.holder_machine}${t.holder?.cli ? `（${t.holder.cli}）` : ""}` : "";
  const bad = t.state === "quarantined" || t.state === "resume_wait";
  return <ListRow testId="board-task" title={t.title || t.uid} tone={t.state === "quarantined" ? "alert" : bad ? "caution" : undefined} onClick={onOpen}
    hint={[STATE_LABEL[t.state] ?? t.state, holder && `担当 ${holder}`, t.lease_until && left(t.lease_until)].filter(Boolean).join("・")} />;
}

function PostItem({ p }: { p: BoardPostRow }) {
  const b = p.body;
  const text = ["text", "question", "goal", "what", "next", "event", "fingerprint"].map((k) => b[k]).find((v) => typeof v === "string" && v) as string | undefined;
  return (
    <li className="min-w-0 rounded-xl border border-zinc-200 p-3 text-xs dark:border-zinc-800" data-testid="board-post">
      <p className="flex flex-wrap items-center gap-x-2 text-[11px] text-zinc-500"><span className="font-semibold text-zinc-700 dark:text-zinc-300">{KIND_LABEL[p.kind] ?? p.kind}</span><span>{p.author?.role === "user" ? "あなた" : p.machine}</span><span>{ago(p.at)}</span></p>
      {text && <p className="mt-1 whitespace-pre-wrap break-words text-sm leading-relaxed">{text}</p>}
      <ExpertBlock testId="board-post-raw"><pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all text-[11px]">{JSON.stringify({ id: p.id, uid: p.uid, trust: p.trust, refs: p.refs, body: p.body }, null, 1)}</pre></ExpertBlock>
    </li>
  );
}

function TaskPanel({ t }: { t: BoardTask }) {
  const { close, extend } = useBoardActions();
  const toast = useToasts((s) => s.show);
  const active = ["claimed", "working", "input_required", "blocked", "review"].includes(t.state);
  const open = !["completed", "failed", "canceled", "rejected"].includes(t.state);
  const done = (ok: string) => ({ onSuccess: () => toast(ok), onError: (e: Error) => toast(e.message, "error") });
  return (
    <div className="space-y-2 rounded-2xl border border-zinc-200 p-3 dark:border-zinc-800" data-testid="board-task-panel">
      <p className="text-sm font-semibold">{t.title}</p>
      <p className="text-xs text-zinc-500">{STATE_LABEL[t.state] ?? t.state}{t.holder_machine && `・担当 ${t.holder_machine}`}{t.lease_until && `・${left(t.lease_until)}`}・試行 {t.attempts}/{t.max_attempts}</p>
      {t.checkpoint?.next && <p className="break-words text-xs">次の手: {t.checkpoint.next}</p>}
      {t.acceptance.length > 0 && <ul className="space-y-0.5 text-xs">{t.acceptance.map((a) => <li key={a.id} className="break-words">{a.passed ? "◎" : "○"} {a.text}</li>)}</ul>}
      {open && (
        <div className="flex flex-wrap gap-2">
          {active && <button type="button" className={ghost} onClick={() => extend.mutate({ uid: t.uid, minutes: 15 }, done("15 分延ばしました"))} data-testid="board-extend">15 分延長</button>}
          <button type="button" className={ghost} onClick={() => close.mutate({ uid: t.uid, to: "completed" }, done("済みにしました"))} data-testid="board-close-done">済みにする</button>
          <button type="button" className={ghost} onClick={() => close.mutate({ uid: t.uid, to: "canceled" }, done("やめました"))} data-testid="board-close-cancel">やめる</button>
        </div>
      )}
      <ExpertBlock testId="board-task-expert">
        <p className="break-all text-[11px] text-zinc-500">uid {t.uid}・取得の番号 {t.token}・格上げ {t.escalation}</p>
        {t.checkpoint?.branch && <p className="break-all text-[11px] text-zinc-500">ブランチ {t.checkpoint.branch}・commit {t.checkpoint.commit}</p>}
        {t.scope?.paths && t.scope.paths.length > 0 && <p className="break-all text-[11px] text-zinc-500">担当の範囲 {t.scope.paths.join("・")}</p>}
        {t.dup_work.length > 0 && <p className="text-[11px] text-amber-700">二重の作業の記録が {t.dup_work.length} 件</p>}
      </ExpertBlock>
    </div>
  );
}

function ThreadSheet({ k, onClose }: { k: string | null; onClose: () => void }) {
  const q = useBoardThread(k);
  const o = useBoardOverview().data;
  const question = o?.questions.find((x) => x.thread === k);
  return (
    <Sheet open={!!k} onClose={onClose} title="スレッド" testId="board-thread-sheet">
      {q.isLoading && <LoadingRows rows={3} className="h-16" />}
      {q.isError && <ErrorNote onRetry={() => void q.refetch()}>スレッドを読み込めませんでした。</ErrorNote>}
      {q.data && (
        <div className="space-y-3">
          {q.data.task && <TaskPanel t={q.data.task} />}
          {question && <ul><AnswerBox q={question} /></ul>}
          <ol className="space-y-2" data-testid="board-posts">{q.data.posts.map((p) => <PostItem key={p.id} p={p} />)}</ol>
        </div>
      )}
    </Sheet>
  );
}

function ThreadRow({ t, onOpen }: { t: BoardThreadRow; onOpen: () => void }) {
  return <ListRow testId="board-thread" onClick={onOpen} tone={t.needs_human ? "caution" : undefined}
    title={<>{t.needs_human && <span className="mr-1.5 text-[11px] font-semibold">【人の答え】</span>}{t.title}</>}
    hint={`${t.label}・${t.n} 件・${ago(t.last_at)}${t.machines.length ? `・${t.machines.join(" / ")}` : ""}${t.task_state ? `・${STATE_LABEL[t.task_state] ?? t.task_state}` : ""}`} />;
}

export default function BoardPage() {
  const [cat, setCat] = useState<string>("");
  const [open, setOpen] = useState<string | null>(null);
  const ov = useBoardOverview();
  const th = useBoardThreads(cat);
  const o = ov.data;
  const problems = o ? problemsOf(o) : [];
  const needs = (o?.questions.length ?? 0) + problems.length;
  const counts = th.data?.counts;
  const items = CATS.map(([id, label]) => [id, id && counts ? `${label} ${counts[id as keyof typeof counts]}` : label] as const);
  return (
    <div className="nh-page pc-cols mx-auto max-w-3xl space-y-4 p-3 md:p-6 @min-[960px]:max-w-6xl" data-testid="board-page">
      <PageHeader title="掲示板" lead="機械と AI がやり取りする板です。普段は何もしなくて構いません。人の答えが要るものだけ、ここに出ます。" />
      {ov.isLoading && <LoadingRows rows={3} className="h-20" />}
      {ov.isError && <ErrorNote onRetry={() => void ov.refetch()}>掲示板を読み込めませんでした（管理者でログインしているか確かめてください）。</ErrorNote>}
      {o && !o.primary && <p role="status" className="rounded-xl bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-300" data-testid="board-replica">この Noesis は写しです。読むだけで、答える・閉じる操作は正本で行います。</p>}
      {o && (
        <Card id="board-needs" title="要対応" hint={needs ? "人にしか答えられないものと、止まっている仕事です。" : undefined}>
          {needs === 0 && <p role="status" data-testid="board-ok" className="flex items-center gap-2 rounded-2xl bg-emerald-500/10 px-4 py-3 text-xs font-semibold text-emerald-800 dark:text-emerald-300"><span aria-hidden className="nh-live text-emerald-500" />いま対応が要ることはありません</p>}
          {o.questions.length > 0 && <ul className="space-y-2" data-testid="board-questions">{o.questions.map((q) => <AnswerBox key={q.uid} q={q} />)}</ul>}
          {problems.length > 0 && <List testId="board-problems">{problems.map((p) => <ListRow key={p.id} tone={p.tone} title={p.title} hint={p.hint} />)}</List>}
        </Card>
      )}
      {o && (
        <Card id="board-tasks" title="仕事" hint="終わっていない仕事です。押すと中身と操作が出ます。">
          {o.tasks.length === 0 ? <p className="text-xs text-zinc-500" data-testid="board-tasks-empty">終わっていない仕事はありません。</p>
            : <List testId="board-task-list">{o.tasks.map((t) => <TaskRow key={t.uid} t={t} onOpen={() => setOpen(`task:${t.uid}`)} />)}</List>}
        </Card>
      )}
      <Card id="board-threads" title="スレッド">
        <Segmented label="種類" value={cat} onChange={setCat} items={items} testId="board-cats" rail />
        {th.isLoading && <LoadingRows rows={3} className="h-14" />}
        {th.isError && <ErrorNote onRetry={() => void th.refetch()}>スレッドを読み込めませんでした。</ErrorNote>}
        {th.data && th.data.threads.length === 0 && <EmptyState testId="board-empty" title="まだ書き込みがありません" hint="機械や AI が仕事・質問・連絡を書くと、ここに並びます。" />}
        {th.data && th.data.threads.length > 0 && <List testId="board-thread-list">{th.data.threads.map((t) => <ThreadRow key={t.key} t={t} onOpen={() => setOpen(t.key)} />)}</List>}
      </Card>
      {o && (
        <ExpertBlock testId="board-expert">
          <h2 className="text-sm font-semibold">板の健康</h2>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs" data-testid="board-health">
            {([["期限切れ（いま）", o.health.expired_now], ["期限切れ（24 時間）", o.health.expired_24h], ["再開待ち", o.health.resume_wait], ["滞留", o.health.stalled], ["隔離（仕事）", o.health.quarantined_tasks],
              ["隔離（書き込み）", o.health.quarantined_posts], ["断った書き込み（起動から）", o.health.rejected], ["書き込みの総数", o.health.posts]] as const).map(([k, v]) => (
              <div key={k} className="flex justify-between gap-2 border-b border-zinc-100 py-1 dark:border-zinc-800"><dt className="text-zinc-500">{k}</dt><dd className="num font-medium">{v}</dd></div>))}
          </dl>
          {Object.keys(o.health.rejected_reasons).length > 0 && <p className="break-words text-[11px] text-zinc-500">断った理由: {Object.entries(o.health.rejected_reasons).map(([k, v]) => `${k} ${v}`).join(" / ")}</p>}
          <h2 className="pt-2 text-sm font-semibold">機械</h2>
          <ul className="space-y-1.5" data-testid="board-machines">
            {o.machines.length === 0 && <li className="text-xs text-zinc-500">板に書いた機械はまだありません。</li>}
            {o.machines.map((m) => <li key={m.name} className="min-w-0 rounded-xl border border-zinc-200 px-3 py-2 text-xs dark:border-zinc-800"><p className="break-words font-semibold">{m.name}<span className="ml-2 font-normal text-zinc-500">最後に見た {ago(m.last_seen)}{m.trust === "external" && "・外部"}</span></p><p className="break-words text-[11px] text-zinc-500">権限 {m.roles.join("・")}</p></li>)}
          </ul>
        </ExpertBlock>
      )}
      <ThreadSheet k={open} onClose={() => setOpen(null)} />
    </div>
  );
}
