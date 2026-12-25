# 情報の伝達ルートの地図

**このファイルは `./hub.sh route-map` が `backend/noesis/route_map.py` から作る。手で編集しない**（試験と `./hub.sh check` が内容の一致を見る）。
新しく情報を渡す機能（外への通信・LLM の呼び出し・外部プロセス・新しい API）を作るときは、先に `route_map.py` にルートを書き、作り直す（`AGENTS.md` の「ルートマップ・機能マップを必ず参照」）。
`./hub.sh route-verify` は、地図がコードの実際（実在・守りの裏付け・地図の外の出口・LLM の入口・subprocess・認証の無い API）と合っているかを確かめる。
秘密（鍵の値）は書かない。「どこに保存されるか」だけを書く。

- ルート: 37 本（作成中 0 本）、ノード: 19 個

## 情報の流れ（段の順）

```mermaid
flowchart LR
  acquire["取得"]
  save["保存"]
  index["索引"]
  prepare["下ごしらえ"]
  extract["抽出"]
  aggregate["集計"]
  search["検索"]
  screen["画面"]
  sync["同期（横）"]
  ops["運用（横）"]
  acquire --> save --> index --> prepare --> extract --> aggregate --> search --> screen
  save -.-> sync
  sync -.-> search
  ops -.-> save
```

| 段 | 中の処理 | ルート | 背景の仕事 |
|---|---|---|---|
| 取得 | 期限の来た取得先だけを取る。本文・画像は上限つきで後から | `fetch-feeds` `fetch-bodies` `fetch-images` `fetch-probe` | `service.news_loop` |
| 保存 | 単一の書き手がまとめて書く。変更の記録（change_log・repl_log）は trigger が付ける。中身が同じ取り直しは書かず、最後に見た時刻を store.seen_since がメモリに持つ | `link-write` `store-writer` `store-secrets` `store-knowledge` | `writer._loop` |
| 索引 | 全文検索は trigger が控え（news_fts_dirty）、確定の直前に searchindex.drain が 1 回だけ入れ直す（ルートは無く、保存の中で動く）。出来事の鍵の表 event_fts_keys（同期しない）も trigger が付ける | - | `maintenance.loop` |
| 下ごしらえ | 取った後の仕事（画像・一言要約・下ごしらえ・訳）。取得とは切り離した背景の 1 本（service._drain）で、取得の応答は待たせない | `fetch-translate-model` | `service._drain` `main._tiers_ready` |
| 抽出 | 要素・関係・測定・出来事の要約の取り出し（規則と、入口 llm.complete を通る LLM） | `link-atlas` `fetch-wikidata` `llm-callers` `llm-openrouter` `llm-gateway` `llm-trial` | `analysis.loop` |
| 集計 | 分析の集計（ana_*。語の集計だけは同期せず、写しも届いた記事から自分で作る）・出来事のまとめ（鍵の表で見比べる相手を絞る）・傾向・知識カード。期限の切れた集計の行は写しが自分で消し、墓標を配らない | - | `main._analytics_ready` |
| 検索 | 全文検索・知識の分野の検索・検索の道具（読むだけ） | `ui-api-knowledge` `link-read` | - |
| 画面 | 画面の配信と閲覧・操作 | `ui-browser` `ui-auth` `ui-api-news` | - |
| 同期（横） | 正本→写し。同期の記録は、生きている写し全部が受け取って 1 日たつと消える（replication.trim・6 時間ごと）。分かれた 2 台の突き合わせ（replication_merge）が読む表の記録は、墓標の保ち（90 日）まで残す | `peer-link` `peer-serve` | `replica.loop` `peer.loop` `replication_switch.loop` |
| 運用（横） | つなぎ・掲示板・更新・バックアップ・診断・負荷の計測 | `ui-api-admin` `link-pair` `link-ai` `link-board` `board-view` `link-skills` `link-secret` `update-check` `update-install` `update-auto-linux` `store-migration` `store-backup` `lan-discovery` `qnap-machine` `store-load` | `main.sampler` `loadlog.loop` `updater.loop` `autoupdate.loop` `board.reaper_loop` `qnap_machine.loop` |

## 背景の仕事

| 段 | 関数 | 周期 | 書く表・ファイル | すること | 止める設定 |
|---|---|---|---|---|---|
| 取得 | `service.news_loop` | 1 分（起動 1 分後から） | news_items・news_fetch_log・documents・station_weeks・news_digests | 期限の来た取得先の取得・1 日 1 回の優先度・connector・ニュースステーション・まとめ | NOESIS_AUTO=0・お休みモード |
| 保存 | `writer._loop` | まとめ書きの間隔（設定）。整理は 6 時間ごと | news DB の全部・change_log・repl_log・event_fts_keys・jobs | 単一の書き手（スレッド）。整理: 墓標・受け取り済みの同期の記録・古い鍵・終わった仕事 | 停止の合図（最後に必ず書く） |
| 索引 | `maintenance.loop` | 1 分（起動 90 秒後から） | news_fts・news_cold・news_body・news_translation・バックアップ | 訳のモデルの解放・バックアップ・索引の作り直し・圧縮・保持の段下げ・本文・訳 | NOESIS_AUTO=0・写しはバックアップだけ・お休みモード |
| 下ごしらえ | `service._drain` | 取得のあと（同時に 1 本） | news_items・entities・article_entities・relationships・claims・measurements・events・entity_cards・trend_notes | 画像 → 一言要約 → 下ごしらえ（拾い直し・漏れの問い直し）→ 測定 → 数値 → 出来事の要約 → 知識の整理 → 傾向 | 取得が無ければ起きない（停止の合図で取り消す） |
| 下ごしらえ | `main._tiers_ready` | 起動の 1 回 | documents | 既存のニュースの文書を L1〜L3 の段へ当てはめる（冪等） | 写しでは何もしない |
| 抽出 | `analysis.loop` | 5 分（起動 2 分後から） | entities・article_entities・relationships・claims | ゲートウェイが空いたとき、取り出しをまとめて | NOESIS_AUTO=0・分析の取り出しの切・お休みモード |
| 集計 | `main._analytics_ready` | 起動の 1 回 | ana_* | 集計の表が無ければ作る | 写しでは何もしない |
| 同期（横） | `replica.loop` | 追いついていれば 15 秒・失敗は 30 秒〜5 分 | news DB の全部（写し） | 写しを正本へ追いつかせる・期限の切れた集計を自分で消す | NOESIS_AUTO=0（NOESIS_PEER_LOOPS=1 なら動く）・写しでなければ何もしない |
| 同期（横） | `peer.loop` | 設定の間隔（既定 15 分） | 知識の分野の DB・設定・負荷の DB | 相手との同期 | NOESIS_AUTO=0（NOESIS_PEER_LOOPS=1 なら動く）・設定 peer・お休みモード |
| 同期（横） | `replication_switch.loop` | 15 秒（刈り込みは 1 日） | replication.json ほか | 予定した切り替え・自動の昇格・戻ったときの突き合わせ | NOESIS_AUTO=0（NOESIS_PEER_LOOPS=1 なら動く） |
| 運用（横） | `main.sampler` | 5 分 | メモリだけ | メモリ・I/O の測定の点 | なし（読むだけ） |
| 運用（横） | `loadlog.loop` | 1 分（設定の間隔） | 負荷の DB | 負荷の計測 | NOESIS_AUTO=0（NOESIS_PEER_LOOPS=1 なら動く）・設定 load.enabled |
| 運用（横） | `updater.loop` | check_minutes（既定 10 分） | 更新の状態ファイル | 新しい版の確認 | NOESIS_AUTO=0・お休みモード |
| 運用（横） | `autoupdate.loop` | 5 分 | 自動更新の状態ファイル | 暇なときに確認ずみの版を入れる | NOESIS_AUTO=0・自動更新の切 |
| 運用（横） | `board.reaper_loop` | 30 秒 | board_tasks・board_posts | 期限切れの取得の回収（回収する物が無ければ書かない） | NOESIS_AUTO=0（NOESIS_PEER_LOOPS=1 なら動く）・写しでは何もしない |
| 運用（横） | `qnap_machine.loop` | 15 分（30 秒ごとに見る） | 負荷の DB・QNAP の状態ファイル | QNAP の機械の計測の同期 | NOESIS_AUTO=0（NOESIS_PEER_LOOPS=1 なら動く）・つないでいなければ何もしない |

## 検証の結果（`./hub.sh route-verify`）

- 検査 571 件: 合格 571・既知の不合格 0・新しい不合格 0
- 守りなしのルート: なし

| 検査 | 合格 | 既知の不合格 | 新しい不合格 |
|---|---|---|---|
| `api_auth` | 265 | 0 | 0 |
| `api_auth_public` | 5 | 0 | 0 |
| `api_call` | 22 | 0 | 0 |
| `egress_guarded` | 9 | 0 | 0 |
| `guard` | 98 | 0 | 0 |
| `llm_caller_on_map` | 12 | 0 | 0 |
| `llm_purpose_exists` | 8 | 0 | 0 |
| `loop` | 16 | 0 | 0 |
| `owner_exists` | 135 | 0 | 0 |
| `subprocess_in_proc` | 1 | 0 | 0 |

## 守りの印（guards）

| 印 | 意味 |
|---|---|
| `auth` | ログイン（session）・API トークンが要る（認証の依存: current_user・read_user・link_user・require_admin） |
| `admin` | 管理者のログイン（session）だけ。API トークンは通さない（require_admin） |
| `link_token` | つないだ ControlDeck の連携トークン（scope=link）だけが書ける（link_user） |
| `read_token` | 読むだけの API。session か読み取りのトークン（read_user。副作用のある API には付けない） |
| `same_origin` | 書き込みは同じオリジンからだけ（CSRF 対策。auth._same_origin） |
| `rate_limit` | 総当たりの制限（番号の間違い回数・同じ IP の回数） |
| `ssrf_guard` | 出口の検査（名前解決 → 全アドレスを検査 → 検査済みの IP へ接続。内部・メタデータへは出ない。egress の関所） |
| `lan_only` | 設定した LAN の機器だけ（egress.lan_client。私的・ループバックは通し、メタデータは通さない。URL は設定の値だけ） |
| `robots` | robots.txt を守る・ロボット確認はすり抜けない |
| `budget` | 回数・件数・通信量・時間の上限（1 日・1 分・1 回） |
| `vault` | 守る資料（金庫）は LLM へ渡さない（knowledge/guard の入口の検査） |
| `no_secrets` | 鍵・トークンの値をログ・画面・応答に出さない（secretbox で暗号化して保存・0600） |
| `path_check` | パスの検証（許した置き場の外へ出さない） |
| `signature` | 署名の検査（Ed25519。Release の manifest） |
| `loopback` | 同じ機械（127.0.0.1）の中だけ |
| `approval` | 利用者の操作・設定（切り替え・番号の確認・指紋の目視）が要る |

## 段ごとのルート

### 取得（4 本）

```mermaid
flowchart LR
  web["公開インターネット（RSS・Web・API）"]
  news["ニュース・分析（記事の DB）"]
  backend["Noesis の API（FastAPI）"]
  web -->|"fetch-feeds (egress)"| news
  web -->|"fetch-bodies (egress)"| news
  web -->|"fetch-images (egress)"| news
  web -->|"fetch-probe (egress)"| backend
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `fetch-feeds` | 公開インターネット（RSS・Web・API） | ニュース・分析（記事の DB） | egress | ニュースの収集（RSS・GitHub・Codeberg・Hacker News・Discourse・Reddit・Sitemap・connector の API・arXiv の RSS と公式 API）。1 分の巡回が期限の来た取得先だけ取る | `ssrf_guard` `robots` `budget` | `backend/noesis/sources.py`<br>`backend/noesis/arxiv.py`<br>`backend/noesis/connectors.py`<br>`backend/noesis/conn_impl.py`<br>`backend/noesis/conn_v08.py`<br>`backend/noesis/net.py`<br>`backend/noesis/polling.py`<br>`backend/noesis/priority.py`<br>`backend/noesis/politeness.py`<br>`backend/noesis/sitemap_discover.py`<br>`backend/noesis/service.py` | 取得は net.get の 1 か所（egress.guarded_client）。https・大きさと時間の上限・リダイレクトは各段を検査。取得先ごとに礼儀（間隔・Crawl-delay・ETag）。有料のソースは入れない |
| `fetch-bodies` | 公開インターネット（RSS・Web・API） | ニュース・分析（記事の DB） | egress | 記事の本文の取得（1 分・1 日の上限。robots を守る） | `ssrf_guard` `robots` `budget` | `backend/noesis/bodies.py` | リダイレクト先のホストの robots も見る |
| `fetch-images` | 公開インターネット（RSS・Web・API） | ニュース・分析（記事の DB） | egress | 画像の無い記事の og:image（取り込み済みの Google ニュース経由の記事は、通信なしで解ける古い形式の URL だけ元の記事へ。news.google.com へは接続しない） | `ssrf_guard` `budget` | `backend/noesis/images.py`<br>`backend/noesis/gnews.py` | 新しく入った記事だけ・1 回の件数と時間に上限。取った後の仕事（背景の 1 本 service._drain）の中で動き、取得の応答は待たせない |
| `fetch-probe` | 公開インターネット（RSS・Web・API） | Noesis の API（FastAPI） | egress | 利用者が押したときの、任意のサイトの通信確認・RSS の発見・一覧の巡回 | `ssrf_guard` `robots` `approval` `admin` | `backend/noesis/probe.py`<br>`backend/noesis/router.py` | ログインが要る・ロボット確認のサイトはすり抜けず理由を言って止まる |

### 保存（4 本）

```mermaid
flowchart LR
  controldeck["つないだ ControlDeck"]
  backend["Noesis の API（FastAPI）"]
  data_files["データの置き場（SQLite・設定・バックアップ）"]
  secret_store["鍵の保存（暗号化・0600）"]
  knowledge["知識の分野（公開・金庫）"]
  controldeck -->|"link-write (api)"| backend
  backend -->|"store-writer (file)"| data_files
  backend -->|"store-secrets (file)"| secret_store
  backend -->|"store-knowledge (file)"| knowledge
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `link-write` | つないだ ControlDeck | Noesis の API（FastAPI） | api | 借りた仕事の返却・生成物の送り込み・知識の分野への書き込み（連携トークン scope=link だけ） | `link_token` `vault` | `backend/noesis/link_router.py`<br>`backend/noesis/knowledge_router.py` | 管理の API には入れない。知識への書き込みは store-knowledge（入口 1 本） |
| `store-writer` | Noesis の API（FastAPI） | データの置き場（SQLite・設定・バックアップ） | file | 記事・設定・認証の DB への書き込み（Write Coordinator の単一の書き手）。全文検索の索引・出来事の鍵の表・変更の記録も同じ書き込みの中で更新する | `path_check` | `backend/noesis/writer.py`<br>`backend/noesis/db.py`<br>`backend/noesis/config.py`<br>`backend/noesis/filecache.py` | データの置き場は NOESIS_DATA。まとめ書きの間隔は設定で選ぶ（5 分・15 分・30 分・1 時間〔既定〕・3・6・12・24 時間）と、溜まった件数・量の上限。強制終了では最大その間隔の分が戻る（SIGTERM では必ず書く）。小さな設定ファイルは変わるまでメモリから読む（filecache.py）。全文検索の索引は trigger が控え（news_fts_dirty）、確定の直前に searchindex.drain が 1 回だけ入れ直す。出来事のまとめは鍵の表 event_fts_keys（同期しない）で見比べる相手を絞る。期限の切れた集計の行は写しが自分で消す（墓標を配らない: replication.expire・analytics.expire_replica） |
| `store-secrets` | Noesis の API（FastAPI） | 鍵の保存（暗号化・0600） | file | 鍵（OpenRouter・ゲートウェイ・connector・ControlDeck の公開鍵）の保存と読み出し | `no_secrets` | `backend/noesis/secretbox.py` | AES-256-GCM・名前を認証付きの追加データに入れる。外へ返すのは「入っているか」だけ |
| `store-knowledge` | Noesis の API（FastAPI） | 知識の分野（公開・金庫） | file | 知識の分野の DB への書き込み。画面・ControlDeck・相手の Noesis のどれからも intake の入口 1 本（金庫の分野は別の DB） | `vault` `path_check` | `backend/noesis/knowledge/intake.py`<br>`backend/noesis/knowledge/shardstore.py`<br>`backend/noesis/knowledge/pool.py`<br>`backend/noesis/knowledge/registry.py` | 金庫の DB を開く道は pool.acquire だけ（Scope.vault が要る）。全文検索の索引は bigram の 1 つ（shardstore の docs_bi・chunks_bi。書くのは intake 経由だけ） |

### 下ごしらえ（1 本）

```mermaid
flowchart LR
  web["公開インターネット（RSS・Web・API）"]
  data_files["データの置き場（SQLite・設定・バックアップ）"]
  web -->|"fetch-translate-model (egress)"| data_files
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `fetch-translate-model` | 公開インターネット（RSS・Web・API） | データの置き場（SQLite・設定・バックアップ） | egress | 軽い翻訳（QuickMT）のモデルの取得（初回だけ） | `ssrf_guard` `budget` `path_check` | `backend/noesis/translate.py` | 取得は egress.guarded_client。置き場の中だけへ書く |

### 抽出（6 本）

```mermaid
flowchart LR
  controldeck["つないだ ControlDeck"]
  knowledge["知識の分野（公開・金庫）"]
  wikidata["Wikidata"]
  news["ニュース・分析（記事の DB）"]
  llm_core["LLM の入口（llm.py）"]
  openrouter["OpenRouter（外部の LLM）"]
  gateway["ControlDeck の LLM ゲートウェイ（LAN）"]
  cli["CLI（hub.sh）"]
  controldeck -->|"link-atlas (api)"| knowledge
  wikidata -->|"fetch-wikidata (egress)"| news
  news -->|"llm-callers (llm)"| llm_core
  llm_core -->|"llm-openrouter (egress)"| openrouter
  llm_core -->|"llm-gateway (egress)"| gateway
  cli -->|"llm-trial (llm)"| llm_core
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `link-atlas` | つないだ ControlDeck | 知識の分野（公開・金庫） | api | Knowledge Atlas（概念の入口）の読み書き: 概念の札・辞書の引き。engineering・software の文書の断片を概念へ結ぶ（POST /atlas/mentions）。国会図書館（NDL）専用の部分（2026-12-13）と、呼び手の無い分野の木・分野の概念・名前の提案（2026-12-25）は削除した | `link_token` `budget` `no_secrets` | `backend/noesis/atlas_router.py`<br>`backend/noesis/atlas.py`<br>`backend/noesis/concept_dict.py` | 連携の鍵（scope=link）だけ。session・読み取りのトークンは 403。結びの引用 quote はチャンクの原文にあるものだけ受ける。書き戻しは冪等・版つき。概念の辞書（2026-12-11・計画 §14）: POST /atlas/concepts/bulk〔500 件まで・冪等・QID→題→名寄せの順で結ぶ・新しい概念は公開・AI 可・既存の機密は緩めない・CC BY-SA 4.0 の行だけ〕と GET /atlas/concepts/lookup〔旧字体の寄せ・公開の概念だけ〕。書き込みは writer を通す |
| `fetch-wikidata` | Wikidata | ニュース・分析（記事の DB） | egress | 名寄せの候補の問い合わせ（Wikidata の Action API。読むだけ・認証なし） | `ssrf_guard` `budget` | `backend/noesis/wikidata.py`<br>`backend/noesis/auto_resolve.py` | 夜の仕事の回数に上限。通信は net.get |
| `llm-callers` | ニュース・分析（記事の DB） | LLM の入口（llm.py） | llm | 下ごしらえ・要約・まとめ・ニュースステーション（分野ごとに 1 回・用途 digest）・知識カード・傾向・イベント・名寄せ・数値の取り出し（用途ごとに 1 日の割り当て） | `budget` `vault` | `backend/noesis/prep.py`<br>`backend/noesis/gist.py`<br>`backend/noesis/digest.py`<br>`backend/noesis/kg_job.py`<br>`backend/noesis/trend.py`<br>`backend/noesis/event_llm.py`<br>`backend/noesis/station.py`<br>`backend/noesis/auto_resolve.py`<br>`backend/noesis/numeric.py`<br>`backend/noesis/llm_task.py`<br>`backend/noesis/analysis.py`<br>`backend/noesis/llm.py` | LLM の呼び出しの入口は llm.complete の 1 つ（用途・回数の台帳・1 分の上限・金庫の検査を通る）。分析用の取り出し（analysis.py。①取り出し・②関係を重く見た取り出し・③全文での判定のすべて）はゲートウェイ専用の llm.analysis_complete（金庫の検査は通る。OpenRouter の台帳には数えず、自分の同時数 parallel で抑える）。呼ぶファイルはここに載せる（route_verify が見る） |
| `llm-openrouter` | LLM の入口（llm.py） | OpenRouter（外部の LLM） | egress | OpenRouter の chat completions（記事の題・抜粋・出どころだけ。公開情報） | `ssrf_guard` `budget` `vault` `no_secrets` | `backend/noesis/llm.py`<br>`backend/noesis/llm_models.py` | 出口は egress.guarded_client。鍵は secretbox から開いてここだけで使う（応答・ログ・例外に出さない）。1 日 800 回・用途ごとの割り当て・1 分 15 回 |
| `llm-gateway` | LLM の入口（llm.py） | ControlDeck の LLM ゲートウェイ（LAN） | egress | ControlDeck のゲートウェイ（OpenAI 互換。設定の URL・モデル名 gateway:<名前>） | `lan_only` `budget` `vault` `no_secrets` | `backend/noesis/llm.py`<br>`backend/noesis/llm_models.py` | 出口は egress.lan_client（私的・ループバックは通し、メタデータは通さない。URL は設定の値だけ）。1 分の上限・同時 1 本・つながらないと順番から外す。要求にはすべて X-LLM-Priority: background を付ける。分析用の取り出し（analysis.py）は /status（GET）と /models/<名前>/load（POST）も同じ出口で呼び、1 分の上限・同時 1 本の外で自分の同時数（既定 8）を持つ。前景が来たら新しい塊を送らず譲る |
| `llm-trial` | CLI（hub.sh） | LLM の入口（llm.py） | llm | 評価の CLI（llm-try・numeric-try）。台帳に数えず・何も書かない | `vault` `budget` `no_secrets` | `backend/noesis/llm_try.py`<br>`backend/noesis/numeric_try.py`<br>`backend/noesis/cli.py` | 入口は llm.trial_complete（金庫の検査・1 プロセス 400 回の上限）。鍵は環境変数 NOESIS_LLM_TRY_KEY だけ |

### 検索（2 本）

```mermaid
flowchart LR
  frontend["画面（frontend / React）"]
  knowledge["知識の分野（公開・金庫）"]
  controldeck["つないだ ControlDeck"]
  news["ニュース・分析（記事の DB）"]
  frontend -->|"ui-api-knowledge (api)"| knowledge
  controldeck -->|"link-read (api)"| news
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `ui-api-knowledge` | 画面（frontend / React） | 知識の分野（公開・金庫） | api | 知識の分野の検索・文書・分野の管理の API（金庫は本人のログインか vault のトークンだけ） | `auth` `same_origin` `vault` | `backend/noesis/knowledge_router.py`<br>`backend/noesis/knowledge/access.py` | 書き込みは store-knowledge（入口 1 本）。金庫は include_vault の明示と権限が要る |
| `link-read` | つないだ ControlDeck | ニュース・分析（記事の DB） | api | ControlDeck の読み取り: 変更の配り（/changes）・状態・記事・イベント・Things・知識グラフ・検索の道具・調査・知識の分野の写しと検索（トークンの範囲だけ。既定は公開） | `read_token` `auth` `budget` | `backend/noesis/link_router.py`<br>`backend/noesis/retrieval_router.py`<br>`backend/noesis/rcache.py`<br>`backend/noesis/changes.py` | 呼ばれる API は下の「ControlDeck が読みに来る API」（route_verify が実在を確かめる）。金庫は vault スコープのトークンだけ。検索の道具は時間（budget_ms）・件数の上限つきで LLM と外への取得なし。記事 1 件は区分の範囲の外・出来事・宛先つきを 404 にする（区別しない）。/changes の kinds は items・entities・events（辺 rels の配りは 2026-12-25 にやめた。名指しされても空） |

### 画面（3 本）

```mermaid
flowchart LR
  user["利用者（ブラウザ・iPhone）"]
  frontend["画面（frontend / React）"]
  backend["Noesis の API（FastAPI）"]
  news["ニュース・分析（記事の DB）"]
  user -->|"ui-browser (api)"| frontend
  frontend -->|"ui-auth (api)"| backend
  frontend -->|"ui-api-news (api)"| news
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `ui-browser` | 利用者（ブラウザ・iPhone） | 画面（frontend / React） | api | 画面の配信（build した React。/api 以外は index.html）と、ヘルス（health）。ログインの状態の確認（auth/status） | `path_check` | `backend/noesis/main.py` | 静的ファイルは resolve() して配る場所の中かを確かめる。health は認証なし・中身を出さない |
| `ui-auth` | 画面（frontend / React） | Noesis の API（FastAPI） | api | 最初の管理者・ログイン・ログアウト・API トークンの管理（ControlDeck 用） | `rate_limit` `no_secrets` `same_origin` `admin` | `backend/noesis/auth_router.py`<br>`backend/noesis/auth.py` | パスワードはハッシュ。トークンは作ったときに 1 回だけ見せ、保存はハッシュ。最初の管理者は一回限りの番号（data の置き場のファイル）が要る |
| `ui-api-news` | 画面（frontend / React） | ニュース・分析（記事の DB） | api | ニュース・分析・イベント・Things・知識グラフ（検索の起点と隣を含む）・ウォッチ・翻訳の閲覧と操作 | `auth` `same_origin` | `backend/noesis/router.py`<br>`backend/noesis/analytics_router.py`<br>`backend/noesis/events_router.py`<br>`backend/noesis/station_router.py`<br>`backend/noesis/entities_router.py`<br>`backend/noesis/things_router.py`<br>`backend/noesis/kg_router.py`<br>`backend/noesis/watch_router.py`<br>`backend/noesis/translate_router.py` | 設定の変更・書き込みは admin。トークンは読み取りだけ（auth.current_user）。物 1 件は GET /things/{id}（旧い名前 GET /entities/{id} は同じ関数で、ControlDeck が呼ぶので残す）・カードは GET /things/{id}/card だけ。話題のランキング GET /events/ranking は読むだけ（LLM なし）。表示・開いた記録 POST /events/seen は link_user（つないだ ControlDeck の鍵だけ）で news_actions に view/open をまとめ書き（1 回 100 件まで・好みの計算には view を入れない） |

### 同期（横）（2 本）

```mermaid
flowchart LR
  backend["Noesis の API（FastAPI）"]
  noesis_peer["別の Noesis（データリンク）"]
  news["ニュース・分析（記事の DB）"]
  backend -->|"peer-link (egress)"| noesis_peer
  noesis_peer -->|"peer-serve (api)"| news
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `peer-link` | Noesis の API（FastAPI） | 別の Noesis（データリンク） | egress | Noesis 同士のデータリンクの追う側: 正本から取り込み（ニュースの DB・知識の分野・設定・負荷の点）、写しで押した操作と役割の切り替えは POST で送る | `lan_only` `approval` `no_secrets` `ssrf_guard` | `backend/noesis/peer.py`<br>`backend/noesis/peer_router.py`<br>`backend/noesis/replica.py`<br>`backend/noesis/replication_files.py`<br>`backend/noesis/outbox.py`<br>`backend/noesis/replication_switch.py`<br>`backend/noesis/replication_merge.py`<br>`backend/noesis/config_merge.py`<br>`backend/noesis/settings_share.py` | 出口は egress.lan_sync_client（同期版の LAN の関所。メタデータは通さない）。トークンは secretbox（peer_token）。データの向きは正本→写し。写しで押した操作だけは送り箱（outbox.py）から正本の POST /replication/ops へ（表にある操作だけ）。ニュースの DB は replica.py が同じ DB・同じ id で取り込む（1 ページ = 1 トランザクション・全部の取り直しは受け取り→確かめ→差し替え）。知識の分野は store-knowledge の入口を通す。役割の切り替え（replication_switch.py）も同じ関所・同じ鍵で相手の /replication/*（info・hello・switch/*・yield・diverged・demote・prefer）を呼ぶ。分かれた分の足し方は replication_merge.py（自然な鍵・冪等）。取得先・詳細設定は項目ごとに合わせ（config_merge.py）、settings.json は共有の項目だけ配る（settings_share.py。docs/REPLICATION.md 4.5）。写しは訳さず正本へ頼む（4.6）。受ける側の守りは peer-serve |
| `peer-serve` | 別の Noesis（データリンク） | ニュース・分析（記事の DB） | api | 正本の側: 追う側の Noesis への読み取り（/load/samples・/replication/*・知識の分野の /changes?shard=）と、表にある操作の受け付け（POST /replication/ops・役割の切り替え） | `read_token` `auth` | `backend/noesis/load_router.py`<br>`backend/noesis/link_router.py`<br>`backend/noesis/replication_router.py`<br>`backend/noesis/replication_files.py`<br>`backend/noesis/replication.py`<br>`backend/noesis/replication_ops.py`<br>`backend/noesis/replication_switch.py`<br>`backend/noesis/replication_merge.py` | つなぐ番号は ControlDeck と同じ仕組み（link-pair）。点には URL・記事の中身・鍵を含めない。/replication/* は peer_user（scope=peer。GET /replication/status だけは scope=link も読める。読むだけで役割を変えない）。許された区分の外の行・それを指す行は中身を出さず delete で渡し、全部の取り直しの写真は同じ決まりで消した版（replication.build_snapshot）。写しには配らない（409）。同期の記録（repl_log）は写し全部が受け取って 1 日たった分を消す（replication.trim・6 時間ごと）。切り替えの間の書き込みは WriteFence で止め、許されない区分の行を持つ正本は切り替えを断る。/replication/ops は通常の API へプロセスの中で通し（起動ごとの合言葉。外からは偽造できない）、repl_applied_ops で同じ id を 2 回当てない |

### 運用（横）（15 本）

```mermaid
flowchart LR
  frontend["画面（frontend / React）"]
  backend["Noesis の API（FastAPI）"]
  controldeck["つないだ ControlDeck"]
  user["利用者（ブラウザ・iPhone）"]
  secret_store["鍵の保存（暗号化・0600）"]
  github["GitHub（Release・API）"]
  installer["QPKG のインストーラー（ホストの sh）"]
  data_files["データの置き場（SQLite・設定・バックアップ）"]
  lan["LAN の ControlDeck（発見）"]
  qnap_machine["QNAP の機械（QnapAssistant の /api/remote）"]
  frontend -->|"ui-api-admin (api)"| backend
  controldeck -->|"link-pair (api)"| backend
  controldeck -->|"link-ai (api)"| backend
  controldeck -->|"link-board (api)"| backend
  user -->|"board-view (api)"| backend
  controldeck -->|"link-skills (api)"| backend
  controldeck -->|"link-secret (file)"| secret_store
  github -->|"update-check (egress)"| backend
  backend -->|"update-install (subprocess)"| installer
  github -->|"update-auto-linux (subprocess)"| backend
  frontend -->|"store-migration (file)"| data_files
  backend -->|"store-backup (file)"| data_files
  lan -->|"lan-discovery (udp)"| backend
  backend -->|"qnap-machine (egress)"| qnap_machine
  backend -->|"store-load (file)"| data_files
```

| id | from | to | channel | 流れるもの | guards | owner | 備考 |
|---|---|---|---|---|---|---|---|
| `ui-api-admin` | 画面（frontend / React） | Noesis の API（FastAPI） | api | 診断・更新・データの移行（書き出し・取り込み）・設定・Noesis 同士のつなぎ（追う側の操作）・負荷の要約 | `admin` `same_origin` `path_check` | `backend/noesis/diag_router.py`<br>`backend/noesis/update_router.py`<br>`backend/noesis/migration_router.py`<br>`backend/noesis/backup_router.py`<br>`backend/noesis/connectors_router.py`<br>`backend/noesis/route_map_api.py`<br>`backend/noesis/peer_router.py`<br>`backend/noesis/load_router.py`<br>`backend/noesis/qnap_router.py` | 管理者（session）だけ。診断は鍵・URL の秘密を含めない。ルートマップ・機能マップの API（route_map_api.py）もここ |
| `link-pair` | つないだ ControlDeck | Noesis の API（FastAPI） | api | つなぐ番号の受け付け（POST /link/pair。認証なし） | `rate_limit` `approval` | `backend/noesis/link_router.py`<br>`backend/noesis/link.py` | 番号は 6 桁・10 分・1 回だけ・メモリだけ。同じ番号の間違い 5 回で無効・同じ IP は 10 分に 8 回で 429。管理者が画面で番号を出したときだけ受ける |
| `link-ai` | つないだ ControlDeck | Noesis の API（FastAPI） | api | AI の作業の入切と行き先（GET・PUT /link/ai）と、この Noesis だけに発行されたゲートウェイの鍵（封じて POST /link/secret） | `link_token` | `backend/noesis/link_router.py`<br>`backend/noesis/ai_tasks.py`<br>`backend/noesis/link.py` | 変えられるのは ai_tasks.apply の項目だけ。鍵の本文は返さない。管理者の画面は同じ中身を /ai（session）で使う |
| `link-board` | つないだ ControlDeck | Noesis の API（FastAPI） | api | 分散の掲示板（段 1）: 書き込み（送り箱の束・冪等）・読み取り・仕事の取得（claim・取得の番号＝世代<<32｜回数・期限の延長・手放す・関門の合否）。書くのは正本だけ（写し・切り替え中の新しい取得は 409） | `link_token` `no_secrets` `approval` | `backend/noesis/board_router.py`<br>`backend/noesis/board.py`<br>`backend/noesis/board_guard.py`<br>`backend/noesis/pitfalls.py` | 機械の名前は連携トークンから決める。区分が public でない・分からない書き込みと秘密らしい値は断り、指示らしい文は隔離（読み手へ返さない・捨てない）。完了は gate の権限だけ・板の中の承認の文は無効。心拍は保存しない。表は news DB（複製の対象）。段 2 のつまずきの台帳は stumble の書き込み（生の記録）を指紋で畳んだ整理の層（別の表なし・メモリ・新しい行だけ足す。GET /board/pitfalls は指紋・ファイル・症状で引く・結果は信頼しない資料） |
| `board-view` | 利用者（ブラウザ・iPhone） | Noesis の API（FastAPI） | api | 掲示板の画面（管理者）: スレッド・仕事・機械・板の健康を読む／人が質問に答える・仕事を閉じる・期限を延ばす。人の答えが要る質問と期限切れ・隔離は診断の要対応（既存の通知）へ | `admin` `no_secrets` `approval` | `backend/noesis/board_router.py`<br>`backend/noesis/board_view.py`<br>`backend/noesis/board_guard.py`<br>`backend/noesis/diagnostics.py` | 管理者の session だけ（機械の鍵では入れない）。人の答えも秘密らしい値は断る。操作は正本だけ（写しは 409）。機械の最後に見た時刻・断った数はメモリだけ（QNAP の読み書き最小）。通知は新しい経路を作らず診断の要対応に乗せる |
| `link-skills` | つないだ ControlDeck | Noesis の API（FastAPI） | api | スキルの台帳（段 3）: 版・出どころ・検査の結果・許可・評価の記録を Noesis に置く（変えた分だけの書き込み・rev の比較）。使った記録は板の skill_use を使う（新しい道を作らない）。書くのは正本だけ | `link_token` `no_secrets` `approval` | `backend/noesis/skills_router.py`<br>`backend/noesis/skills.py`<br>`backend/noesis/board_guard.py` | 台帳へ書くのは skills の権限のある機械だけ（管理者が与える）。秘密らしい値は断る。ダウンロードしたスキルの同じ版の中身は変えられない。スキルの本文・検査の箱・配り・外への通信の許可リストの強制は ControlDeck の手元に残る |
| `link-secret` | つないだ ControlDeck | 鍵の保存（暗号化・0600） | file | ControlDeck が封じて渡す鍵（X25519 で封じた形だけが流れる）。あわせて ControlDeck が知らせる自分の画面の URL（POST /link/ui-url・http/https の形だけ・相手ごとに link_peers.ui_url へ。探す →「たずねる」の行き先。GET /link/ask-target） | `link_token` `no_secrets` | `backend/noesis/link.py`<br>`backend/noesis/secretbox.py` | 受け取った鍵は secretbox に暗号化して保存。応答・ログには出さない |
| `update-check` | GitHub（Release・API） | Noesis の API（FastAPI） | egress | 新しい Release の確認（GitHub API・1 時間に 1 回〔ETag〕と手動）と、署名つきの取得 | `ssrf_guard` `signature` `budget` `path_check` | `backend/noesis/updater.py`<br>`backend/noesis/release_key.py` | https・github.com と配布のホストだけ・300MB まで・リダイレクトは各段を検査。manifest を Ed25519 で検査してから入れる |
| `update-install` | Noesis の API（FastAPI） | QPKG のインストーラー（ホストの sh） | subprocess | QPKG のインストーラーを新しいセッションの子として流す（入れる・前の版へ戻す） | `admin` `signature` `path_check` `approval` | `backend/noesis/proc.py`<br>`backend/noesis/updater.py`<br>`backend/noesis/update_router.py`<br>`backend/noesis/autoupdate.py` | subprocess を使うのは proc.py だけ。起こせる命令は許した 1 つ（台本は固定・入力は引数）。取得物の置き場の外は使わない・お休み中は入れない。自動更新（暇なときだけ・同じ版は 1 回・失敗は戻して保留）も同じ道を通る |
| `update-auto-linux` | GitHub（Release・API） | Noesis の API（FastAPI） | subprocess | Linux（git の checkout）の自動更新: git fetch --tags → タグへ detach → pip（オフライン）→ npm run build → 切り離した見張りで再起動・health の確認・失敗なら戻す | `path_check` `approval` | `backend/noesis/proc.py`<br>`backend/noesis/autoupdate.py` | 命令は proc.run_allowed の決まった形だけ（git・pip・npm・systemd-run。shell=True なし）。外への取得は git fetch（origin）だけ。手元に変更・作業ブランチ・未 push があれば何もしない |
| `store-migration` | 画面（frontend / React） | データの置き場（SQLite・設定・バックアップ） | file | データの書き出し・取り込み（全データごと別の機械へ） | `admin` `path_check` `no_secrets` | `backend/noesis/migration.py`<br>`backend/noesis/migration_router.py`<br>`backend/noesis/portability.py` | 鍵を含めるかは利用者が選ぶ。取り込みは予約して再起動で適用・適用前に戻せる写しを取る |
| `store-backup` | Noesis の API（FastAPI） | データの置き場（SQLite・設定・バックアップ） | file | 世代のバックアップ（data_dir の DB を backup API で写し、別のディスクの tar.gz へ。戻す試験・戻す予約） | `admin` `path_check` `no_secrets` | `backend/noesis/backup.py`<br>`backend/noesis/backup_router.py`<br>`backend/noesis/migration.py` | 置き場はデータの置き場の外だけ（resolve で検査）。保守の巡回の 1 日 1 回・休止中は動かない。鍵を含む世代は 0600・フォルダ 0700。診断は状態ファイルだけ読む |
| `lan-discovery` | LAN の ControlDeck（発見） | Noesis の API（FastAPI） | udp | LAN の ControlDeck の「探す」への応答（UDP 8790。LAN に出しているときだけ起こす） | `loopback` `approval` | `backend/noesis/discovery.py`<br>`backend/noesis/hubconf.py` | 待ち受けが 127.0.0.1 のままなら何も起こさない。応答に鍵・記事は載せない（URL と指紋だけ） |
| `qnap-machine` | Noesis の API（FastAPI） | QNAP の機械（QnapAssistant の /api/remote） | egress | QNAP の機械（QnapAssistant）の操作・計測・同期（負荷とデータは GET だけ。token の要る書く道は つなぐ POST /api/remote/pair と、管理者が確認した更新の POST /api/remote/update の 2 つだけ。ほかにベンチマーク・モデル取得の口 /api/remote/bench*・/models* は QNAP 側が token 不要・LAN だけ・遠隔のスイッチで閉じる） | `lan_only` `approval` `no_secrets` `ssrf_guard` | `backend/noesis/qnap_machine.py`<br>`backend/noesis/qnap_bench.py`<br>`backend/noesis/qnap_router.py` | 出口は egress.lan_sync_client（LAN の関所）。token は secretbox（qnap_token）で画面・ログに出さない。更新の取得先・SHA-256 の検証は QNAP 側（固定のリポジトリの Release だけ）。負荷の保存・要約は loadlog の Store を再利用。ベンチマークの記事は公開のニュース（news_items）だけで、知識の金庫は触らない（qnap_bench.py は knowledge を import しない）。結果の記録は QNAP が持つ。2026-11-30 に feat/qnap-machine・feat/qnap-bench で追加 |
| `store-load` | Noesis の API（FastAPI） | データの置き場（SQLite・設定・バックアップ） | file | 負荷の計測（1 分ごと・30 日・別の小さな DB）。読むだけ（/proc の数行）。1 時間あたりの書き込み・読み込みの量と回数も集計する（io_hourly） | `path_check` | `backend/noesis/loadlog.py`<br>`backend/noesis/load_router.py` | 記事の DB は読まない。要約・書き出しは管理者の画面だけ |

## ControlDeck が読みに来る API（`link-read`）

- `GET /health`
- `GET /replication/status`
- `GET /changes`
- `GET /items/{item_id}`
- `GET /station`
- `GET /watch`
- `GET /watch/changes`
- `GET /watch/conflicts`
- `GET /events/ranking`
- `GET /events/{event_id}`
- `GET /entities/{entity_id}`
- `POST /things/context`
- `POST /retrieve/seeds`
- `POST /graph/neighbors`
- `GET /graph/seeds`
- `GET /metrics/compare`
- `POST /knowledge/search`
- `GET /knowledge/shards`
- `GET /knowledge/manifest/{shard}`
- `GET /knowledge/documents/{shard}/{doc_id}`
- `GET /research`
- `POST /research`

## 名前の対応表（route_verify がコードの一覧と突き合わせる）

### LLM の用途（llm.PURPOSES）

| 名前 | ルート |
|---|---|
| `prep` | `llm-callers` |
| `digest` | `llm-callers` |
| `gist` | `llm-callers` |
| `card` | `llm-callers` |
| `trend` | `llm-callers` |
| `event` | `llm-callers` |
| `resolve` | `llm-callers` |
| `backfill` | `llm-callers` |

## ノード

| id | 名前 |
|---|---|
| `user` | 利用者（ブラウザ・iPhone） |
| `frontend` | 画面（frontend / React） |
| `backend` | Noesis の API（FastAPI） |
| `news` | ニュース・分析（記事の DB） |
| `knowledge` | 知識の分野（公開・金庫） |
| `controldeck` | つないだ ControlDeck |
| `noesis_peer` | 別の Noesis（データリンク） |
| `qnap_machine` | QNAP の機械（QnapAssistant の /api/remote） |
| `web` | 公開インターネット（RSS・Web・API） |
| `github` | GitHub（Release・API） |
| `wikidata` | Wikidata |
| `llm_core` | LLM の入口（llm.py） |
| `openrouter` | OpenRouter（外部の LLM） |
| `gateway` | ControlDeck の LLM ゲートウェイ（LAN） |
| `secret_store` | 鍵の保存（暗号化・0600） |
| `data_files` | データの置き場（SQLite・設定・バックアップ） |
| `installer` | QPKG のインストーラー（ホストの sh） |
| `lan` | LAN の ControlDeck（発見） |
| `cli` | CLI（hub.sh） |
