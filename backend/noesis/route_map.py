"""情報の伝達ルートの地図（ルートマップ）。地図の正本はこのファイルのデータ。

目的: 「誰から・どの道で・どこへ・何が」流れるかをデータで持ち、docs/ROUTE-MAP.md の図と表をここから作る。
新しく情報を渡す機能（外への通信・LLM・外部プロセス・新しい API）を作るときは、先にここへルートを書く。
backend/tests/test_route_map.py と route_verify.py が、コードの実際（API を持つファイル・LLM を呼ぶファイル・外への出口・subprocess・認証の無い API）と
突き合わせ、地図に無いルートがあると落ちる。ControlDeck の app/route_map.py（正）と同じ作りで、Noesis の道に合わせた。
根拠: 2026-11-30 利用者「QnapAssistant の統合の段 1。ルートマップ・機能マップ・関所の検査を、アシスタントを足す前に入れる」。

作り直し: `./hub.sh route-map`（docs/ROUTE-MAP.md を書き直す。手で編集しない）。
秘密（鍵の値）はここに書かない。「どこに保存されるか」「誰が読まないか」だけを書く。

状態（status）: `active`（実在する）・`wip`（作成中。別のブランチで作っている道。地図には載せるが、owner の実在・守りの裏付けは見ない。
マージしたら `active` にして、検査を通す）。
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOC = REPO / "docs" / "ROUTE-MAP.md"

CHANNELS = ("api", "llm", "egress", "file", "subprocess", "udp")
CHANNEL_LABELS = {"api": "画面・API", "llm": "LLM の呼び出し", "egress": "外部への通信", "file": "ファイル・保存",
                  "subprocess": "外部プロセス", "udp": "LAN への UDP"}
GUARDS = {
    "auth": "ログイン（session）・API トークンが要る（認証の依存: current_user・read_user・link_user・require_admin）",
    "admin": "管理者のログイン（session）だけ。API トークンは通さない（require_admin）",
    "link_token": "つないだ ControlDeck の連携トークン（scope=link）だけが書ける（link_user）",
    "read_token": "読むだけの API。session か読み取りのトークン（read_user。副作用のある API には付けない）",
    "same_origin": "書き込みは同じオリジンからだけ（CSRF 対策。auth._same_origin）",
    "rate_limit": "総当たりの制限（番号の間違い回数・同じ IP の回数）",
    "ssrf_guard": "出口の検査（名前解決 → 全アドレスを検査 → 検査済みの IP へ接続。内部・メタデータへは出ない。egress の関所）",
    "lan_only": "設定した LAN の機器だけ（egress.lan_client。私的・ループバックは通し、メタデータは通さない。URL は設定の値だけ）",
    "robots": "robots.txt を守る・ロボット確認はすり抜けない",
    "budget": "回数・件数・通信量・時間の上限（1 日・1 分・1 回）",
    "vault": "守る資料（金庫）は LLM へ渡さない（knowledge/guard の入口の検査）",
    "no_secrets": "鍵・トークンの値をログ・画面・応答に出さない（secretbox で暗号化して保存・0600）",
    "path_check": "パスの検証（許した置き場の外へ出さない）",
    "signature": "署名の検査（Ed25519。Release の manifest）",
    "loopback": "同じ機械（127.0.0.1）の中だけ",
    "approval": "利用者の操作・設定（切り替え・番号の確認・指紋の目視）が要る",
}
AREAS = {
    "ui": "利用者・画面・API",
    "link": "ControlDeck とのつなぎ",
    "fetch": "収集（外から取る）",
    "llm": "LLM の呼び出し",
    "update": "更新・外部プロセス",
    "store": "保存・移行・秘密",
    "lan": "LAN・他の Noesis",
}


@dataclass(frozen=True)
class Node:
    id: str
    label: str


@dataclass(frozen=True)
class Route:
    id: str
    src: str
    dst: str
    channel: str
    carries: str
    guards: tuple[str, ...]
    owner: tuple[str, ...]      # このルートを持つファイル（リポジトリからの相対パス）
    area: str
    notes: str = ""
    status: str = "active"      # active | wip（作成中。別のブランチ）
    purposes: tuple[str, ...] = ()   # llm: llm.PURPOSES の値（用途）


def _o(*paths: str) -> tuple[str, ...]:
    return tuple(f"backend/noesis/{p}" for p in paths)


NODES: tuple[Node, ...] = (
    Node("user", "利用者（ブラウザ・iPhone）"),
    Node("frontend", "画面（frontend / React）"),
    Node("backend", "Noesis の API（FastAPI）"),
    Node("news", "ニュース・分析（記事の DB）"),
    Node("knowledge", "知識の分野（公開・金庫）"),
    Node("controldeck", "つないだ ControlDeck"),
    Node("noesis_peer", "別の Noesis（データリンク）"),
    Node("qnap_machine", "QNAP の機械（QnapAssistant の /api/remote）"),
    Node("web", "公開インターネット（RSS・Web・API）"),
    Node("github", "GitHub（Release・API）"),
    Node("wikidata", "Wikidata"),
    Node("llm_core", "LLM の入口（llm.py）"),
    Node("openrouter", "OpenRouter（外部の LLM）"),
    Node("gateway", "ControlDeck の LLM ゲートウェイ（LAN）"),
    Node("secret_store", "鍵の保存（暗号化・0600）"),
    Node("data_files", "データの置き場（SQLite・設定・バックアップ）"),
    Node("installer", "QPKG のインストーラー（ホストの sh）"),
    Node("lan", "LAN の ControlDeck（発見）"),
    Node("cli", "CLI（hub.sh）"),
)

ROUTES: tuple[Route, ...] = (
    # ------------------------------------------------------------ ui
    Route("ui-browser", "user", "frontend", "api", "画面の配信（build した React。/api 以外は index.html）と、ヘルス（health）。ログインの状態の確認（auth/status）", ("path_check",),
          _o("main.py"), "ui", "静的ファイルは resolve() して配る場所の中かを確かめる。health は認証なし・中身を出さない"),
    Route("ui-auth", "frontend", "backend", "api", "最初の管理者・ログイン・ログアウト・API トークンの管理（ControlDeck 用）", ("rate_limit", "no_secrets", "same_origin", "admin"),
          _o("auth_router.py", "auth.py"), "ui", "パスワードはハッシュ。トークンは作ったときに 1 回だけ見せ、保存はハッシュ。最初の管理者は一回限りの番号（data の置き場のファイル）が要る"),
    Route("ui-api-news", "frontend", "news", "api", "ニュース・分析・イベント・Things・知識グラフ・ウォッチ・翻訳の閲覧と操作", ("auth", "same_origin"),
          _o("router.py", "analytics_router.py", "events_router.py", "station_router.py", "entities_router.py", "things_router.py", "kg_router.py", "watch_router.py", "translate_router.py"), "ui",
          "設定の変更・書き込みは admin。トークンは読み取りだけ（auth.current_user）。物 1 件は GET /things/{id}（旧い名前 GET /entities/{id} は同じ関数で、ControlDeck の noesis_view が呼ぶので残す）・カードは GET /things/{id}/card だけ"),
    Route("ui-api-knowledge", "frontend", "knowledge", "api", "知識の分野の検索・文書・分野の管理（金庫は本人のログインか vault のトークンだけ）", ("auth", "same_origin", "vault"),
          _o("knowledge_router.py", "knowledge/intake.py", "knowledge/access.py"), "ui",
          "書き込みは knowledge/intake.py の入口 1 本。金庫は include_vault の明示と権限が要る"),
    Route("ui-api-admin", "frontend", "backend", "api", "診断・更新・データの移行（書き出し・取り込み）・設定・Noesis 同士のつなぎ（追う側の操作）・負荷の要約", ("admin", "same_origin", "path_check"),
          _o("diag_router.py", "update_router.py", "migration_router.py", "backup_router.py", "connectors_router.py", "route_map_api.py", "peer_router.py", "load_router.py", "qnap_router.py"), "ui", "管理者（session）だけ。診断は鍵・URL の秘密を含めない。ルートマップ・機能マップの API（route_map_api.py）もここ"),
    Route("ui-api-retrieval", "frontend", "news", "api", "検索の道具（seeds・evidence・ppr・graph）と記事 1 件を読む（GET /items/{id}）。読むだけ", ("read_token", "budget"),
          _o("retrieval_router.py", "rcache.py"), "ui", "時間（budget_ms）・件数の上限つき。区分は既定で公開だけ。記事 1 件は区分の範囲の外・出来事・宛先つきを 404 にする（区別しない）。本文は max_chars で切る・LLM と外への取得なし"),
    # ------------------------------------------------------------ link
    Route("link-pair", "controldeck", "backend", "api", "つなぐ番号の受け付け（POST /link/pair。認証なし）", ("rate_limit", "approval"),
          _o("link_router.py", "link.py"), "link",
          "番号は 6 桁・10 分・1 回だけ・メモリだけ。同じ番号の間違い 5 回で無効・同じ IP は 10 分に 8 回で 429。管理者が画面で番号を出したときだけ受ける"),
    Route("link-read", "controldeck", "news", "api", "変更の配り（/changes）・検索・調査の読み取り（トークンの範囲だけ。既定は公開）", ("read_token", "auth"),
          _o("link_router.py", "retrieval_router.py", "changes.py"), "link", "金庫は vault スコープのトークンだけ"),
    Route("link-write", "controldeck", "backend", "api", "借りた仕事の返却・生成物の送り込み・知識の分野への書き込み（連携トークン scope=link だけ）", ("link_token", "vault"),
          _o("link_router.py", "knowledge_router.py", "knowledge/intake.py"), "link", "管理の API には入れない。知識への書き込みは intake の入口"),
    Route("link-board", "controldeck", "backend", "api", "分散の掲示板（段 1）: 書き込み（送り箱の束・冪等）・読み取り・仕事の取得（claim・取得の番号＝世代<<32｜回数・期限の延長・手放す・関門の合否）。書くのは正本だけ（写し・切り替え中の新しい取得は 409）", ("link_token", "no_secrets", "approval"),
          _o("board_router.py", "board.py", "board_guard.py", "pitfalls.py"), "link",
          "機械の名前は連携トークンから決める。区分が public でない・分からない書き込みと秘密らしい値は断り、指示らしい文は隔離（読み手へ返さない・捨てない）。完了は gate の権限だけ・板の中の承認の文は無効。心拍は保存しない。表は news DB（複製の対象）。段 2 のつまずきの台帳は stumble の書き込み（生の記録）を指紋で畳んだ整理の層（別の表なし・メモリ・新しい行だけ足す。GET /board/pitfalls は指紋・ファイル・症状で引く・結果は信頼しない資料）"),
    Route("board-view", "user", "backend", "api", "掲示板の画面（管理者）: スレッド・仕事・機械・板の健康を読む／人が質問に答える・仕事を閉じる・期限を延ばす。人の答えが要る質問と期限切れ・隔離は診断の要対応（既存の通知）へ", ("admin", "no_secrets", "approval"),
          _o("board_router.py", "board_view.py", "board_guard.py", "diagnostics.py"), "link",
          "管理者の session だけ（機械の鍵では入れない）。人の答えも秘密らしい値は断る。操作は正本だけ（写しは 409）。機械の最後に見た時刻・断った数はメモリだけ（QNAP の読み書き最小）。通知は新しい経路を作らず診断の要対応に乗せる"),
    Route("link-skills", "controldeck", "backend", "api", "スキルの台帳（段 3）: 版・出どころ・検査の結果・許可・評価の記録を Noesis に置く（変えた分だけの書き込み・rev の比較）。使った記録は板の skill_use を使う（新しい道を作らない）。書くのは正本だけ", ("link_token", "no_secrets", "approval"),
          _o("skills_router.py", "skills.py", "board_guard.py"), "link",
          "台帳へ書くのは skills の権限のある機械だけ（管理者が与える）。秘密らしい値は断る。ダウンロードしたスキルの同じ版の中身は変えられない。スキルの本文・検査の箱・配り・外への通信の許可リストの強制は ControlDeck の手元に残る"),
    Route("link-atlas", "controldeck", "knowledge", "api", "Knowledge Atlas（図書の体系）の読み書き: 分野の木・概念の札・本の一覧・ページの画像（置き場 → 無ければ IIIF から 1 枚）・引かれた文書（需要）・概念との結びと分類の書き戻し。仕事 atlas.p2〜p5 は /jobs/claim・/jobs/complete", ("link_token", "budget", "no_secrets"),
          _o("atlas_router.py", "atlas.py", "atlas_priority.py", "atlas_claims.py", "concept_dict.py"), "link",
          "連携の鍵（scope=link）だけ。session・読み取りのトークンは 403。結びの引用 quote はチャンクの原文にあるものだけ受ける。書き戻しは冪等・版つき。概念の辞書（2026-12-11・計画 §14）: POST /atlas/concepts/bulk〔500 件まで・冪等・QID→題→名寄せの順で結ぶ・新しい概念は公開・AI 可・既存の機密は緩めない・CC BY-SA 4.0 の行だけ〕と GET /atlas/concepts/lookup〔旧字体の寄せ・公開の概念だけ〕。書き込みは writer を通す。優先度の重みは connector ndl_text の設定。ページの画像は connector の礼儀（入・切・予算・直列・間隔）を通る"),
    Route("link-secret", "controldeck", "secret_store", "file", "ControlDeck が封じて渡す鍵（X25519 で封じた形だけが流れる）", ("link_token", "no_secrets"),
          _o("link.py", "secretbox.py"), "link", "受け取った鍵は secretbox に暗号化して保存。応答・ログには出さない"),
    # ------------------------------------------------------------ fetch
    Route("fetch-feeds", "web", "news", "egress", "ニュースの収集（RSS・GitHub・Codeberg・Hacker News・Discourse・Reddit・Sitemap・connector の API・arXiv の RSS と公式 API）", ("ssrf_guard", "robots", "budget"),
          _o("sources.py", "arxiv.py", "connectors.py", "conn_impl.py", "conn_v08.py", "net.py", "polling.py", "priority.py", "politeness.py", "sitemap_discover.py", "service.py"), "fetch",
          "取得は net.get の 1 か所（egress.guarded_client）。https・大きさと時間の上限・リダイレクトは各段を検査。取得先ごとに礼儀（間隔・Crawl-delay・ETag）。有料のソースは入れない"),
    Route("fetch-ndl", "web", "knowledge", "egress", "国立国会図書館の図書の取得（書誌の一括ファイル dl.ndl.go.jp/static/files/dataset・全文 lab.ndl.go.jp/dl/api/book/layouttext・fulltext・ページの画像 dl.ndl.go.jp/api/iiif）", ("ssrf_guard", "budget", "path_check"),
          _o("conn_ndl.py", "ndl_store.py", "connectors.py", "net.py"), "fetch",
          "通信は connectors.Ctx.get（net.get → egress）だけ。直列・3 秒以上あけ・1 日 300 冊・429/5xx は指数で待ち 3 回続いたらその日は止める。専用の User-Agent は Noesis-fetcher/<版>（連絡先なし）。ZIP・XML は信じない（DTD・実体宣言を断る・展開の大きさと件数の上限）。403（This PID is not allowed）は「全文なし」と記録して再試行しない"),
    Route("fetch-bodies", "web", "news", "egress", "記事の本文の取得（1 分・1 日の上限。robots を守る）", ("ssrf_guard", "robots", "budget"),
          _o("bodies.py"), "fetch", "リダイレクト先のホストの robots も見る"),
    Route("fetch-images", "web", "news", "egress", "画像の無い記事の og:image（取り込み済みの Google ニュース経由の記事は、通信なしで解ける古い形式の URL だけ元の記事へ。news.google.com へは接続しない）", ("ssrf_guard", "budget"),
          _o("images.py", "gnews.py"), "fetch", "新しく入った記事だけ・1 回の件数と時間に上限"),
    Route("fetch-probe", "web", "backend", "egress", "利用者が押したときの、任意のサイトの通信確認・RSS の発見・一覧の巡回", ("ssrf_guard", "robots", "approval", "admin"),
          _o("probe.py", "router.py"), "fetch", "ログインが要る・ロボット確認のサイトはすり抜けず理由を言って止まる"),
    Route("fetch-wikidata", "wikidata", "news", "egress", "名寄せの候補の問い合わせ（Wikidata の Action API。読むだけ・認証なし）", ("ssrf_guard", "budget"),
          _o("wikidata.py", "auto_resolve.py"), "fetch", "夜の仕事の回数に上限。通信は net.get"),
    Route("fetch-translate-model", "web", "data_files", "egress", "軽い翻訳（QuickMT）のモデルの取得（初回だけ）", ("ssrf_guard", "budget", "path_check"),
          _o("translate.py"), "fetch", "取得は egress.guarded_client。置き場の中だけへ書く"),
    # ------------------------------------------------------------ llm
    Route("llm-callers", "news", "llm_core", "llm", "下ごしらえ・要約・まとめ・ニュースステーション（分野ごとに 1 回・用途 digest）・知識カード・傾向・イベント・名寄せ・数値の取り出し（用途ごとに 1 日の割り当て）", ("budget", "vault"),
          _o("prep.py", "gist.py", "digest.py", "kg_job.py", "trend.py", "event_llm.py", "station.py", "auto_resolve.py", "numeric.py", "llm_task.py", "analysis.py", "llm.py"), "llm",
          "LLM の呼び出しの入口は llm.complete の 1 つ（用途・回数の台帳・1 分の上限・金庫の検査を通る）。分析用の取り出し（analysis.py。①取り出し・②関係を重く見た取り出し・③全文での判定のすべて）はゲートウェイ専用の llm.analysis_complete（金庫の検査は通る。OpenRouter の台帳には数えず、自分の同時数 parallel で抑える）。呼ぶファイルはここに載せる（route_verify が見る）",
          purposes=("prep", "digest", "gist", "card", "trend", "event", "resolve", "backfill")),
    Route("llm-openrouter", "llm_core", "openrouter", "egress", "OpenRouter の chat completions（記事の題・抜粋・出どころだけ。公開情報）", ("ssrf_guard", "budget", "vault", "no_secrets"),
          _o("llm.py", "llm_models.py"), "llm", "出口は egress.guarded_client。鍵は secretbox から開いてここだけで使う（応答・ログ・例外に出さない）。1 日 800 回・用途ごとの割り当て・1 分 15 回"),
    Route("llm-gateway", "llm_core", "gateway", "egress", "ControlDeck のゲートウェイ（OpenAI 互換。設定の URL・モデル名 gateway:<名前>）", ("lan_only", "budget", "vault", "no_secrets"),
          _o("llm.py", "llm_models.py"), "llm", "出口は egress.lan_client（私的・ループバックは通し、メタデータは通さない。URL は設定の値だけ）。1 分の上限・同時 1 本・つながらないと順番から外す。要求にはすべて X-LLM-Priority: background を付ける。分析用の取り出し（analysis.py）は /status（GET）と /models/<名前>/load（POST）も同じ出口で呼び、1 分の上限・同時 1 本の外で自分の同時数（既定 8）を持つ。前景が来たら新しい塊を送らず譲る"),
    Route("llm-trial", "cli", "llm_core", "llm", "評価の CLI（llm-try・numeric-try）。台帳に数えず・何も書かない", ("vault", "budget", "no_secrets"),
          _o("llm_try.py", "numeric_try.py", "cli.py"), "llm", "入口は llm.trial_complete（金庫の検査・1 プロセス 400 回の上限）。鍵は環境変数 NOESIS_LLM_TRY_KEY だけ"),
    # ------------------------------------------------------------ update
    Route("update-check", "github", "backend", "egress", "新しい Release の確認（GitHub API・1 時間に 1 回〔ETag〕と手動）と、署名つきの取得", ("ssrf_guard", "signature", "budget", "path_check"),
          _o("updater.py", "release_key.py"), "update", "https・github.com と配布のホストだけ・300MB まで・リダイレクトは各段を検査。manifest を Ed25519 で検査してから入れる"),
    Route("update-install", "backend", "installer", "subprocess", "QPKG のインストーラーを新しいセッションの子として流す（入れる・前の版へ戻す）", ("admin", "signature", "path_check", "approval"),
          _o("proc.py", "updater.py", "update_router.py", "autoupdate.py"), "update", "subprocess を使うのは proc.py だけ。起こせる命令は許した 1 つ（台本は固定・入力は引数）。取得物の置き場の外は使わない・お休み中は入れない。自動更新（暇なときだけ・同じ版は 1 回・失敗は戻して保留）も同じ道を通る"),
    Route("update-auto-linux", "github", "backend", "subprocess", "Linux（git の checkout）の自動更新: git fetch --tags → タグへ detach → pip（オフライン）→ npm run build → 切り離した見張りで再起動・health の確認・失敗なら戻す", ("path_check", "approval"),
          _o("proc.py", "autoupdate.py"), "update", "命令は proc.run_allowed の決まった形だけ（git・pip・npm・systemd-run。shell=True なし）。外への取得は git fetch（origin）だけ。手元に変更・作業ブランチ・未 push があれば何もしない"),
    # ------------------------------------------------------------ store
    Route("store-writer", "backend", "data_files", "file", "記事・設定・認証の DB への書き込み（Write Coordinator の単一の書き手）", ("path_check",),
          _o("writer.py", "db.py", "config.py", "filecache.py"), "store", "データの置き場は NOESIS_DATA。まとめ書きの間隔は設定で選ぶ（5 分・15 分・30 分・1 時間〔既定〕・3・6・12・24 時間）と、溜まった件数・量の上限。強制終了では最大その間隔の分が戻る（SIGTERM では必ず書く）。小さな設定ファイルは変わるまでメモリから読む（filecache.py）"),
    Route("store-secrets", "backend", "secret_store", "file", "鍵（OpenRouter・ゲートウェイ・connector・ControlDeck の公開鍵）の保存と読み出し", ("no_secrets",),
          _o("secretbox.py"), "store", "AES-256-GCM・名前を認証付きの追加データに入れる。外へ返すのは「入っているか」だけ"),
    Route("store-ndl-artifacts", "backend", "data_files", "file", "国立国会図書館の原本の置き場（data_dir/artifacts/ndl/<PID>/ の layout.zip・fulltext.zip・ページの画像）", ("path_check", "budget"),
          _o("ndl_store.py", "source_purge.py"), "store", "PID は数字だけ・名前は決まった形だけ・resolve して置き場の中を確かめる。大きさに上限（分野 books の artifacts_mb）を持ち、LRU（画像が先・ZIP は後）で消す。書き込みは writer.write_file。ZIP の展開はメモリの上。まとめて消すのは source_purge（POST /connectors/ndl/purge・管理者だけ・小分け・冪等。docs/ATLAS.md）"),
    Route("store-knowledge", "frontend", "knowledge", "file", "知識の分野の DB への書き込みは intake の入口 1 本（金庫の分野は別の DB）", ("vault", "path_check"),
          _o("knowledge/intake.py", "knowledge/shardstore.py", "knowledge/pool.py", "knowledge/registry.py"), "store", "金庫の DB を開く道は pool.acquire だけ（Scope.vault が要る）。全文検索の索引は bigram の 1 つ（shardstore の docs_bi・chunks_bi。書くのは intake 経由だけ）"),
    Route("store-migration", "frontend", "data_files", "file", "データの書き出し・取り込み（全データごと別の機械へ）", ("admin", "path_check", "no_secrets"),
          _o("migration.py", "migration_router.py", "portability.py"), "store", "鍵を含めるかは利用者が選ぶ。取り込みは予約して再起動で適用・適用前に戻せる写しを取る"),
    Route("store-backup", "backend", "data_files", "file", "世代のバックアップ（data_dir の DB を backup API で写し、別のディスクの tar.gz へ。戻す試験・戻す予約）", ("admin", "path_check", "no_secrets"),
          _o("backup.py", "backup_router.py", "migration.py"), "store", "置き場はデータの置き場の外だけ（resolve で検査）。保守の巡回の 1 日 1 回・休止中は動かない。鍵を含む世代は 0600・フォルダ 0700。診断は状態ファイルだけ読む"),
    # ------------------------------------------------------------ lan
    Route("lan-discovery", "lan", "backend", "udp", "LAN の ControlDeck の「探す」への応答（UDP 8790。LAN に出しているときだけ起こす）", ("loopback", "approval"),
          _o("discovery.py", "hubconf.py"), "lan", "待ち受けが 127.0.0.1 のままなら何も起こさない。応答に鍵・記事は載せない（URL と指紋だけ）"),
    Route("peer-link", "backend", "noesis_peer", "egress", "Noesis 同士のデータリンク（追う側が primary の読み取りの API だけを GET する。つなぐときの POST /link/pair だけ 1 回）", ("lan_only", "approval", "no_secrets", "ssrf_guard"),
          _o("peer.py", "peer_router.py", "replica.py", "replication_files.py", "outbox.py", "replication_switch.py", "replication_merge.py", "config_merge.py", "settings_share.py"), "lan",
          "出口は egress.lan_sync_client（同期版の LAN の関所。メタデータは通さない）。データの向きは正本→写し。写しで押した操作だけは送り箱（outbox.py）から正本の POST /replication/ops へ送る（R2。表にある操作だけ・scope=peer の鍵だけ）。トークンは secretbox（peer_token）。知識の分野の取り込みは knowledge/intake.py を通す。"
          "ニュースの DB は replica.py が同じ DB・同じ id で取り込む（1 ページ = 1 トランザクション・全部の取り直しは受け取り→確かめ→差し替え）。"
          "役割の切り替え（R3: replication_switch.py）も同じ関所・同じ鍵で相手の /replication/*（info・hello・switch/*・yield・diverged・demote・prefer）を呼ぶ。道（URL と鍵）は相手が送ってきたものだけを覚える（peer.set_back_channel）。分かれた分の足し方は replication_merge.py（自然な鍵・冪等）。取得先・詳細設定は項目ごとに合わせ（config_merge.py。検索テーマの id がぶつかれば正本の id を残して相手を振り直し、記事の source_key・取得の状態も付け替える）、settings.json は共有の項目だけ配る（settings_share.py。docs/REPLICATION.md 4.5）。写しは訳さず（QuickMT・translate_hq とも）正本へ頼む（4.6）。"
          "2026-11-30 に feat/peer-link（#79）が入り、素の httpx を lan_sync_client へ寄せて active にした"),
    Route("qnap-machine", "backend", "qnap_machine", "egress", "QNAP の機械（QnapAssistant）の操作・計測・同期（負荷とデータは GET だけ。token の要る書く道は つなぐ POST /api/remote/pair と、管理者が確認した更新の POST /api/remote/update の 2 つだけ。ほかにベンチマーク・モデル取得の口 /api/remote/bench*・/models* は QNAP 側が token 不要・LAN だけ・遠隔のスイッチで閉じる）", ("lan_only", "approval", "no_secrets", "ssrf_guard"),
          _o("qnap_machine.py", "qnap_bench.py", "qnap_router.py"), "lan",
          "出口は egress.lan_sync_client（LAN の関所）。token は secretbox（qnap_token）で画面・ログに出さない。更新の取得先・SHA-256 の検証は QNAP 側（固定のリポジトリの Release だけ）。"
          "負荷の保存・要約は loadlog の Store を再利用。ベンチマークの記事は公開のニュース（news_items）だけで、知識の金庫は触らない（qnap_bench.py は knowledge を import しない）。結果の記録は QNAP が持つ。2026-11-30 に feat/qnap-machine・feat/qnap-bench で追加"),
    Route("peer-serve", "noesis_peer", "news", "api", "primary 側: 追う側の Noesis への読み取り（/changes・/load/samples・/replication/*。scope=peer のトークン。書くのは POST /replication/ops の「送る操作の表」にある操作だけ）", ("read_token", "auth"),
          _o("load_router.py", "link_router.py", "replication_router.py", "replication_files.py", "replication.py", "replication_ops.py", "replication_switch.py", "replication_merge.py"), "lan",
          "つなぐ番号は ControlDeck と同じ仕組み（link.py）。点には URL・記事の中身・鍵を含めない。/replication/* は peer_user（scope=peer。GET と POST /replication/ops だけ）。許された区分の外の行・それを指す行は中身を出さず delete で渡し、"
          "全部の取り直しの写真は同じ決まりで消した版（replication.build_snapshot）。写しには配らない（409）。/replication/ops は peer_user（写しの機械の鍵）だけ。GET /replication/status だけは scope=link（つないだ ControlDeck）も読める（status_user。読むだけで機密を含まない・役割を変えない。changes・snapshot・configs・ops は peer だけ）。R3 の /replication/info・hello・switch/*・yield・diverged・applied_ops・demote・prefer も peer_user だけ（切り替えの書き込みの止めは WriteFence。許されない区分の行を持つ正本は切り替えを断る）。通常の API へプロセスの中で通す（auth の起動ごとの合言葉。外からは偽造できない）・repl_applied_ops で同じ id を 2 回当てない"),
    Route("store-load", "backend", "data_files", "file", "負荷の計測（1 分ごと・30 日・別の小さな DB）。読むだけ（/proc の数行）。1 時間あたりの書き込み・読み込みの量と回数も集計する（io_hourly）", ("path_check",),
          _o("loadlog.py", "load_router.py"), "store", "記事の DB は読まない。要約・書き出しは管理者の画面だけ"),
)

NOTE_SOURCES = {"purposes": "LLM の用途（llm.PURPOSES）"}


def validate() -> list[str]:
    """地図の形の検査（データだけ。コードとの突き合わせは route_verify）。問題の文を返す。"""
    problems: list[str] = []
    node_ids = {n.id for n in NODES}
    seen: set[str] = set()
    for route in ROUTES:
        if route.id in seen:
            problems.append(f"id が重なっています: {route.id}")
        seen.add(route.id)
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", route.id):
            problems.append(f"id は小文字の英数字とハイフンだけ: {route.id}")
        if route.channel not in CHANNELS:
            problems.append(f"{route.id}: channel が不明です: {route.channel}")
        if route.area not in AREAS:
            problems.append(f"{route.id}: area が不明です: {route.area}")
        if route.status not in ("active", "wip"):
            problems.append(f"{route.id}: status が不明です: {route.status}")
        for guard in route.guards:
            if guard not in GUARDS:
                problems.append(f"{route.id}: guards が不明です: {guard}")
        for end in (route.src, route.dst):
            if end not in node_ids:
                problems.append(f"{route.id}: ノードが無い: {end}")
    return problems


# ------------------------------------------------------------------ 文書の生成

def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _label(text: str) -> str:
    return text.replace('"', "'")


def _mermaid(area: str, nodes: dict[str, Node]) -> list[str]:
    routes = [r for r in ROUTES if r.area == area]
    used: list[str] = []
    for route in routes:
        for end in (route.src, route.dst):
            if end not in used:
                used.append(end)
    lines = ["```mermaid", "flowchart LR"]
    for node_id in used:
        lines.append(f'  {node_id}["{_label(nodes[node_id].label)}"]')
    for route in routes:
        mark = "（作成中）" if route.status == "wip" else ""
        lines.append(f'  {route.src} -->|"{route.id} ({route.channel}){mark}"| {route.dst}')
    lines.append("```")
    return lines


def _verify_summary() -> list[str]:
    from noesis import route_verify

    return route_verify.render_summary(route_verify.verify(ROUTES, REPO))


def render() -> str:
    nodes = {n.id: n for n in NODES}
    wip = [r.id for r in ROUTES if r.status == "wip"]
    out = [
        "# 情報の伝達ルートの地図",
        "",
        "**このファイルは `./hub.sh route-map` が `backend/noesis/route_map.py` から作る。手で編集しない**（試験と `./hub.sh check` が内容の一致を見る）。",
        "新しく情報を渡す機能（外への通信・LLM の呼び出し・外部プロセス・新しい API）を作るときは、先に `route_map.py` にルートを書き、作り直す（`AGENTS.md` の「ルートマップ・機能マップを必ず参照」）。",
        "`./hub.sh route-verify` は、地図がコードの実際（実在・守りの裏付け・地図の外の出口・LLM の入口・subprocess・認証の無い API）と合っているかを確かめる。",
        "秘密（鍵の値）は書かない。「どこに保存されるか」だけを書く。",
        "",
        f"- ルート: {len(ROUTES)} 本（作成中 {len(wip)} 本）、ノード: {len(NODES)} 個",
        "",
        *_verify_summary(),
        "## 守りの印（guards）",
        "",
        "| 印 | 意味 |",
        "|---|---|",
    ]
    out += [f"| `{key}` | {_cell(text)} |" for key, text in GUARDS.items()]
    out += ["", "## 領域ごとのルート", ""]
    for area, title in AREAS.items():
        routes = [r for r in ROUTES if r.area == area]
        out += [f"### {title}（{len(routes)} 本）", ""]
        out += _mermaid(area, nodes)
        out += ["", "| id | from | to | channel | 流れるもの | guards | owner | 備考 |", "|---|---|---|---|---|---|---|---|"]
        for r in routes:
            owner = "<br>".join(f"`{p}`" for p in r.owner)
            guards = " ".join(f"`{g}`" for g in r.guards) or "**なし**"
            mark = " **（作成中）**" if r.status == "wip" else ""
            out.append(f"| `{r.id}`{mark} | {_cell(nodes[r.src].label)} | {_cell(nodes[r.dst].label)} | {r.channel} | {_cell(r.carries)} | {guards} | {owner} | {_cell(r.notes)} |")
        out.append("")
    out += ["## 名前の対応表（route_verify がコードの一覧と突き合わせる）", ""]
    for field, title in NOTE_SOURCES.items():
        out += [f"### {title}", "", "| 名前 | ルート |", "|---|---|"]
        for r in ROUTES:
            for name in getattr(r, field):
                out.append(f"| `{name}` | `{r.id}` |")
        out.append("")
    out += ["## ノード", "", "| id | 名前 |", "|---|---|"]
    out += [f"| `{n.id}` | {_cell(n.label)} |" for n in NODES]
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    problems = validate()
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    if "--check" in argv:    # 生成物が古いかの検査（hub.sh check）。書き換えない
        stale = (not DOC.exists()) or DOC.read_text(encoding="utf-8") != render()
        print("不合格 docs/ROUTE-MAP.md: 生成物が古い（`./hub.sh route-map` で作り直す）" if stale else "合格")
        return 1 if stale else 0
    DOC.write_text(render(), encoding="utf-8")
    print(f"wrote {DOC.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
