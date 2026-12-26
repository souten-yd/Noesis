"""機能の地図（機能マップ）。機能ごとに「画面・API・backend のモジュール・試験・資料・ルートマップのルート」を 1 か所で引く。

目的: 開発者・AI が「この機能はどこにあるか・同じ仕事をするものが既にあるか」を探し、重複を作らないようにする。
ルートマップ（route_map.py）が「情報の流れ」の地図なのに対し、これは「機能の置き場」の地図。ControlDeck の app/feature_map.py と同じ作り。

作り方（手で並べない）: 結びつきは**コードから**作る。
- 画面: frontend/src/App.tsx の route 表 → ページのファイル（layouts/nav.tsx の行き先・選ぶ並びの名前を添える）
- API: FastAPI に登録された実際の経路（メソッド・パス・実装のファイル）
- backend のモジュール・frontend のファイル: ファイルの置き場所（FEATURES の `code`）
- 試験: backend は import しているモジュールの持ち主、E2E は開く画面の持ち主
- ルートマップ: route_map.ROUTES の owner（ファイル）の持ち主
人が書くのは、機能の区切り（FEATURES: 名前・まとまり・どの置き場・どのパスが属するか）だけ。関数単位の地図は作らない。

ずれの検査（`./hub.sh feature-map --check`・`./hub.sh check` の 1 項目）: どの機能にも属さない API・画面・ファイル、2 つの機能が同じパスを持つ、
同じ経路が 2 回登録されている、古くなった分類（もう何にも当たらない指定）、生成物の古さを落とす。
既知の例外は KNOWN_GAPS（route_verify.KNOWN_GAPS と同じ作り。直ったら消す。残っていると不合格）。

作り直し: `./hub.sh feature-map`（docs/FEATURE-MAP.md を書き直す。手で編集しない）。
根拠: 2026-11-30 利用者「ルートマップ・機能マップを Noesis にも入れる」。
"""
from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from noesis import route_map

REPO = route_map.REPO
DOC = REPO / "docs" / "FEATURE-MAP.md"
API_PREFIX = "/api/v1"

GROUPS = {"read": "読む", "think": "調べる", "manage": "整える", "link": "つなぐ", "core": "基盤"}


@dataclass(frozen=True)
class Feature:
    id: str
    label: str
    group: str
    summary: str
    api: tuple[str, ...] = ()      # /api/v1 より後の経路の前方一致（区切りは / 単位。長い方が勝つ）
    code: tuple[str, ...] = ()     # リポジトリからの相対パスの glob（`**` は階層をまたぐ。具体的な方が勝つ）
    docs: tuple[str, ...] = ()     # docs/ の glob


def _f(id: str, label: str, group: str, summary: str, *, api=(), code=(), docs=()) -> Feature:
    return Feature(id, label, group, summary, tuple(api), tuple(code), tuple(docs))


_B = "backend/noesis/"
_F = "frontend/src/"
_N = _F + "features/news/"

FEATURES: tuple[Feature, ...] = (
    # ---------------------------------------------------------------- 読む
    _f("news", "ニュース", "read", "ニュースを読む画面（放送局風のホーム・アーカイブ・チャンネル・日刊/週刊のまとめ・好み・下ごしらえ・要約）",
       api=["/news"],
       code=[_B + n for n in ("router.py", "store.py", "home.py", "digest.py", "gist.py", "prep.py", "dedup.py", "topics.py", "channels.py", "presets.py",
                              "prefs.py", "profile.py", "catalog.json")]
             + [_F + "pages/News.tsx", _F + "api/news.ts", _F + "styles/news.css"]
             + [_F + "pages/Parts.tsx", _F + "features/ui/**"]      # 画面の作り直しの土台（部品の見本・エキスパート・要対応。docs/UI-REDESIGN.md 段 0）
             + [_N + n for n in ("ArticleLink.tsx", "ArticleSheet.tsx", "BroadcastHome.tsx", "DesignHomes.tsx", "DigestBrief.tsx", "DigestCards.tsx", "NewsArchive.tsx", "NewsAside.tsx", "NewsCard.tsx",
                                 "NewsPresetPanel.tsx", "TranslatedMark.tsx", "digestText.ts", "newsTheme.ts")],
       docs=["DESIGN.md", "research-free-llm-batch.md"]),
    _f("find", "探す", "read", "記事・物・資料をまとめて探す画面（/find）と、殻の探す欄（携帯は下の入力欄・PC は上の検索欄）。既存の検索 API（/news/items・/entities・/knowledge/search）だけを使う",
       code=[_F + "pages/Find.tsx", _F + "layouts/FindBox.tsx", _F + "features/find/FindDesk.tsx"]),
    _f("analytics", "分析", "read", "ニュースの集計・話題の動き・変化点・比較", api=["/analytics"],
       code=[_B + n for n in ("analytics.py", "analytics_router.py", "trend.py", "changepoint.py")]
             + [_F + "pages/Analytics.tsx", _F + "api/analytics.ts", _F + "features/analytics/**"]),
    _f("events", "イベント", "read", "出来事（複数の記事のまとまり）の一覧・詳細・要約・話題のランキング（並べ方・分野・期間。LLM なし）", api=["/events"],
       code=[_B + n for n in ("events.py", "events_router.py", "event_llm.py", "ranking.py")] + [_F + "pages/Events.tsx", _F + "api/events.ts"]),
    _f("station", "ニュースステーション", "read", "トップ画面の最上部。分野ごとの「今週の流れ」とトップニュースカード（めくって 1 週間の流れを見る）。分野は機械で振り分け・LLM は分野ごとに 1 回",
       api=["/station"], code=[_B + n for n in ("station.py", "station_router.py")] + [_F + "api/station.ts", _N + "NewsStation.tsx", _N + "WeekHome.tsx"]),
    _f("watch", "ウォッチ", "read", "見張る語・物の登録と通知の元（読むだけの集計を含む）", api=["/watch"],
       code=[_B + "watch.py", _B + "watch_router.py", _F + "pages/Watch.tsx", _F + "api/watch.ts"]),
    # ---------------------------------------------------------------- 調べる
    _f("things", "Things と知識グラフ", "think", "物（Things）の取り出し・名寄せ・関係・知識グラフ・知識カード・知識の地図・MOC",
       api=["/entities", "/things", "/kg", "/graph"],
       code=[_B + n for n in ("entities.py", "entities_router.py", "entity_merge.py", "things.py", "things_router.py", "thing_filter.py", "thing_name.py", "rel_quality.py", "auto_resolve.py",
                              "wikidata.py", "kg.py", "kg_job.py", "kg_router.py", "kg_view.py", "mapgrav.py", "extract.py")]
             + [_F + "pages/Entities.tsx", _F + "pages/KnowledgeMap.tsx", _F + "pages/Moc.tsx", _F + "api/things.ts", _F + "api/kg.ts",
                _F + "features/knowledge/**", _N + "KnowledgeCard.tsx"]),
    _f("measure", "測定の取り出し", "think", "条件つきの数値（ベンチマーク）の取り出しと測定の表（ブロック・候補・数値パス）・指標の比較（/metrics）",
       api=["/metrics"],
       code=[_B + "measure_*.py", _B + "numeric.py", _B + "numeric_try.py", _B + "bench.py"], docs=["MEASUREMENT.md"]),  # measure_job.py は measure_*.py に入る
    _f("retrieval", "検索・取得の道具", "think", "全文検索の索引・検索の道具（seeds・evidence・ppr）・キャッシュ・文書の段・生成物",
       api=["/retrieve", "/research", "/items", "/artifacts"],
       code=[_B + n for n in ("retrieval.py", "retrieval_router.py", "searchindex.py", "rcache.py", "docstore.py", "artifacts.py", "ztext.py")]),
    _f("knowledge-shards", "知識の分野", "think", "知識（ニュース以外の資料）の分野ごとの DB・金庫・入口 intake・スコープつき API", api=["/knowledge"],
       code=[_B + "knowledge/**", _B + "knowledge_router.py", _F + "api/knowledge.ts"], docs=["KNOWLEDGE.md"]),
    _f("atlas", "技術の体系（Knowledge Atlas）", "think", "概念の入口: 概念との結び・概念の札・名前引き・概念の辞書。engineering・software の文書の断片を概念へ結ぶ（国会図書館の専用部分は 2026-12-13 に削除）",
       api=["/atlas"],
       code=[_B + n for n in ("atlas.py", "atlas_router.py", "concept_dict.py", "ja_normalize.py")] + [_B + "data/kyuji_shinji.json"], docs=["ATLAS.md"]),
    _f("translate", "翻訳", "think", "軽い翻訳（QuickMT）・訳の検査・キャッシュ", api=["/translate"],
       code=[_B + n for n in ("translate.py", "translate_flow.py", "translate_router.py")] + [_F + "api/translate.ts", _N + "TranslateCard.tsx"]),
    # ---------------------------------------------------------------- 整える
    _f("collect", "収集と取得先の管理", "manage", "取得先（RSS・GitHub・Reddit ほか）・connector・礼儀・Sitemap・本文と画像の取得・収集の漏斗・取得の履歴", api=["/news/sources", "/connectors", "/documents"],
       code=[_B + n for n in ("sources.py", "sourcemgr.py", "feedgen.py", "service.py", "polling.py", "priority.py", "politeness.py", "net.py", "probe.py", "sitemap_discover.py",
                              "gnews.py", "images.py", "bodies.py", "fetchlog.py", "funnel.py", "connectors.py", "connectors_router.py", "connector_terms.py",
                              "conn_impl.py", "arxiv.py", "conn_v08.py")]
             + [_F + "pages/NewsSources.tsx", _F + "api/connectors.ts"]
             + [_N + n for n in ("ConnectorsPanel.tsx", "FeedMaker.tsx", "NewsSourceTools.tsx", "NewsSourcesSettings.tsx", "SourceImport.tsx", "sourceUtil.ts")]),
    _f("llm", "LLM の入口", "manage", "LLM の呼び出しの入口（llm.py）・回数の台帳・モデルの順番・ゲートウェイ・ゲートウェイでの取り出し（analysis.py）・評価の CLI", api=["/news/gateway"],
       code=[_B + n for n in ("llm.py", "llm_models.py", "llm_task.py", "llm_try.py", "analysis.py")] + [_N + "GatewayCard.tsx", _N + "AnalysisCard.tsx"]),
    _f("settings", "設定", "manage", "設定の画面・設定の保存（更新・LLM・RAG・お休み・測定値の読む元）", api=["/news/settings"],
       code=[_B + "settings.py", _F + "pages/Settings.tsx", _F + "pages/SettingsItem.tsx", _F + "features/settings/items.tsx", _F + "features/settings/AiCard.tsx", _F + "features/settings/saveBar.tsx", _F + "features/settings/draft.ts", _F + "api/ai.ts", _N + "NewsSettings.tsx", _N + "NewsRuntimeSettings.tsx", _N + "settingsUi.tsx"]),
    _f("diagnostics", "診断", "manage", "診断（取得・LLM・保存・検索・更新）・自己点検・診断の束・お休みモード・保守の仕事・ルートマップと機能マップの画面", api=["/diagnostics"],
       code=[_B + n for n in ("diagnostics.py", "diag_router.py", "metrics.py", "logbuf.py", "rest.py", "maintenance.py", "retention.py", "route_map_api.py")]
             + [_F + "pages/Diagnostics.tsx", _F + "api/diag.ts", _F + "features/maps/**", _F + "api/maps.ts"]),
    _f("update", "更新", "manage", "Release の確認（1 時間に 1 回）・署名つきの取得・QPKG の入れ替え・戻し・暇なときの自動更新（QPKG と Linux の git）", api=["/update"],
       code=[_B + n for n in ("updater.py", "update_router.py", "release_key.py", "proc.py", "autoupdate.py")] + [_F + "api/update.ts", _N + "UpdateCard.tsx"], docs=["UPDATE.md", "QPKG.md"]),
    _f("migration", "データの移行", "manage", "データの書き出し・取り込み（別の機械へ）", api=["/migration"],
       code=[_B + n for n in ("migration.py", "migration_router.py", "portability.py")] + [_F + "api/migration.ts", _N + "MigrationCard.tsx"]),
    _f("backup", "世代のバックアップ", "manage", "日ごと・週ごとの世代を別のディスクへ（sqlite backup API）・戻す（今の状態も 1 世代残す）・月 1 回の戻す試験・診断", api=["/backup"],
       code=[_B + n for n in ("backup.py", "backup_router.py")] + [_F + "api/backup.ts", _N + "BackupCard.tsx"]),
    # ---------------------------------------------------------------- つなぐ
    _f("link", "ControlDeck とのつなぎ", "link", "つなぐ番号・連携トークン・仕事の列・LAN の発見", api=["/link", "/jobs", "/board", "/ai"],
       code=[_B + n for n in ("link.py", "link_router.py", "ai_tasks.py", "jobs.py", "discovery.py", "board.py", "board_router.py", "board_guard.py", "board_view.py", "board_story.py", "pitfalls.py")] + [_F + "api/link.ts", _F + "api/pitfalls.ts", _F + "pages/Pitfalls.tsx", _N + "LinkCard.tsx", _F + "pages/Board.tsx", _F + "api/board.ts"]),
    _f("skills", "スキルの台帳", "link", "スキルの版・出どころ・検査の結果・許可・使った記録・評価（よく失敗する印・自作の磨き込みの候補）。ControlDeck の台帳の移行（一度だけ・やり直せる・戻せる）", api=["/skills"],
       code=[_B + n for n in ("skills.py", "skills_router.py")] + [_F + "api/skills.ts", _F + "pages/Skills.tsx"]),
    _f("peer-link", "同期（Noesis 同士のデータリンク・差分の配り）と負荷の記録", "link", "別の Noesis（primary）の差分を追う側が取り込む・差分の配り（/changes。ControlDeck と知識の分野）・負荷の計測（loadlog）と同期", api=["/peer", "/load", "/replication", "/changes"],
       code=[_B + n for n in ("peer.py", "peer_router.py", "load_router.py", "loadlog.py", "replication.py", "replication_router.py", "replica.py", "replication_ops.py", "outbox.py", "replication_switch.py", "replication_merge.py", "config_merge.py", "config_guard.py", "settings_share.py", "replication_files.py", "changes.py")] + [_F + "api/peer.ts", _N + "LoadCards.tsx", _N + "PeerCard.tsx", _F + "api/replication.ts", _N + "ReplicationCard.tsx"], docs=["REPLICATION.md"]),
    _f("qnap-machine", "QNAP の機械（QnapAssistant）の操作・負荷・同期", "link", "QNAP の QnapAssistant を推論 PC から更新・負荷の計測・データの同期（15 分ごと）・ベンチマーク", api=["/qnap"],
       code=[_B + n for n in ("qnap_machine.py", "qnap_bench.py", "qnap_router.py")] + [_F + "api/qnap.ts", _N + "QnapMachineCard.tsx", _N + "QnapBenchCard.tsx"]),
    # ---------------------------------------------------------------- 基盤
    _f("auth", "認証", "core", "最初の管理者・ログイン・API トークン", api=["/auth"],
       code=[_B + "auth.py", _B + "auth_router.py", _F + "pages/Auth.tsx", _F + "api/auth.ts"]),
    _f("web-egress", "外への通信の関所", "core", "外への HTTP の関所（egress・SSRF の守り）と subprocess の関所", code=[_B + "egress.py"]),
    _f("platform", "土台", "core", "アプリの起動・設定（小さな設定ファイルはメモリから読む）・DB・Write Coordinator（まとめ書きの間隔は選択制）・秘密の保存・CLI", api=["/health"],
       code=[_B + n for n in ("__init__.py", "main.py", "config.py", "db.py", "writer.py", "memtrim.py", "filecache.py", "timeutil.py", "secretbox.py", "hubconf.py", "cli.py")],
       docs=["ARCHITECTURE.md", "PLAN.md", "HANDOFF.md"]),
    _f("shell", "画面の土台", "core", "画面の骨組み（ルート表・ナビゲーション・共通の部品・状態・スタイル・API クライアント）",
       code=[_F + "App.tsx", _F + "routes.ts", _F + "main.tsx", _F + "layouts/**", _F + "components/**", _F + "stores/**", _F + "lib/**", _F + "styles/index.css", _F + "styles/lux.css", _F + "styles/lux-noesis.css", _F + "styles/study.css", _F + "api/client.ts",
             _F + "features/models/**"]),
    _f("maps", "ルートマップ・機能マップ", "core", "情報の伝達ルートと機能の置き場の地図と、関所の検査", api=["/route-map", "/feature-map"],
       code=[_B + n for n in ("route_map.py", "route_verify.py", "feature_map.py")], docs=["ROUTE-MAP.md", "FEATURE-MAP.md"]),
)


@dataclass(frozen=True)
class Gap:
    reason: str
    issue: str


# 既知の例外。キーは (対象, 検査の名前)。直ったら消す（残っていると不合格になる）。
KNOWN_GAPS: dict[tuple[str, str], Gap] = {}


@dataclass
class Finding:
    target: str
    check: str
    ok: bool
    detail: str
    known: bool = False
    gap: Gap | None = None


# ------------------------------------------------------------------ glob（`**` は階層をまたぐ・`*` は 1 階層の中）

@lru_cache(maxsize=None)
def _regex(pattern: str) -> re.Pattern:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r"\Z")


def glob_match(pattern: str, path: str) -> bool:
    return bool(_regex(pattern).match(path))


def specificity(pattern: str) -> int:
    return len(pattern.replace("*", ""))


def owners(path: str, field_name: str = "code") -> list[Feature]:
    """ファイルの持ち主。最も具体的な指定が勝つ。同じ具体さで複数の機能が当たったら、その全部（= 衝突）を返す。"""
    best, found = -1, []
    for feature in FEATURES:
        for pattern in getattr(feature, field_name):
            if glob_match(pattern, path):
                spec = specificity(pattern)
                if spec > best:
                    best, found = spec, [feature]
                elif spec == best and feature not in found:
                    found.append(feature)
    return found


def owner_of(path: str, field_name: str = "code") -> Feature | None:
    found = owners(path, field_name)
    return found[0] if found else None


def api_owners(path: str) -> list[Feature]:
    """/api/v1 の後の経路の持ち主。長い前方一致が勝つ（区切りは / 単位）。"""
    best, found = -1, []
    for feature in FEATURES:
        for prefix in feature.api:
            if path == prefix or (prefix != "/" and path.startswith(prefix + "/")):
                if len(prefix) > best:
                    best, found = len(prefix), [feature]
                elif len(prefix) == best and feature not in found:
                    found.append(feature)
    return found


# ------------------------------------------------------------------ コードから集める

SKIP_DIRS = {"__pycache__", "node_modules", ".pytest_cache", "dist"}


def _walk(root: Path, suffixes: tuple[str, ...]) -> list[str]:
    out = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in suffixes and not (set(path.relative_to(REPO).parts) & SKIP_DIRS):
            out.append(path.relative_to(REPO).as_posix())
    return out


def backend_files() -> list[str]:
    return _walk(REPO / "backend" / "noesis", (".py", ".json"))


def frontend_files() -> list[str]:
    return _walk(REPO / "frontend" / "src", (".ts", ".tsx", ".css", ".json"))


def doc_files() -> list[str]:
    return [f"docs/{p.name}" for p in sorted((REPO / "docs").glob("*")) if p.is_file()]


def collect_api(app=None) -> list[dict]:
    """FastAPI に登録された実際の経路（メソッド・パス・実装のファイル）。同じ（メソッド・パス）が複数あれば `count` に数を持つ。
    route_verify.collect_api と同じ走査。画面の配信（/{path}）は含めない。"""
    from noesis import route_verify

    rows: dict[tuple[str, str], dict] = {}
    for item in route_verify.collect_api(app):
        path = item["path"]
        if not path.startswith(API_PREFIX + "/"):
            continue
        short = path[len(API_PREFIX):]
        row = rows.setdefault((item["method"], short), {"method": item["method"], "path": short, "file": item["file"], "count": 0})
        row["count"] += 1
    return sorted(rows.values(), key=lambda r: (r["path"], r["method"]))


def _app_components(text: str) -> dict[str, str]:
    """App.tsx の import から、コンポーネント名 → ファイル（リポジトリからの相対）。`import X, { Y } from "./pages/X"` の両方と、
    開くときに読む画面 `const X = lazy(() => import("./pages/X")…)` を拾う。"""
    out: dict[str, str] = {}
    found = re.findall(r"""import\s+(\w+)?\s*,?\s*(?:\{([^}]*)\})?\s*from\s+"(\.[^"]+)\"""", text)
    found += [(name, "", rel) for name, rel in re.findall(r"""const\s+(\w+)\s*=\s*lazy\(\(\)\s*=>\s*import\("(\.[^"]+)"\)""", text)]
    for default, named, rel in found:
        names = ([default] if default else []) + [n.strip().split(" as ")[-1] for n in named.split(",") if n.strip()]
        base = (REPO / "frontend" / "src" / rel).resolve()
        for suffix in (".tsx", ".ts", "/index.tsx"):
            if Path(str(base) + suffix).exists():
                for name in names:
                    out[name] = Path(str(base) + suffix).relative_to(REPO).as_posix()
                break
    return out


def collect_screens() -> list[dict]:
    """画面（App.tsx の route 表）。パス・ページのファイル。layouts/nav.tsx の行き先・選ぶ並びの名前を添える（先に書いたもの＝新しい名前を採る。後ろの「前のメニュー」は使わない）。"""
    text = (REPO / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    files = _app_components(text)
    nav_text = (REPO / "frontend" / "src" / "layouts" / "nav.tsx").read_text(encoding="utf-8")
    nav: dict[str, str] = {}
    for to, label in re.findall(r"""\bto:\s*"([^"]+)",\s*label:\s*"([^"]+)\"""", nav_text):
        nav.setdefault(to, label)
    screens: list[dict] = []
    for line in text.splitlines():
        match = re.search(r"""<Route\s+path="([^"]+)"\s+element=\{(.*)\}\s*/>""", line)
        if not match or match.group(1) == "*":
            continue
        component = next((c for c in re.findall(r"<([A-Z]\w*)", match.group(2)) if c in files), "")
        if not component:
            continue  # 別の画面への転送（Navigate）や、同じ画面の別名
        path = match.group(1)
        screens.append({"path": path, "file": files[component], "label": nav.get(path, "")})
    return screens


def _test_features(path: Path) -> dict[str, int]:
    """backend の試験が触る機能（import しているモジュールの持ち主ごとの参照数）。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        return {}
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 and node.module.startswith("noesis"):
            modules.append(node.module)
            modules += [f"{node.module}.{a.name}" for a in node.names]
        elif isinstance(node, ast.Import):
            modules += [a.name for a in node.names if a.name.startswith("noesis")]
    counts: dict[str, int] = {}
    for dotted in modules:
        parts = dotted.split(".")[1:]
        while parts:
            base = "backend/noesis/" + "/".join(parts)
            hit = next((c for c in (base + ".py", base + "/__init__.py") if (REPO / c).exists()), None)
            if hit:
                owner = owner_of(hit)
                if owner is not None:
                    counts[owner.id] = counts.get(owner.id, 0) + 1
                break
            parts = parts[:-1]
    return counts


def _screen_regex(path: str) -> re.Pattern:
    body = re.sub(r"\\:\w+", "[^/]+", re.escape(path))
    return re.compile("^" + body.replace(r"\*", ".*") + "$")


def collect_tests(screens: list[dict]) -> tuple[dict[str, list[str]], dict[str, list[str]], list[str], list[str]]:
    """機能ごとの試験（backend・E2E）と、持ち主が決まらなかった試験。"""
    backend: dict[str, list[str]] = {}
    unmatched_b: list[str] = []
    for path in sorted((REPO / "backend" / "tests").glob("test_*.py")):
        counts = _test_features(path)
        if len(counts) > 1:
            for generic in ("platform", "auth", "web-egress", "shell"):
                counts.pop(generic, None) if len(counts) > 1 else None
        if not counts:
            unmatched_b.append(path.name)
            continue
        top = max(counts.values())
        for fid, n in counts.items():
            if n * 2 >= top:
                backend.setdefault(fid, []).append(path.name)
    patterns = [(_screen_regex(s["path"]), s) for s in screens]
    e2e: dict[str, list[str]] = {}
    unmatched_e: list[str] = []
    for path in sorted((REPO / "frontend" / "e2e").glob("*.spec.ts")):
        text = path.read_text(encoding="utf-8", errors="replace")
        hit: set[str] = set()
        for url in re.findall(r"""goto\(\s*[`"']([^`"'?#$]*)""", text):
            url = url if url.startswith("/") else "/" + url
            for regex, screen in patterns:
                if regex.match(url.rstrip("/") or "/"):
                    owner = owner_of(screen["file"])
                    if owner:
                        hit.add(owner.id)
                    break
        if not hit:
            hit = {f.id for f in FEATURES if path.name.startswith(f.id + ".") or path.name.startswith(f.id + "-")}
        if not hit:
            unmatched_e.append(path.name)
        for fid in hit:
            e2e.setdefault(fid, []).append(path.name)
    return backend, e2e, unmatched_b, unmatched_e


def route_map_routes() -> dict[str, list[dict]]:
    """ルートマップのルートの持ち主（owner のファイルから）。"""
    out: dict[str, list[dict]] = {}
    for route in route_map.ROUTES:
        ids = {o.id for o in (owner_of(p) for p in route.owner) if o}
        for fid in sorted(ids):
            out.setdefault(fid, []).append({"id": route.id, "stage": route.stage, "label": route.carries})
    return out


# ------------------------------------------------------------------ 組み立てと検査

def build(*, api: list[dict] | None = None) -> dict:
    api = collect_api() if api is None else api
    screens = collect_screens()
    bfiles, ffiles = backend_files(), frontend_files()
    rows = {f.id: {"id": f.id, "label": f.label, "group": f.group, "summary": f.summary, "screens": [], "api": [], "files": [], "tests": [],
                   "e2e": [], "docs": [], "routes": []} for f in FEATURES}
    problems: list[Finding] = []

    def add(target: str, check: str, detail: str) -> None:
        problems.append(Finding(target, check, False, detail))

    ids = [f.id for f in FEATURES]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        add(dup, "feature_duplicate", "機能の id が重複しています")
    for feature in FEATURES:
        if feature.group not in GROUPS:
            add(feature.id, "group", f"まとまり {feature.group} は GROUPS にありません")

    for row in api:
        found = api_owners(row["path"])
        entry = f"{row['method']} {row['path']}"
        if not found:
            add(entry, "api_unassigned", f"どの機能にも属さない API です（実装 {row['file']}）。FEATURES のどれかの api に経路を足す")
            continue
        if len(found) > 1:
            add(entry, "api_ambiguous", "2 つの機能が同じ長さで同じパスを持っています: " + "・".join(f.id for f in found))
            continue
        if row["count"] > 1:
            add(entry, "api_duplicate", f"同じメソッド・パスが {row['count']} 回登録されています（後ろの登録は効かない）")
        rows[found[0].id]["api"].append({"method": row["method"], "path": row["path"], "file": row["file"]})

    for screen in screens:
        found = owners(screen["file"])
        if not found:
            add(screen["path"], "screen_unassigned", f"どの機能にも属さない画面です（{screen['file']}）")
        elif len(found) > 1:
            add(screen["path"], "screen_ambiguous", "2 つの機能が同じ画面のファイルを持っています: " + "・".join(f.id for f in found))
        else:
            rows[found[0].id]["screens"].append(screen)

    for path in bfiles + ffiles:
        found = owners(path)
        if not found:
            add(path, "file_unassigned", "どの機能にも属さないファイルです（FEATURES の code に足す）")
        elif len(found) > 1:
            add(path, "file_conflict", "2 つの機能が同じ具体さでこのファイルを持っています: " + "・".join(f.id for f in found))
        else:
            rows[found[0].id]["files"].append(path)

    docs = doc_files()
    unassigned_docs = []
    for doc in docs:
        found = owners(doc.removeprefix("docs/"), "docs")
        if len(found) == 1:
            rows[found[0].id]["docs"].append(doc)
        elif len(found) > 1:
            add(doc, "doc_ambiguous", "2 つの機能が同じ資料を持っています: " + "・".join(f.id for f in found))
        else:
            unassigned_docs.append(doc)

    tests_b, tests_e, un_b, un_e = collect_tests(screens)
    for fid, names in tests_b.items():
        rows[fid]["tests"] = [f"backend/tests/{n}" for n in names]
    for fid, names in tests_e.items():
        rows[fid]["e2e"] = [f"frontend/e2e/{n}" for n in names]
    for fid, items in route_map_routes().items():
        rows[fid]["routes"] = items

    # 古くなった分類（何にも当たらない指定）。作成中の機能（peer-link）は、まだファイル・経路が無くてよい
    api_paths = {r["path"] for r in api}
    all_files = set(bfiles) | set(ffiles)
    doc_names = [d.removeprefix("docs/") for d in docs]
    for feature in FEATURES:
        if feature.id in WIP_FEATURES:
            continue
        for prefix in feature.api:
            if prefix != "/" and not any(p == prefix or p.startswith(prefix + "/") for p in api_paths):
                add(f"{feature.id}:{prefix}", "stale_api", "この経路に当たる API がありません（古い指定。消す）")
        for pattern in feature.code:
            if not any(glob_match(pattern, p) for p in all_files):
                add(f"{feature.id}:{pattern}", "stale_code", "このパターンに当たるファイルがありません（古い指定。消す）")
        for pattern in feature.docs:
            if not any(glob_match(pattern, d) for d in doc_names):
                add(f"{feature.id}:{pattern}", "stale_docs", "このパターンに当たる資料がありません（古い指定。消す）")

    findings = _apply_known(problems)
    features = []
    for row in rows.values():
        for key in ("files", "tests", "e2e", "docs"):
            row[key] = sorted(set(row[key]))
        row["api"].sort(key=lambda r: (r["path"], r["method"]))
        features.append(row)
    return {
        "features": features,
        "groups": [{"id": k, "label": v} for k, v in GROUPS.items()],
        "stats": {"features": len(features), "api": len(api), "screens": len(screens), "files": len(bfiles) + len(ffiles),
                  "docs": len(docs), "routes": len(route_map.ROUTES)},
        "unassigned": {
            "api": [f.target for f in findings if f.check == "api_unassigned"],
            "screens": [f.target for f in findings if f.check == "screen_unassigned"],
            "files": [f.target for f in findings if f.check == "file_unassigned"],
            "docs": unassigned_docs, "tests": un_b, "e2e": un_e,
        },
        "problems": [{"target": f.target, "check": f.check, "detail": f.detail, "known": f.known,
                      "reason": f.gap.reason if f.gap else ""} for f in findings],
    }


# 作成中の機能（別のブランチで作っている。マージしたら外す）
WIP_FEATURES: set[str] = set()


def _apply_known(findings: list[Finding], known: dict | None = None) -> list[Finding]:
    known = KNOWN_GAPS if known is None else known
    seen = set()
    for f in findings:
        key = (f.target, f.check)
        if key in known:
            f.known, f.gap = True, known[key]
            seen.add(key)
    for key in known:
        if key not in seen:
            findings.append(Finding(key[0], key[1], False, "KNOWN_GAPS に残っているが、もう不合格ではありません（直ったので KNOWN_GAPS から消してください）"))
    return findings


def failures(data: dict) -> list[dict]:
    return [p for p in data["problems"] if not p["known"]]


# ------------------------------------------------------------------ 文書

def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _dirs(files: list[str]) -> str:
    groups: dict[str, int] = {}
    for path in files:
        parent = path.rpartition("/")[0] + "/"
        groups[parent] = groups.get(parent, 0) + 1
    return "、".join(f"`{d}`（{n}）" for d, n in sorted(groups.items()))


def render(data: dict | None = None) -> str:
    data = build() if data is None else data
    stats, un = data["stats"], data["unassigned"]
    lines = [
        "# 機能の地図（機能マップ）",
        "",
        "**このファイルは `./hub.sh feature-map` が `backend/noesis/feature_map.py` とコードから作る。手で編集しない**（`./hub.sh feature-map --check` と `./hub.sh check` が古さを見る）。",
        "機能を足す・探すときは、先にここで「同じ仕事をするものが既にあるか」を引く（`AGENTS.md` の「ルートマップ・機能マップを必ず参照」）。",
        "画面・API・ファイルがどの機能にも属さない、2 つの機能が同じパスを持つ、などは `./hub.sh feature-map --check` が落とす。",
        "",
        f"- 機能: {stats['features']} 件、画面: {stats['screens']} 本、API: {stats['api']} 本、ファイル: {stats['files']} 件、資料: {stats['docs']} 件、ルートマップのルート: {stats['routes']} 本",
        f"- どの機能にも属さない: API {len(un['api'])}・画面 {len(un['screens'])}・ファイル {len(un['files'])}"
        f"（資料 {len(un['docs'])}・backend の試験 {len(un['tests'])}・E2E {len(un['e2e'])} は持ち主が決まらないだけで不合格にしない）",
        "",
    ]
    known = [p for p in data["problems"] if p["known"]]
    if known:
        lines += ["既知の例外（`feature_map.KNOWN_GAPS`。直ったら消す）:", ""]
        lines += [f"- `{p['target']}` {p['check']}: {p['reason']}" for p in known]
        lines.append("")
    for group in data["groups"]:
        rows = [f for f in data["features"] if f["group"] == group["id"]]
        if not rows:
            continue
        lines += [f"## {group['label']}", "", "| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |", "|---|---|---|---|---|---|---|---|"]
        for f in rows:
            screens = "<br>".join(f"`{s['path']}`" for s in f["screens"]) or "-"
            lines.append(f"| {_cell(f['label'])}（`{f['id']}`） | {screens} | {len(f['api'])} | {len(f['files'])} | {len(f['tests'])} | {len(f['e2e'])} | {len(f['docs'])} | {len(f['routes'])} |")
        lines.append("")
    lines += ["## 機能ごと", ""]
    for f in data["features"]:
        lines += [f"### {f['label']}（`{f['id']}`）", "", f"{GROUPS[f['group']]}。{f['summary']}", ""]
        if f["screens"]:
            lines.append("- 画面: " + "、".join(f"`{s['path']}`（`{s['file']}`）" for s in f["screens"]))
        if f["api"]:
            grouped: dict[str, int] = {}
            for row in f["api"]:
                key = "/".join(row["path"].split("/")[:3]) or "/"
                grouped[key] = grouped.get(key, 0) + 1
            lines.append(f"- API（{len(f['api'])} 本）: " + "、".join(f"`{k}`（{n}）" for k, n in sorted(grouped.items())))
        if f["files"]:
            lines.append(f"- ファイル（{len(f['files'])} 件）: " + _dirs(f["files"]))
        if f["tests"]:
            lines.append(f"- 試験（backend {len(f['tests'])} 件）: " + "、".join(f"`{Path(t).name}`" for t in f["tests"]))
        if f["e2e"]:
            lines.append(f"- E2E（{len(f['e2e'])} 件）: " + "、".join(f"`{Path(t).name}`" for t in f["e2e"]))
        if f["docs"]:
            lines.append("- 資料: " + "、".join(f"`{d}`" for d in f["docs"]))
        if f["routes"]:
            lines.append(f"- ルートマップ（{len(f['routes'])} 本）: " + "、".join(f"`{r['id']}`" for r in f["routes"]))
        lines.append("")
    lines += ["## 持ち主が決まらないもの（不合格にはしない）", ""]
    for key, title in (("docs", "資料"), ("tests", "backend の試験（`noesis` を import していない）"), ("e2e", "E2E（画面を開かず、名前でも決まらない）")):
        items = un[key]
        lines.append(f"- {title}（{len(items)}）: " + ("、".join(f"`{i}`" for i in items) or "なし"))
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    data = build()
    if "--check" in argv:
        bad = failures(data)
        for p in bad:
            print(f"不合格 {p['check']} {p['target']}: {p['detail']}")
        for p in data["problems"]:
            if p["known"]:
                print(f"既知 {p['check']} {p['target']}: {p['reason']}")
        stale = (not DOC.exists()) or DOC.read_text(encoding="utf-8") != render(data)
        if stale:
            print("不合格 doc_stale docs/FEATURE-MAP.md: 生成物が古い（`./hub.sh feature-map` で作り直す）")
        stats = data["stats"]
        known_n = len([p for p in data["problems"] if p["known"]])
        print(f"機能 {stats['features']} 件 / API {stats['api']} 本 / 既知の例外 {known_n} 件 / 新しい不合格 {len(bad) + int(stale)} 件")
        ok = not bad and not stale
        print("合格" if ok else "不合格")
        return 0 if ok else 1
    DOC.write_text(render(data), encoding="utf-8")
    print(f"wrote {DOC.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
