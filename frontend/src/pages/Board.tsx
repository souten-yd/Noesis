import { useState } from "react";
import {
  PRIVILEGED_ROLES, ROLE_INFO, ROLE_ORDER, STATE_LABEL, useBoardActions, useBoardOverview, useBoardThread, useBoardThreads,
  type BoardMachine, type BoardOpenQuestion, type BoardOverview, type BoardPostRow, type BoardTask, type BoardThread, type BoardThreadRow, type ThreadFilter, type ThreadStatus,
} from "../api/board";
import { SPLIT } from "../layouts/SplitView";
import { useMediaQuery } from "../layouts/useShellHooks";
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
const FILTERS: readonly (readonly [ThreadFilter, string])[] = [["", "すべて"], ["active", "進行中"], ["done", "終わった"], ["stumble", "つまずきあり"]];

function AnswerBox({ q }: { q: BoardOpenQuestion }) {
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

const STATUS_TONE: Record<ThreadStatus, string> = {
  active: "bg-accent-600/10 text-accent-700 dark:text-accent-300", gate: "bg-amber-500/15 text-amber-800 dark:text-amber-300", merged: "bg-emerald-600/15 text-emerald-800 dark:text-emerald-300",
  failed: "bg-red-500/15 text-red-700 dark:text-red-300", done: "bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300",
};
const AVATARS = ["bg-sky-600", "bg-violet-600", "bg-teal-600", "bg-rose-600", "bg-orange-600", "bg-indigo-600"];
const avatarOf = (who: string) => AVATARS[[...who].reduce((a, c) => a + c.charCodeAt(0), 0) % AVATARS.length];
const TONE_BAR: Record<string, string> = { good: "border-l-emerald-500", bad: "border-l-red-500", ask: "border-l-amber-500", neutral: "border-l-zinc-300 dark:border-l-zinc-600" };
const clock = (iso: string) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? "" : `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`; };

function StatusChip({ status, label }: { status: ThreadStatus; label: string }) {
  return <span className={`shrink-0 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-semibold ${STATUS_TONE[status]}`} data-testid="board-status">{label}</span>;
}

/** 会話の 1 行。話し手（機械・役割・あなた）・人の言葉の要約・時刻。JSON はエキスパートだけ。 */
function ChatLine({ p }: { p: BoardPostRow }) {
  const s = p.said, mine = s.who_kind === "human";
  return (
    <li className={`flex min-w-0 gap-2 ${mine ? "flex-row-reverse" : ""}`} data-testid="board-post" data-tone={s.tone}>
      <span aria-hidden className={`mt-0.5 grid h-8 w-8 shrink-0 place-items-center rounded-full text-xs font-semibold text-white ${mine ? "bg-accent-600" : s.who_kind === "system" ? "bg-zinc-500" : avatarOf(s.who)}`}>{[...s.who][0]}</span>
      <div className={`min-w-0 max-w-[85%] ${mine ? "text-right" : ""}`}>
        <p className="flex flex-wrap items-baseline gap-x-2 text-[11px] text-zinc-500" style={mine ? { justifyContent: "flex-end" } : undefined}>
          <span className="font-semibold text-zinc-700 dark:text-zinc-300" data-testid="board-who">{s.who}</span>{s.role && <span>{s.role}</span>}<time dateTime={s.at} title={s.at}>{clock(s.at)}</time>
        </p>
        <p className={`mt-0.5 inline-block max-w-full whitespace-pre-wrap break-words rounded-2xl border-l-4 bg-zinc-100 px-3 py-2 text-left text-sm leading-relaxed dark:bg-zinc-800/70 ${TONE_BAR[s.tone]}`}>{s.text}</p>
        <ExpertBlock testId="board-post-raw"><pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all text-left text-[11px]">{JSON.stringify({ id: p.id, uid: p.uid, kind: p.kind, trust: p.trust, refs: p.refs, body: p.body }, null, 1)}</pre></ExpertBlock>
      </div>
    </li>
  );
}

/** 時刻順の会話。畳む記録（スキルの使用・環境・費用・延長）は連続をまとめて 1 行にし、押すと開く。 */
function Chat({ posts }: { posts: BoardPostRow[] }) {
  const [open, setOpen] = useState<Set<number>>(new Set());
  const items: ({ one: BoardPostRow } | { many: BoardPostRow[] })[] = [];
  for (const p of posts) {
    const last = items[items.length - 1];
    if (!p.said.fold) items.push({ one: p });
    else if (last && "many" in last) last.many.push(p);
    else items.push({ many: [p] });
  }
  return (
    <ol className="space-y-3" data-testid="board-posts">
      {items.map((it) => {
        if ("one" in it) return <ChatLine key={it.one.id} p={it.one} />;
        const id = it.many[0].id;
        return open.has(id)
          ? it.many.map((p) => <ChatLine key={p.id} p={p} />)
          : <li key={id}><button type="button" className="nh-press min-h-11 rounded-full border border-dashed border-zinc-300 px-3 text-xs text-zinc-500 dark:border-zinc-700" data-testid="board-folded" onClick={() => setOpen(new Set(open).add(id))}>畳んだ記録 {it.many.length} 件を開く</button></li>;
      })}
    </ol>
  );
}

/** 機械の権限の切り替え（管理者・正本だけ）。押すと変更の確認（何ができるようになるか）が出て、「変更する」で PUT /board/machines/{name}。
 *  外部の機械へ dispatch・gate・skills は付けられない（押せない印と理由を出す。API も 422 で断る）。変更は板に「機械の記録（権限の変更）」として残る。 */
function MachineRow({ m, canEdit }: { m: BoardMachine; canEdit: boolean }) {
  const { machine } = useBoardActions();
  const toast = useToasts((s) => s.show);
  const [pending, setPending] = useState<string[] | null>(null);
  const external = m.trust === "external";
  const next = pending ?? m.roles;
  const added = next.filter((r) => !m.roles.includes(r)), removed = m.roles.filter((r) => !next.includes(r));
  const toggle = (r: string) => setPending(next.includes(r) ? next.filter((x) => x !== r) : [...next, r]);
  return (
    <li className="min-w-0 rounded-xl border border-zinc-200 px-3 py-2 text-xs dark:border-zinc-800" data-testid="board-machine">
      <p className="break-words font-semibold">{m.name}<span className="ml-2 font-normal text-zinc-500">最後に見た {ago(m.last_seen)}{external && "・外部"}</span></p>
      <div role="group" aria-label={`${m.name} の権限`} className="mt-1.5 flex flex-wrap gap-1.5">
        {ROLE_ORDER.map((r) => {
          const on = next.includes(r), blocked = external && PRIVILEGED_ROLES.includes(r) && !on;
          return <button key={r} type="button" aria-pressed={on} disabled={!canEdit || blocked || machine.isPending} data-testid={`board-role-${m.name}-${r}`} onClick={() => toggle(r)}
            className={`nh-press min-h-11 rounded-full border px-3 text-xs disabled:opacity-50 ${on ? "border-accent-600 bg-accent-600/10 font-semibold text-accent-700 dark:text-accent-300" : "border-zinc-300 text-zinc-600 dark:border-zinc-700 dark:text-zinc-300"}`}>{on ? "◎ " : "○ "}{r}</button>;
        })}
      </div>
      {external && <p className="mt-1 text-[11px] text-zinc-500" data-testid="board-external-note">外部の機械には dispatch・gate・skills を付けられません（仕事を配る・完了を決める・スキルを書くのは内部の機械だけです）。</p>}
      {pending && (added.length > 0 || removed.length > 0) && (
        <div className="mt-2 space-y-1 rounded-xl bg-amber-500/10 p-3" data-testid="board-role-confirm">
          <p className="text-xs font-semibold">{m.name} の権限を変えます</p>
          <ul className="space-y-0.5">
            {added.map((r) => <li key={r} className="break-words">付ける: <b>{r}</b> ＝ {ROLE_INFO[r]}</li>)}
            {removed.map((r) => <li key={r} className="break-words">外す: <b>{r}</b> ＝ {ROLE_INFO[r]}（できなくなります）</li>)}
          </ul>
          <div className="flex flex-wrap gap-2 pt-1">
            <button type="button" className={primary} disabled={machine.isPending} data-testid="board-role-apply"
              onClick={() => machine.mutate({ name: m.name, roles: next }, { onSuccess: () => { setPending(null); toast("権限を変えました"); }, onError: (e) => toast(e.message, "error") })}>変更する</button>
            <button type="button" className={ghost} onClick={() => setPending(null)} data-testid="board-role-cancel">やめる</button>
          </div>
        </div>
      )}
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

/** 1 つの開発の会話（スマホではシート・PC の広い画面では右の欄に置く）。 */
function Conversation({ d, title }: { d: BoardThread; title?: string }) {
  return (
    <div className="space-y-3" data-testid="board-conversation">
      <div className="flex flex-wrap items-center gap-2">
        {title && <p className="min-w-0 break-words text-sm font-semibold">{title}</p>}
        <StatusChip status={d.status} label={d.status_label} />
      </div>
      {d.task && <TaskPanel t={d.task} />}
      {d.open_questions.length > 0 && <ul className="space-y-2">{d.open_questions.map((q) => <AnswerBox key={q.uid} q={q} />)}</ul>}
      <Chat posts={d.posts} />
    </div>
  );
}

function ThreadBody({ k, title }: { k: string; title?: string }) {
  const q = useBoardThread(k);
  return (
    <>
      {q.isLoading && <LoadingRows rows={3} className="h-16" />}
      {q.isError && <ErrorNote onRetry={() => void q.refetch()}>スレッドを読み込めませんでした。</ErrorNote>}
      {q.data && <Conversation d={q.data} title={title} />}
    </>
  );
}

function ThreadSheet({ k, title, onClose }: { k: string | null; title?: string; onClose: () => void }) {
  return (
    <Sheet open={!!k} onClose={onClose} title="会話" testId="board-thread-sheet">
      {k && <ThreadBody k={k} title={title} />}
    </Sheet>
  );
}

/** 開発ごとの 1 行: 題・状態・最後の発言の要約・件数・時刻。 */
function ThreadRow({ t, onOpen, selected }: { t: BoardThreadRow; onOpen: () => void; selected: boolean }) {
  return (
    <button type="button" onClick={onOpen} aria-current={selected || undefined} data-testid="board-thread"
      className={`nh-row nh-press flex min-h-[64px] w-full items-start gap-3 py-2.5 pl-4 pr-3.5 text-left hover:bg-zinc-50 dark:hover:bg-zinc-800/60 ${selected ? "bg-zinc-50 dark:bg-zinc-800/60" : ""}`}>
      <span className="min-w-0 flex-1">
        <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="min-w-0 break-words text-[15px] font-semibold leading-snug">{t.title}</span>
          <StatusChip status={t.status} label={t.status_label} />
          {t.needs_human && <span className="text-[11px] font-semibold text-amber-700 dark:text-amber-400">人の答え待ち</span>}
          {t.has_stumble && <span className="text-[11px] text-red-600 dark:text-red-400">つまずきあり</span>}
        </span>
        <span className="mt-0.5 block line-clamp-2 break-words text-xs leading-snug text-zinc-500">{t.summary_who}: {t.summary}</span>
        <span className="num mt-0.5 block text-[11px] text-zinc-400">{t.n} 件・{ago(t.last_at)}</span>
      </span>
      <span aria-hidden className="mt-1 shrink-0 text-zinc-300 dark:text-zinc-600">›</span>
    </button>
  );
}

export default function BoardPage() {
  const [filter, setFilter] = useState<ThreadFilter>("");
  const wide = useMediaQuery(SPLIT);
  const [open, setOpen] = useState<string | null>(null);
  const ov = useBoardOverview();
  const th = useBoardThreads(filter);
  const o = ov.data;
  const problems = o ? problemsOf(o) : [];
  const needs = (o?.questions.length ?? 0) + problems.length;
  const fc = th.data?.filter_counts;
  const items = FILTERS.map(([id, label]) => [id, fc ? `${label} ${fc[id]}` : label] as const);
  const openRow = th.data?.threads.find((t) => t.key === open);
  return (
    <div className="nh-page nh-boardpage pc-cols mx-auto max-w-3xl space-y-4 p-3 md:p-6 @min-[960px]:max-w-6xl" data-testid="board-page">
      <PageHeader title="掲示板" lead="機械と AI がやり取りする板です。普段は何もしなくて構いません。人の答えが要るものだけ、ここに出ます。" />
      {ov.isLoading && <LoadingRows rows={3} className="h-20" />}
      {ov.isError && <ErrorNote onRetry={() => void ov.refetch()}>掲示板を読み込めませんでした（管理者でログインしているか確かめてください）。</ErrorNote>}
      {o && !o.primary && <p role="status" className="rounded-xl bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-300" data-testid="board-replica">この Noesis は写しです。読むだけで、答える・閉じる操作は正本で行います。</p>}
      {o && (
        <dl className="nh-statstrip nh-pc-only" data-span aria-hidden data-alert={needs > 0 || undefined}>
          <div><dt>要対応</dt><dd className="num">{needs}</dd></div>
          <div><dt>終わっていない仕事</dt><dd className="num">{o.tasks.length}</dd></div>
          <div><dt>開発ごとの会話</dt><dd className="num">{fc ? fc[""] : "—"}</dd></div>
          <div><dt>書き込みの総数</dt><dd className="num">{o.health.posts.toLocaleString()}</dd></div>
        </dl>
      )}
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
      <div data-span>
        <Card id="board-threads" title="開発ごとの会話" hint="1 つの開発（PR・ブランチ・チーム・仕事）が 1 つのスレッドです。押すと、機械どうしのやり取りを時刻順に読めます。">
          <Segmented label="絞り込み" value={filter} onChange={setFilter} items={items} testId="board-cats" rail />
          {th.isLoading && <LoadingRows rows={3} className="h-14" />}
          {th.isError && <ErrorNote onRetry={() => void th.refetch()}>スレッドを読み込めませんでした。</ErrorNote>}
          {th.data && th.data.threads.length === 0 && <EmptyState testId="board-empty" title={filter ? "あてはまる開発はありません" : "まだ書き込みがありません"} hint="機械や AI が仕事・質問・連絡を書くと、ここに並びます。" />}
          {th.data && th.data.threads.length > 0 && (
            <div className={wide ? "grid grid-cols-[minmax(0,26rem)_minmax(0,1fr)] items-start gap-4" : ""}>
              <List testId="board-thread-list" className={wide ? "max-h-[70vh] overflow-y-auto" : ""}>{th.data.threads.map((t) => <ThreadRow key={t.key} t={t} selected={t.key === open} onOpen={() => setOpen(t.key)} />)}</List>
              {wide && (
                <div className="max-h-[70vh] min-w-0 overflow-y-auto rounded-2xl border border-zinc-200 p-3 dark:border-zinc-800" data-testid="board-pane">
                  {open ? <ThreadBody k={open} title={openRow?.title} /> : <p className="py-8 text-center text-xs text-zinc-500">左の一覧から開発を選ぶと、会話がここに出ます。</p>}
                </div>
              )}
            </div>
          )}
        </Card>
      </div>
      {o && (
        <ExpertBlock testId="board-expert">
          <h2 className="text-sm font-semibold">板の健康</h2>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs" data-testid="board-health">
            {([["期限切れ（いま）", o.health.expired_now], ["期限切れ（24 時間）", o.health.expired_24h], ["再開待ち", o.health.resume_wait], ["滞留", o.health.stalled], ["隔離（仕事）", o.health.quarantined_tasks],
              ["隔離（書き込み）", o.health.quarantined_posts], ["断った書き込み（起動から）", o.health.rejected], ["書き込みの総数", o.health.posts]] as const).map(([k, v]) => (
              <div key={k} className="flex justify-between gap-2 border-b border-zinc-100 py-1 dark:border-zinc-800"><dt className="text-zinc-500">{k}</dt><dd className="num font-medium">{v}</dd></div>))}
          </dl>
          {Object.keys(o.health.rejected_reasons).length > 0 && <p className="break-words text-[11px] text-zinc-500">断った理由: {Object.entries(o.health.rejected_reasons).map(([k, v]) => `${k} ${v}`).join(" / ")}</p>}
          <h2 className="pt-2 text-sm font-semibold">機械の権限</h2>
          {!o.primary && <p className="text-[11px] text-amber-800 dark:text-amber-300" data-testid="board-machine-readonly">この Noesis は写しなので、権限は正本で変えます。</p>}
          <ul className="space-y-1.5" data-testid="board-machines">
            {o.machines.length === 0 && <li className="text-xs text-zinc-500">板に書いた機械はまだありません。</li>}
            {o.machines.map((m) => <MachineRow key={m.name} m={m} canEdit={o.primary} />)}
          </ul>
        </ExpertBlock>
      )}
      {!wide && <ThreadSheet k={open} title={openRow?.title} onClose={() => setOpen(null)} />}
    </div>
  );
}
