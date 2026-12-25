import { lazy, useEffect } from "react";
import { Navigate, Route, Routes, useParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { AUTH_KEY, useAuthStatus } from "./api/auth";
import { setUnauthorizedHandler } from "./api/client";
import { ErrorNote, Toasts } from "./components/ui";
import { AppLayout } from "./layouts/AppLayout";
import { LoginPage, SetupPage } from "./pages/Auth";
import NewsPage from "./pages/News";
// 最初の画面（今週）と殻だけを入口の束に入れ、ほかの画面は開くときに読む（先読みは routes.ts。画面を足したら routes.ts の表にも足す）。
// 機能マップ（backend/noesis/feature_map.py）がこの並びから「画面 → ファイル」を読むので、1 行 1 画面の形を崩さない。
const PartsPage = lazy(() => import("./pages/Parts"));
const SkillsPage = lazy(() => import("./pages/Skills"));
const AnalyticsPage = lazy(() => import("./pages/Analytics"));
const FindPage = lazy(() => import("./pages/Find"));
const KnowledgeMapPage = lazy(() => import("./pages/KnowledgeMap"));
const EntitiesPage = lazy(() => import("./pages/Entities"));
const MocIndexPage = lazy(() => import("./pages/Moc").then((m) => ({ default: m.MocIndexPage })));
const MocPage = lazy(() => import("./pages/Moc").then((m) => ({ default: m.MocPage })));
const EventsPage = lazy(() => import("./pages/Events"));
const WatchPage = lazy(() => import("./pages/Watch"));
const BoardPage = lazy(() => import("./pages/Board"));
const NewsSourcesPage = lazy(() => import("./pages/NewsSources"));
const SettingsPage = lazy(() => import("./pages/Settings"));
const SettingsItemPage = lazy(() => import("./pages/SettingsItem"));
const DiagnosticsPage = lazy(() => import("./pages/Diagnostics"));
const PitfallsPage = lazy(() => import("./pages/Pitfalls"));

/** /things/:id は /entities/:id の別名（画面の名前を Things にしたので、そう打っても開く）。 */
function ThingRedirect() {
  return <Navigate to={`/entities/${useParams().id ?? ""}`} replace />;
}

/** 状態（管理者がいるか・ログイン中か）で、最初の管理者を作る画面・ログイン・本体を切り替える。 */
export default function App() {
  const qc = useQueryClient();
  const status = useAuthStatus();
  useEffect(() => {
    setUnauthorizedHandler(() => { void qc.invalidateQueries({ queryKey: AUTH_KEY }); });
  }, [qc]);
  useEffect(() => {
    const shell = status.data?.authenticated === true;
    document.documentElement.classList.toggle("nh-shell", shell);
    return () => document.documentElement.classList.remove("nh-shell");
  }, [status.data?.authenticated]);

  let body;
  if (status.isLoading) body = <div className="grid h-full place-items-center text-sm text-zinc-500" role="status"><span className="inline-flex items-center gap-2"><span className="nh-live text-accent-500" />読み込み中…</span></div>;
  else if (status.isError || !status.data) body = (
    <div className="mx-auto max-w-md p-6"><ErrorNote onRetry={() => void status.refetch()}>Noesisにつながりません。</ErrorNote></div>
  );
  else if (status.data.setup_needed) body = <SetupPage />;
  else if (!status.data.authenticated) body = <LoginPage />;
  else body = (
    <Routes>
      <Route element={<AppLayout username={status.data.username ?? ""} />}>
        <Route path="/" element={<NewsPage />} />
        <Route path="/find" element={<FindPage />} />
        <Route path="/analytics" element={<AnalyticsPage />} />
        {/* 一覧と 1 件は同じ部品（PC は 2 列で両方出す。一覧の絞り込みを 1 件を開いても残すため、部品を替えない） */}
        <Route path="/events" element={<EventsPage />} />
        <Route path="/events/:id" element={<EventsPage />} />
        <Route path="/watch" element={<WatchPage />} />
        <Route path="/board" element={<BoardPage />} />
        <Route path="/entities" element={<EntitiesPage />} />
        <Route path="/entities/:id" element={<EntitiesPage />} />
        <Route path="/map" element={<KnowledgeMapPage />} />
        <Route path="/moc" element={<MocIndexPage />} />
        <Route path="/moc/:kind/:id" element={<MocPage />} />
        <Route path="/things" element={<Navigate to="/entities" replace />} />
        <Route path="/things/:id" element={<ThingRedirect />} />
        <Route path="/sources" element={<NewsSourcesPage />} />
        <Route path="/diagnostics" element={<DiagnosticsPage />} />
        <Route path="/pitfalls" element={<PitfallsPage />} />
        <Route path="/parts" element={<PartsPage />} />
        <Route path="/skills" element={<SkillsPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/settings/:item" element={<SettingsItemPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
  return <>{body}<Toasts /></>;
}
