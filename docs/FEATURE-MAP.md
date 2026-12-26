# 機能の地図（機能マップ）

**このファイルは `./hub.sh feature-map` が `backend/noesis/feature_map.py` とコードから作る。手で編集しない**（`./hub.sh feature-map --check` と `./hub.sh check` が古さを見る）。
機能を足す・探すときは、先にここで「同じ仕事をするものが既にあるか」を引く（`AGENTS.md` の「ルートマップ・機能マップを必ず参照」）。
画面・API・ファイルがどの機能にも属さない、2 つの機能が同じパスを持つ、などは `./hub.sh feature-map --check` が落とす。

- 機能: 28 件、画面: 19 本、API: 270 本、ファイル: 288 件、資料: 18 件、ルートマップのルート: 37 本
- どの機能にも属さない: API 0・画面 0・ファイル 0（資料 5・backend の試験 9・E2E 2 は持ち主が決まらないだけで不合格にしない）

## 読む

| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |
|---|---|---|---|---|---|---|---|
| ニュース（`news`） | `/`<br>`/parts` | 23 | 33 | 23 | 22 | 2 | 3 |
| 探す（`find`） | `/find` | 0 | 3 | 0 | 5 | 0 | 0 |
| 分析（`analytics`） | `/analytics` | 8 | 10 | 4 | 4 | 0 | 2 |
| イベント（`events`） | `/events`<br>`/events/:id` | 5 | 6 | 6 | 3 | 0 | 2 |
| ニュースステーション（`station`） | - | 5 | 5 | 2 | 0 | 0 | 2 |
| ウォッチ（`watch`） | `/watch` | 6 | 4 | 1 | 4 | 0 | 1 |

## 調べる

| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |
|---|---|---|---|---|---|---|---|
| Things と知識グラフ（`things`） | `/entities`<br>`/entities/:id`<br>`/map`<br>`/moc`<br>`/moc/:kind/:id` | 31 | 25 | 21 | 9 | 0 | 3 |
| 測定の取り出し（`measure`） | - | 1 | 9 | 11 | 0 | 1 | 2 |
| 検索・取得の道具（`retrieval`） | - | 7 | 7 | 17 | 0 | 0 | 1 |
| 知識の分野（`knowledge-shards`） | - | 9 | 9 | 4 | 1 | 1 | 3 |
| 技術の体系（Knowledge Atlas）（`atlas`） | - | 4 | 5 | 0 | 0 | 1 | 1 |
| 翻訳（`translate`） | - | 6 | 5 | 3 | 0 | 0 | 2 |

## 整える

| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |
|---|---|---|---|---|---|---|---|
| 収集と取得先の管理（`collect`） | `/sources` | 24 | 29 | 35 | 7 | 0 | 5 |
| LLM の入口（`llm`） | - | 1 | 7 | 12 | 0 | 0 | 4 |
| 設定（`settings`） | `/settings`<br>`/settings/:item` | 2 | 11 | 14 | 5 | 0 | 0 |
| 診断（`diagnostics`） | `/diagnostics` | 8 | 12 | 13 | 10 | 0 | 2 |
| 更新（`update`） | - | 7 | 7 | 2 | 0 | 2 | 4 |
| データの移行（`migration`） | - | 7 | 5 | 2 | 1 | 0 | 3 |
| 世代のバックアップ（`backup`） | - | 5 | 4 | 1 | 0 | 0 | 2 |

## つなぐ

| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |
|---|---|---|---|---|---|---|---|
| ControlDeck とのつなぎ（`link`） | `/board`<br>`/pitfalls` | 33 | 17 | 9 | 2 | 0 | 10 |
| スキルの台帳（`skills`） | `/skills` | 8 | 4 | 1 | 0 | 0 | 1 |
| 同期（Noesis 同士のデータリンク・差分の配り）と負荷の記録（`peer-link`） | - | 40 | 21 | 17 | 0 | 1 | 5 |
| QNAP の機械（QnapAssistant）の操作・負荷・同期（`qnap-machine`） | - | 18 | 6 | 2 | 0 | 0 | 2 |

## 基盤

| 機能 | 画面 | API | ファイル | 試験 | E2E | 資料 | ルート |
|---|---|---|---|---|---|---|---|
| 認証（`auth`） | - | 9 | 4 | 2 | 0 | 0 | 1 |
| 外への通信の関所（`web-egress`） | - | 0 | 1 | 0 | 0 | 0 | 0 |
| 土台（`platform`） | - | 1 | 11 | 4 | 0 | 3 | 6 |
| 画面の土台（`shell`） | - | 0 | 25 | 0 | 0 | 0 | 0 |
| ルートマップ・機能マップ（`maps`） | - | 2 | 3 | 1 | 0 | 2 | 0 |

## 機能ごと

### ニュース（`news`）

読む。ニュースを読む画面（放送局風のホーム・アーカイブ・チャンネル・日刊/週刊のまとめ・好み・下ごしらえ・要約）

- 画面: `/`（`frontend/src/pages/News.tsx`）、`/parts`（`frontend/src/pages/Parts.tsx`）
- API（23 本）: `/news/archive`（1）、`/news/channels`（2）、`/news/digests`（3）、`/news/export`（1）、`/news/gateway-key`（3）、`/news/home`（1）、`/news/items`（2）、`/news/openrouter-key`（3）、`/news/prefs`（2）、`/news/presets`（1）、`/news/profile`（2）、`/news/refresh`（1）、`/news/trends`（1）
- ファイル（33 件）: `backend/noesis/`（13）、`frontend/src/api/`（1）、`frontend/src/features/news/`（13）、`frontend/src/features/ui/`（3）、`frontend/src/pages/`（2）、`frontend/src/styles/`（1）
- 試験（backend 23 件）: `test_ai_tasks.py`、`test_auth.py`、`test_db_speed.py`、`test_events.py`、`test_google_news_dropped.py`、`test_less_writes.py`、`test_light_save.py`、`test_link.py`、`test_news.py`、`test_news_channels.py`、`test_news_digest_settings.py`、`test_news_images_presets.py`、`test_news_llm_prep.py`、`test_news_prep_gnews_rank.py`、`test_news_probe.py`、`test_qnap_io.py`、`test_ranking.py`、`test_replication.py`、`test_retention.py`、`test_search_storage.py`、`test_station.py`、`test_watch_bench.py`、`test_writer.py`
- E2E（22 件）: `analytics.spec.ts`、`app.spec.ts`、`article.spec.ts`、`auth.spec.ts`、`diagnostics.spec.ts`、`entities.spec.ts`、`events.spec.ts`、`find.spec.ts`、`freshbuild.spec.ts`、`link.spec.ts`、`look.spec.ts`、`motion.spec.ts`、`news.spec.ts`、`pc-layout.spec.ts`、`perf-ui.spec.ts`、`real.spec.ts`、`replication.spec.ts`、`shell.spec.ts`、`station.spec.ts`、`translate.spec.ts`、`update.spec.ts`、`week.spec.ts`
- 資料: `docs/DESIGN.md`、`docs/research-free-llm-batch.md`
- ルートマップ（3 本）: `ui-api-news`、`fetch-probe`、`llm-callers`

### 探す（`find`）

読む。記事・物・資料をまとめて探す画面（/find）と、殻の探す欄（携帯は下の入力欄・PC は上の検索欄）。既存の検索 API（/news/items・/entities・/knowledge/search）だけを使う

- 画面: `/find`（`frontend/src/pages/Find.tsx`）
- ファイル（3 件）: `frontend/src/features/find/`（1）、`frontend/src/layouts/`（1）、`frontend/src/pages/`（1）
- E2E（5 件）: `find.spec.ts`、`freshbuild.spec.ts`、`pc-layout.spec.ts`、`perf-ui.spec.ts`、`real.spec.ts`

### 分析（`analytics`）

読む。ニュースの集計・話題の動き・変化点・比較

- 画面: `/analytics`（`frontend/src/pages/Analytics.tsx`）
- API（8 本）: `/analytics/compare`（1）、`/analytics/filters`（1）、`/analytics/hot-topics`（1）、`/analytics/overview`（1）、`/analytics/rebuild`（1）、`/analytics/series`（1）、`/analytics/sources`（1）、`/analytics/trend`（1）
- ファイル（10 件）: `backend/noesis/`（4）、`frontend/src/api/`（1）、`frontend/src/features/analytics/`（4）、`frontend/src/pages/`（1）
- 試験（backend 4 件）: `test_analytics.py`、`test_events.py`、`test_light_save.py`、`test_watch_bench.py`
- E2E（4 件）: `analytics.spec.ts`、`events.spec.ts`、`knowledge.spec.ts`、`look.spec.ts`
- ルートマップ（2 本）: `ui-api-news`、`llm-callers`

### イベント（`events`）

読む。出来事（複数の記事のまとまり）の一覧・詳細・要約・話題のランキング（並べ方・分野・期間。LLM なし）

- 画面: `/events`（`frontend/src/pages/Events.tsx`）、`/events/:id`（`frontend/src/pages/Events.tsx`）
- API（5 本）: `/events`（1）、`/events/ranking`（1）、`/events/rebuild`（1）、`/events/seen`（1）、`/events/{event_id}`（1）
- ファイル（6 件）: `backend/noesis/`（4）、`frontend/src/api/`（1）、`frontend/src/pages/`（1）
- 試験（backend 6 件）: `test_events.py`、`test_light_save.py`、`test_link_precision.py`、`test_ranking.py`、`test_ranking_memo.py`、`test_station.py`
- E2E（3 件）: `events.spec.ts`、`look.spec.ts`、`pc-layout.spec.ts`
- ルートマップ（2 本）: `ui-api-news`、`llm-callers`

### ニュースステーション（`station`）

読む。トップ画面の最上部。分野ごとの「今週の流れ」とトップニュースカード（めくって 1 週間の流れを見る）。分野は機械で振り分け・LLM は分野ごとに 1 回

- API（5 本）: `/station`（1）、`/station/config`（2）、`/station/rebuild`（1）、`/station/weeks`（1）
- ファイル（5 件）: `backend/noesis/`（2）、`frontend/src/api/`（1）、`frontend/src/features/news/`（2）
- 試験（backend 2 件）: `test_ranking.py`、`test_station.py`
- ルートマップ（2 本）: `ui-api-news`、`llm-callers`

### ウォッチ（`watch`）

読む。見張る語・物の登録と通知の元（読むだけの集計を含む）

- 画面: `/watch`（`frontend/src/pages/Watch.tsx`）
- API（6 本）: `/watch`（2）、`/watch/changes`（1）、`/watch/conflicts`（1）、`/watch/seen`（1）、`/watch/{entity_id}`（1）
- ファイル（4 件）: `backend/noesis/`（2）、`frontend/src/api/`（1）、`frontend/src/pages/`（1）
- 試験（backend 1 件）: `test_watch_bench.py`
- E2E（4 件）: `look.spec.ts`、`perf-ui.spec.ts`、`shell.spec.ts`、`watch.spec.ts`
- ルートマップ（1 本）: `ui-api-news`

### Things と知識グラフ（`things`）

調べる。物（Things）の取り出し・名寄せ・関係・知識グラフ・知識カード・知識の地図・MOC

- 画面: `/entities`（`frontend/src/pages/Entities.tsx`）、`/entities/:id`（`frontend/src/pages/Entities.tsx`）、`/map`（`frontend/src/pages/KnowledgeMap.tsx`）、`/moc`（`frontend/src/pages/Moc.tsx`）、`/moc/:kind/:id`（`frontend/src/pages/Moc.tsx`）
- API（31 本）: `/entities`（1）、`/entities/{entity_id}`（1）、`/graph/expand`（1）、`/graph/neighbors`（1）、`/graph/ppr`（1）、`/graph/seeds`（1）、`/kg/claims`（1）、`/kg/documents`（2）、`/kg/entities`（1）、`/kg/export`（1）、`/kg/rebuild`（1）、`/kg/relationships`（1）、`/kg/stats`（1）、`/things`（1）、`/things/context`（1）、`/things/lookup`（1）、`/things/map`（2）、`/things/merge-candidates`（3）、`/things/merges`（1）、`/things/moc`（3）、`/things/{entity_id}`（5）
- ファイル（25 件）: `backend/noesis/`（16）、`frontend/src/api/`（2）、`frontend/src/features/knowledge/`（3）、`frontend/src/features/news/`（1）、`frontend/src/pages/`（3）
- 試験（backend 21 件）: `test_analysis.py`、`test_atlas.py`、`test_auto_resolve.py`、`test_depth_meet_cards.py`、`test_events.py`、`test_extract_quality.py`、`test_item_read.py`、`test_kg.py`、`test_link_precision.py`、`test_map_limits.py`、`test_mapgrav.py`、`test_mapgrav_meteor.py`、`test_measure_connect.py`、`test_measure_store.py`、`test_news_extract_budget.py`、`test_post_extract.py`、`test_retrieval.py`、`test_search_storage.py`、`test_things.py`、`test_watch_bench.py`、`test_writer.py`
- E2E（9 件）: `entities.spec.ts`、`knowledge.spec.ts`、`look.spec.ts`、`map-first.spec.ts`、`map-shell.spec.ts`、`map-zoom.spec.ts`、`milkyway.spec.ts`、`pc-layout.spec.ts`、`shell.spec.ts`
- ルートマップ（3 本）: `ui-api-news`、`fetch-wikidata`、`llm-callers`

### 測定の取り出し（`measure`）

調べる。条件つきの数値（ベンチマーク）の取り出しと測定の表（ブロック・候補・数値パス）・指標の比較（/metrics）

- API（1 本）: `/metrics/compare`（1）
- ファイル（9 件）: `backend/noesis/`（9）
- 試験（backend 11 件）: `test_measure_bind_entities.py`、`test_measure_binding.py`、`test_measure_blocks.py`、`test_measure_connect.py`、`test_measure_migrate.py`、`test_measure_quantity.py`、`test_measure_store.py`、`test_measure_table_binding.py`、`test_measure_vocab.py`、`test_numeric_pass.py`、`test_watch_bench.py`
- 資料: `docs/MEASUREMENT.md`
- ルートマップ（2 本）: `llm-callers`、`llm-trial`

### 検索・取得の道具（`retrieval`）

調べる。全文検索の索引・検索の道具（seeds・evidence・ppr）・キャッシュ・文書の段・生成物

- API（7 本）: `/artifacts/images`（1）、`/artifacts/items`（1）、`/items/{item_id}`（1）、`/research`（2）、`/retrieve/evidence`（1）、`/retrieve/seeds`（1）
- ファイル（7 件）: `backend/noesis/`（7）
- 試験（backend 17 件）: `test_db_speed.py`、`test_depth_meet_cards.py`、`test_eval_extract.py`、`test_eval_measure.py`、`test_item_read.py`、`test_light_save.py`、`test_map_limits.py`、`test_measure_connect.py`、`test_measure_store.py`、`test_migration.py`、`test_retention.py`、`test_retrieval.py`、`test_retrieval_boost.py`、`test_retrieval_density.py`、`test_search_speed.py`、`test_search_storage.py`、`test_translate.py`
- ルートマップ（1 本）: `link-read`

### 知識の分野（`knowledge-shards`）

調べる。知識（ニュース以外の資料）の分野ごとの DB・金庫・入口 intake・スコープつき API

- API（9 本）: `/knowledge/documents`（3）、`/knowledge/manifest`（1）、`/knowledge/options`（1）、`/knowledge/search`（1）、`/knowledge/shards`（3）
- ファイル（9 件）: `backend/noesis/`（1）、`backend/noesis/knowledge/`（7）、`frontend/src/api/`（1）
- 試験（backend 4 件）: `test_atlas.py`、`test_knowledge_search.py`、`test_knowledge_shards.py`、`test_route_map.py`
- E2E（1 件）: `knowledge-shards.spec.ts`
- 資料: `docs/KNOWLEDGE.md`
- ルートマップ（3 本）: `ui-api-knowledge`、`link-write`、`store-knowledge`

### 技術の体系（Knowledge Atlas）（`atlas`）

調べる。概念の入口: 概念との結び・概念の札・名前引き・概念の辞書。engineering・software の文書の断片を概念へ結ぶ（国会図書館の専用部分は 2026-12-13 に削除）

- API（4 本）: `/atlas/concepts`（3）、`/atlas/mentions`（1）
- ファイル（5 件）: `backend/noesis/`（4）、`backend/noesis/data/`（1）
- 資料: `docs/ATLAS.md`
- ルートマップ（1 本）: `link-atlas`

### 翻訳（`translate`）

調べる。軽い翻訳（QuickMT）・訳の検査・キャッシュ

- API（6 本）: `/translate/articles`（2）、`/translate/model`（2）、`/translate/status`（1）、`/translate/try`（1）
- ファイル（5 件）: `backend/noesis/`（3）、`frontend/src/api/`（1）、`frontend/src/features/news/`（1）
- 試験（backend 3 件）: `test_memtrim.py`、`test_timeutil.py`、`test_translate.py`
- ルートマップ（2 本）: `ui-api-news`、`fetch-translate-model`

### 収集と取得先の管理（`collect`）

整える。取得先（RSS・GitHub・Reddit ほか）・connector・礼儀・Sitemap・本文と画像の取得・収集の漏斗・取得の履歴

- 画面: `/sources`（`frontend/src/pages/NewsSources.tsx`）
- API（24 本）: `/connectors`（1）、`/connectors/promotion`（1）、`/connectors/sitemap`（2）、`/connectors/{cid}`（4）、`/documents`（1）、`/documents/metrics`（1）、`/documents/{doc_id}`（2）、`/news/sources`（12）
- ファイル（29 件）: `backend/noesis/`（21）、`frontend/src/api/`（1）、`frontend/src/features/news/`（6）、`frontend/src/pages/`（1）
- 試験（backend 35 件）: `test_after_save_background.py`、`test_analysis.py`、`test_arxiv.py`、`test_autoupdate.py`、`test_collect_s1s2.py`、`test_connectors.py`、`test_connectors_v08.py`、`test_db_speed.py`、`test_discovery.py`、`test_events.py`、`test_feed_redirect.py`、`test_fetch_budget.py`、`test_fetch_engine.py`、`test_google_news_dropped.py`、`test_io_minimize.py`、`test_item_read.py`、`test_less_writes.py`、`test_light_save.py`、`test_map_limits.py`、`test_migration.py`、`test_net_pace.py`、`test_news.py`、`test_news_catalog.py`、`test_news_channels.py`、`test_news_images_presets.py`、`test_news_prep_gnews_rank.py`、`test_news_probe.py`、`test_replication.py`、`test_replication_files.py`、`test_retention.py`、`test_search_storage.py`、`test_source_candidates.py`、`test_source_priority.py`、`test_sources_config.py`、`test_writer.py`
- E2E（7 件）: `connectors.spec.ts`、`look.spec.ts`、`perf-ui.spec.ts`、`real.spec.ts`、`settings-list.spec.ts`、`settings.spec.ts`、`sources.spec.ts`
- ルートマップ（5 本）: `ui-api-admin`、`fetch-feeds`、`fetch-bodies`、`fetch-images`、`fetch-probe`

### LLM の入口（`llm`）

整える。LLM の呼び出しの入口（llm.py）・回数の台帳・モデルの順番・ゲートウェイ・ゲートウェイでの取り出し（analysis.py）・評価の CLI

- API（1 本）: `/news/gateway`（1）
- ファイル（7 件）: `backend/noesis/`（5）、`frontend/src/features/news/`（2）
- 試験（backend 12 件）: `test_ai_tasks.py`、`test_analysis.py`、`test_diag_notice.py`、`test_events.py`、`test_light_save.py`、`test_news_extract_budget.py`、`test_news_llm_prep.py`、`test_numeric_pass.py`、`test_replication_files.py`、`test_secrets.py`、`test_station.py`、`test_translate.py`
- ルートマップ（4 本）: `llm-callers`、`llm-openrouter`、`llm-gateway`、`llm-trial`

### 設定（`settings`）

整える。設定の画面・設定の保存（更新・LLM・RAG・お休み・測定値の読む元）

- 画面: `/settings`（`frontend/src/pages/Settings.tsx`）、`/settings/:item`（`frontend/src/pages/SettingsItem.tsx`）
- API（2 本）: `/news/settings`（2）
- ファイル（11 件）: `backend/noesis/`（1）、`frontend/src/api/`（1）、`frontend/src/features/news/`（3）、`frontend/src/features/settings/`（4）、`frontend/src/pages/`（2）
- 試験（backend 14 件）: `test_ai_tasks.py`、`test_backup.py`、`test_events.py`、`test_item_read.py`、`test_map_limits.py`、`test_measure_connect.py`、`test_migration.py`、`test_news_llm_prep.py`、`test_retention.py`、`test_retrieval.py`、`test_search_storage.py`、`test_station.py`、`test_translate.py`、`test_writer.py`
- E2E（5 件）: `diagnostics.spec.ts`、`perf-ui.spec.ts`、`settings-list.spec.ts`、`settings.spec.ts`、`shell.spec.ts`

### 診断（`diagnostics`）

整える。診断（取得・LLM・保存・検索・更新）・自己点検・診断の束・お休みモード・保守の仕事・ルートマップと機能マップの画面

- 画面: `/diagnostics`（`frontend/src/pages/Diagnostics.tsx`）
- API（8 本）: `/diagnostics`（1）、`/diagnostics/bundle`（1）、`/diagnostics/config-blocked`（2）、`/diagnostics/flush`（1）、`/diagnostics/notice`（1）、`/diagnostics/search`（1）、`/diagnostics/selfcheck`（1）
- ファイル（12 件）: `backend/noesis/`（8）、`frontend/src/api/`（2）、`frontend/src/features/maps/`（1）、`frontend/src/pages/`（1）
- 試験（backend 13 件）: `test_auth.py`、`test_backup.py`、`test_board_view.py`、`test_diag_notice.py`、`test_light_save.py`、`test_memtrim.py`、`test_prefs_ui.py`、`test_retention.py`、`test_search_storage.py`、`test_timeutil.py`、`test_translate.py`、`test_updater.py`、`test_writer.py`
- E2E（10 件）: `diagnostics.spec.ts`、`entities.spec.ts`、`link.spec.ts`、`look.spec.ts`、`maps.spec.ts`、`peer.spec.ts`、`perf-ui.spec.ts`、`qnap.spec.ts`、`translate.spec.ts`、`update.spec.ts`
- ルートマップ（2 本）: `ui-api-admin`、`board-view`

### 更新（`update`）

整える。Release の確認（1 時間に 1 回）・署名つきの取得・QPKG の入れ替え・戻し・暇なときの自動更新（QPKG と Linux の git）

- API（7 本）: `/update`（1）、`/update/auto`（1）、`/update/check`（1）、`/update/install`（1）、`/update/notice`（1）、`/update/rollback`（1）、`/update/settings`（1）
- ファイル（7 件）: `backend/noesis/`（5）、`frontend/src/api/`（1）、`frontend/src/features/news/`（1）
- 試験（backend 2 件）: `test_autoupdate.py`、`test_updater.py`
- 資料: `docs/QPKG.md`、`docs/UPDATE.md`
- ルートマップ（4 本）: `ui-api-admin`、`update-check`、`update-install`、`update-auto-linux`

### データの移行（`migration`）

整える。データの書き出し・取り込み（別の機械へ）

- API（7 本）: `/migration`（1）、`/migration/export`（2）、`/migration/pending`（1）、`/migration/stage`（1）、`/migration/upload`（2）
- ファイル（5 件）: `backend/noesis/`（3）、`frontend/src/api/`（1）、`frontend/src/features/news/`（1）
- 試験（backend 2 件）: `test_backup.py`、`test_migration.py`
- E2E（1 件）: `migration.spec.ts`
- ルートマップ（3 本）: `ui-api-admin`、`store-migration`、`store-backup`

### 世代のバックアップ（`backup`）

整える。日ごと・週ごとの世代を別のディスクへ（sqlite backup API）・戻す（今の状態も 1 世代残す）・月 1 回の戻す試験・診断

- API（5 本）: `/backup`（1）、`/backup/config`（1）、`/backup/restore`（1）、`/backup/restore-test`（1）、`/backup/run`（1）
- ファイル（4 件）: `backend/noesis/`（2）、`frontend/src/api/`（1）、`frontend/src/features/news/`（1）
- 試験（backend 1 件）: `test_backup.py`
- ルートマップ（2 本）: `ui-api-admin`、`store-backup`

### ControlDeck とのつなぎ（`link`）

つなぐ。つなぐ番号・連携トークン・仕事の列・LAN の発見

- 画面: `/board`（`frontend/src/pages/Board.tsx`）、`/pitfalls`（`frontend/src/pages/Pitfalls.tsx`）
- API（33 本）: `/ai`（2）、`/board/claim`（1）、`/board/machines`（2）、`/board/pitfalls`（2）、`/board/posts`（2）、`/board/quarantine`（2）、`/board/tasks`（4）、`/board/view`（6）、`/jobs/claim`（1）、`/jobs/complete`（1）、`/link`（1）、`/link/ai`（2）、`/link/ask-target`（1）、`/link/pair`（1）、`/link/pairing`（2）、`/link/peers`（1）、`/link/secret`（1）、`/link/ui-url`（1）
- ファイル（17 件）: `backend/noesis/`（11）、`frontend/src/api/`（3）、`frontend/src/features/news/`（1）、`frontend/src/pages/`（2）
- 試験（backend 9 件）: `test_ai_tasks.py`、`test_board.py`、`test_board_story.py`、`test_board_view.py`、`test_discovery.py`、`test_link.py`、`test_pitfalls.py`、`test_timeutil.py`、`test_translate.py`
- E2E（2 件）: `board.spec.ts`、`pitfalls.spec.ts`
- ルートマップ（10 本）: `link-pair`、`link-read`、`link-write`、`link-ai`、`link-board`、`board-view`、`link-skills`、`link-secret`、`lan-discovery`、`peer-serve`

### スキルの台帳（`skills`）

つなぐ。スキルの版・出どころ・検査の結果・許可・使った記録・評価（よく失敗する印・自作の磨き込みの候補）。ControlDeck の台帳の移行（一度だけ・やり直せる・戻せる）

- 画面: `/skills`（`frontend/src/pages/Skills.tsx`）
- API（8 本）: `/skills`（1）、`/skills/evaluate`（1）、`/skills/ledger`（5）、`/skills/snapshots`（1）
- ファイル（4 件）: `backend/noesis/`（2）、`frontend/src/api/`（1）、`frontend/src/pages/`（1）
- 試験（backend 1 件）: `test_skills_ledger.py`
- ルートマップ（1 本）: `link-skills`

### 同期（Noesis 同士のデータリンク・差分の配り）と負荷の記録（`peer-link`）

つなぐ。別の Noesis（primary）の差分を追う側が取り込む・差分の配り（/changes。ControlDeck と知識の分野）・負荷の計測（loadlog）と同期

- API（40 本）: `/changes`（1）、`/load/export`（1）、`/load/samples`（1）、`/load/summary`（1）、`/peer`（2）、`/peer/enabled`（1）、`/peer/load`（2）、`/peer/pair`（1）、`/peer/resync`（1）、`/peer/sync`（1）、`/replication/applied_ops`（1）、`/replication/banner`（1）、`/replication/changes`（1）、`/replication/configs`（1）、`/replication/demote`（1）、`/replication/diverged`（1）、`/replication/files`（3）、`/replication/hello`（1）、`/replication/info`（1）、`/replication/notice`（1）、`/replication/ops`（1）、`/replication/outbox`（2）、`/replication/prefer`（1）、`/replication/settings`（1）、`/replication/snapshot`（1）、`/replication/state`（1）、`/replication/status`（1）、`/replication/switch`（7）、`/replication/yield`（1）
- ファイル（21 件）: `backend/noesis/`（16）、`frontend/src/api/`（2）、`frontend/src/features/news/`（3）
- 試験（backend 17 件）: `test_autoupdate.py`、`test_board.py`、`test_board_story.py`、`test_config_guard.py`、`test_db_speed.py`、`test_less_writes.py`、`test_light_save.py`、`test_loadlog.py`、`test_news_llm_prep.py`、`test_peer_link.py`、`test_qnap_machine.py`、`test_replication.py`、`test_replication_duo.py`、`test_replication_files.py`、`test_replication_state_r4.py`、`test_replication_switch.py`、`test_sync_sources_settings.py`
- 資料: `docs/REPLICATION.md`
- ルートマップ（5 本）: `ui-api-admin`、`link-read`、`peer-link`、`peer-serve`、`store-load`

### QNAP の機械（QnapAssistant）の操作・負荷・同期（`qnap-machine`）

つなぐ。QNAP の QnapAssistant を推論 PC から更新・負荷の計測・データの同期（15 分ごと）・ベンチマーク

- API（18 本）: `/qnap`（2）、`/qnap/bench`（7）、`/qnap/data`（1）、`/qnap/enabled`（1）、`/qnap/load`（2）、`/qnap/pair`（1）、`/qnap/sync`（1）、`/qnap/update`（3）
- ファイル（6 件）: `backend/noesis/`（3）、`frontend/src/api/`（1）、`frontend/src/features/news/`（2）
- 試験（backend 2 件）: `test_qnap_bench.py`、`test_qnap_machine.py`
- ルートマップ（2 本）: `ui-api-admin`、`qnap-machine`

### 認証（`auth`）

基盤。最初の管理者・ログイン・API トークン

- API（9 本）: `/auth/hub`（2）、`/auth/login`（1）、`/auth/logout`（1）、`/auth/setup`（1）、`/auth/status`（1）、`/auth/tokens`（3）
- ファイル（4 件）: `backend/noesis/`（2）、`frontend/src/api/`（1）、`frontend/src/pages/`（1）
- 試験（backend 2 件）: `test_concept_dict.py`、`test_setup_token_lazy.py`
- ルートマップ（1 本）: `ui-auth`

### 外への通信の関所（`web-egress`）

基盤。外への HTTP の関所（egress・SSRF の守り）と subprocess の関所

- ファイル（1 件）: `backend/noesis/`（1）

### 土台（`platform`）

基盤。アプリの起動・設定（小さな設定ファイルはメモリから読む）・DB・Write Coordinator（まとめ書きの間隔は選択制）・秘密の保存・CLI

- API（1 本）: `/health`（1）
- ファイル（11 件）: `backend/noesis/`（11）
- 試験（backend 4 件）: `test_eval_replies.py`、`test_eval_retrieval.py`、`test_measure_schema.py`、`test_web.py`
- 資料: `docs/ARCHITECTURE.md`、`docs/HANDOFF.md`、`docs/PLAN.md`
- ルートマップ（6 本）: `ui-browser`、`link-secret`、`llm-trial`、`store-writer`、`store-secrets`、`lan-discovery`

### 画面の土台（`shell`）

基盤。画面の骨組み（ルート表・ナビゲーション・共通の部品・状態・スタイル・API クライアント）

- ファイル（25 件）: `frontend/src/`（3）、`frontend/src/api/`（1）、`frontend/src/components/`（5）、`frontend/src/features/models/`（1）、`frontend/src/layouts/`（9）、`frontend/src/lib/`（2）、`frontend/src/stores/`（1）、`frontend/src/styles/`（3）

### ルートマップ・機能マップ（`maps`）

基盤。情報の伝達ルートと機能の置き場の地図と、関所の検査

- API（2 本）: `/feature-map`（1）、`/route-map`（1）
- ファイル（3 件）: `backend/noesis/`（3）
- 試験（backend 1 件）: `test_route_map.py`
- 資料: `docs/FEATURE-MAP.md`、`docs/ROUTE-MAP.md`

## 持ち主が決まらないもの（不合格にはしない）

- 資料（5）: `docs/PLAN-board.md`、`docs/UI-REDESIGN.md`、`docs/design-lux-desktop.md`、`docs/design-map-performance.md`、`docs/design-pc-layout.md`
- backend の試験（`noesis` を import していない）（9）: `test_board_duo.py`、`test_eval_measure_flow.py`、`test_peer_nodes_cleanup.py`、`test_qpkg_ram_stage.py`、`test_replication_files_duo.py`、`test_replication_loop.py`、`test_replication_outbox.py`、`test_replication_switch_duo.py`、`test_sources_manage_wire.py`
- E2E（画面を開かず、名前でも決まらない）（2）: `lux-desktop.spec.ts`、`peer-howto.spec.ts`
