import { useState, type FormEvent } from "react";
import { useAuthStatus, useLogin, useSetup } from "../api/auth";
import { field, primary } from "../features/news/settingsUi";

function Shell({ title, hint, children }: { title: string; hint: string; children: React.ReactNode }) {
  return (
    <main className="nh-auth nh-glow safe-top safe-bottom mx-auto flex min-h-full max-w-sm flex-col justify-center p-6">
      {/* PC だけ: 左に書斎の扉（飾り。読み上げには出さない）。携帯は前のまま */}
      <aside className="nh-auth-side" aria-hidden>
        <p className="nh-auth-mark">Noesis</p>
        <p className="nh-auth-t">集めて、ためて、<br />静かに読む。</p>
        <ul><li>今週の要点を、一面で</li><li>物と出来事を、つながりで</li><li>手元の機械だけで動く書斎</li></ul>
      </aside>
      <div className="nh-page nh-auth-form">
        <p className="text-center text-3xl font-bold tracking-tight" data-testid="brand">Noesis</p>
        <p className="mt-1 text-center text-xs text-zinc-500">集める・ためる・読む</p>
        <div className="mt-6 rounded-3xl border border-zinc-200 bg-white p-5 shadow-sm dark:border-zinc-800 dark:bg-zinc-900">
          <h1 className="text-lg font-semibold">{title}</h1>
          <p className="mt-1 text-xs leading-relaxed text-zinc-500">{hint}</p>
          {children}
        </div>
      </div>
    </main>
  );
}

export function LoginPage() {
  const login = useLogin();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const submit = (e: FormEvent) => { e.preventDefault(); login.mutate({ username, password }); };
  return (
    <Shell title="ログイン" hint="Noesisの管理者のアカウントでログインします。">
      <form onSubmit={submit} className="mt-4 space-y-3">
        <label className="block text-xs text-zinc-500">利用者名
          <input aria-label="利用者名" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} className={`${field} mt-1 w-full`} /></label>
        <label className="block text-xs text-zinc-500">パスワード
          <input aria-label="パスワード" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} className={`${field} mt-1 w-full`} /></label>
        {login.isError && <p role="alert" className="text-xs text-red-600 dark:text-red-400">{login.error instanceof Error ? login.error.message : "ログインできませんでした"}</p>}
        <button type="submit" disabled={login.isPending || !username || !password} className={`${primary} w-full`}>{login.isPending ? "確認中…" : "ログイン"}</button>
      </form>
    </Shell>
  );
}

/** QNAP で一回限りの番号を見るコマンド（データの置き場は root だけが開ける。2026-12-01 利用者の依頼で画面に載せる） */
const SETUP_TOKEN_COMMAND = `D=$(/sbin/getcfg Noesis Data_Dir -f /etc/config/qpkg.conf); echo "$D"
sudo cat "$D/setup-token.txt"`;

/** 利用者が 1 人もいないときだけ出る。ここで作ったアカウントが管理者になる。 */
export function SetupPage() {
  const setup = useSetup();
  const needToken = Boolean(useAuthStatus().data?.setup_token_required);
  const [token, setToken] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const mismatch = again !== "" && again !== password;
  const submit = (e: FormEvent) => { e.preventDefault(); if (!mismatch) setup.mutate(needToken ? { username, password, setup_token: token } : { username, password }); };
  return (
    <Shell title="最初の管理者を作る" hint="はじめての起動です。この画面で作るアカウントが管理者になります（パスワードは 12 文字以上）。">
      <form onSubmit={submit} className="mt-4 space-y-3">
        {needToken && (
          <label className="block text-xs text-zinc-500">一回限りの番号（QNAP の「通知センター」のシステムのログ、またはデータの置き場の setup-token.txt）
            <input aria-label="一回限りの番号" data-testid="setup-token" autoComplete="one-time-code" placeholder="XXXX-XXXX-XXXX" value={token}
              onChange={(e) => setToken(e.target.value.toUpperCase())} className={`${field} mt-1 w-full font-mono`} /></label>
        )}
        {needToken && (
          <div data-testid="setup-token-help" className="text-xs text-zinc-500">
            <p>QNAP に SSH で入り、次を打つと番号が出ます（管理者のパスワードを聞かれます）。</p>
            <pre className="mt-1 select-all whitespace-pre-wrap break-all rounded bg-zinc-100 p-2 font-mono text-[11px] text-zinc-800 dark:bg-zinc-800 dark:text-zinc-200">{SETUP_TOKEN_COMMAND}</pre>
          </div>
        )}
        <label className="block text-xs text-zinc-500">利用者名
          <input aria-label="利用者名" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} className={`${field} mt-1 w-full`} /></label>
        <label className="block text-xs text-zinc-500">パスワード（12 文字以上）
          <input aria-label="パスワード" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} className={`${field} mt-1 w-full`} /></label>
        <label className="block text-xs text-zinc-500">パスワード（もう一度）
          <input aria-label="パスワード（もう一度）" type="password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} className={`${field} mt-1 w-full`} /></label>
        {mismatch && <p role="alert" className="text-xs text-red-600 dark:text-red-400">パスワードが一致しません</p>}
        {setup.isError && <p role="alert" className="text-xs text-red-600 dark:text-red-400">{setup.error instanceof Error ? setup.error.message : "作れませんでした"}</p>}
        <button type="submit" disabled={setup.isPending || (needToken && token.trim().length < 14) || !username || password.length < 12 || mismatch || !again} className={`${primary} w-full`}>{setup.isPending ? "作っています…" : "管理者を作ってはじめる"}</button>
      </form>
    </Shell>
  );
}
