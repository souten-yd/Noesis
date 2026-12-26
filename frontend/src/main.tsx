import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import "./styles/index.css";
import "./styles/lux.css";
import "./styles/lux-noesis.css";
import "./styles/study.css";
import "./stores";
import { installFreshBuild } from "./lib/freshBuild";

// 常駐を更新したあとも、開いたままの画面が古いまま壊れないように（読み込みの失敗・戻ってきたときの新しい版）
installFreshBuild();

// ホーム画面に追加したアプリ（iPhone の standalone を含む）では、縮まない 100vh を殻の高さにする
const standalone = (window.navigator as unknown as { standalone?: boolean }).standalone === true || window.matchMedia("(display-mode: standalone)").matches;
if (standalone) document.documentElement.classList.add("pwa-standalone");

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 5000, retry: 1, refetchOnWindowFocus: false } },
});

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      {/* 画面を移るとき、次の画面の部品を読み終わるまで今の画面を出したままにする（白い間を作らない） */}
      <BrowserRouter future={{ v7_startTransition: true }}>
        <ErrorBoundary>
          <App />
        </ErrorBoundary>
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
);
