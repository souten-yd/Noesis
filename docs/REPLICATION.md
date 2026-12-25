# Noesis 同士の同期（正本と写し・自動の切り替え）の設計

2026-12-01 利用者の要望:
- 推論 PC の Noesis（Linux・192.168.68.200:8790）から QNAP の Noesis（QPKG・192.168.68.57:8790）へデータを移し、**両方を同期**する。
- **マスター（正本）は QNAP**。マスターとスレーブ（写し）を**切り替えられる**。初期は正本がデータベースの正本を持つ。
- **どちらかの電源が切れていることがある**。それでもデータの整合と抜けが無いように同期する。
- 正本が落ちたときの切り替えは**自動**（利用者の決定「自動で操作して」）。

- 2026-12-01 利用者の方針「ユーザの負担を最小限にしつつ、堅牢性を保って」: 利用者の操作は「最初に 1 回つなぐ（番号を入れる）」だけ。役割・世代・取り込み・取り直し・遅れの回復は全部自動で、確認の画面や選択肢を増やさない。失敗は自動で再試行し、自分で直せないときだけ要対応に 1 行（何が起きたか・どうなるか）。前の peer のつなぎは、つなぎ直しなしで新しい同期へ移る。取り込み・取り直しは、kill・電源断・ディスクいっぱいのどの時点で止まっても前の状態か次の状態のどちらかだけ（半端を残さない）。空きが足りなければ取り直しを始めず要対応へ。

この文書が設計の正。`ARCHITECTURE.md` 14.7（一方向の写し `peer`）は、この仕組みに置き換える（段 R1 で写しの置き場 `peer/mirror.sqlite3` をやめ、写しの側も同じ DB を持つ）。

---

## 1. 言葉

| 言葉 | 意味 |
|---|---|
| 正本（primary） | 取得・分析・書き込みをする 1 台。データの正本 |
| 写し（replica） | 正本と同じ DB（同じ id）を持ち、正本の変更を通し番号の順に取り込む。画面はそのまま使える。取得・分析はしない |
| 組（cluster） | つないだ 2 台。`cluster_id`（初めてつないだとき正本が作る UUID）で識別 |
| 世代（epoch） | 正本が替わるたびに 1 増える整数。高い世代の正本が勝つ |
| 好みの正本（preferred） | 普段は正本にしたい機械（既定: QNAP）。落ちて替わっても、戻って追いついたら自動で正本へ戻す |
| 通し番号（seq） | 正本の変更の記録（`repl_log`）の番号。単調に増える |

役割・世代・cluster_id・好みの正本・最後に取り込んだ seq は、各機械の `data_dir/replication.json`（書き手 writer.write_file で原子的に）に置く。

## 2. 同期するもの・しないもの

| 区分 | 中身 | 扱い |
|---|---|---|
| ニュースの DB（`news/news.sqlite3`）の表すべて | 記事・本文・物・関係・出来事・主張・測定・地図の配置・分析の集計・見張り・利用者の操作など 54 表 | **同期する**（下の除外を除く） |
| 除外する表 | `change_log`（既存の連携用。各機械で作る）・`repl_log`・`jobs`（その機械の仕事の列）・FTS の影の表（`*_fts*`。元の表から各機械の trigger で作られる）・`news_tr_cache`（端末の訳の覚え。理由は 4.6）・語の集計（`ana_fts_term`・`ana_topic`。各機械が届いた記事から作る） | 同期しない |
| ログインの DB（`auth.sqlite3`） | `users` | **同期する**（どちらでも同じ利用者でログインできる） |
| | `sessions`・`api_tokens`・`link_peers`・`link_secrets` | 同期しない（機械ごとの信頼・ログイン中の状態） |
| 知識の分野（`knowledge/*`） | 分野ごとの DB | **同期する**（既存の `/changes?shard=` の分野ごとの cursor をそのまま使う。金庫の分野は、正本の設定 `link.allow_vault` が許すときだけ） |
| 共有の設定（JSON） | `sources.json`・`connectors.json`・`channels.json`・`prefs.json`・`news/settings.json` の**共有の項目だけ**（4.5 の表） | **同期する**（「設定の文書」として版つきで。4.4。項目ごとの合わせは 4.5） |
| 機械ごとの設定 | `hub.json`（待ち受け）・`secrets.json`（暗号化した鍵）・`update-settings.json`・QNAP の機械の設定・負荷の記録（`loadlog.sqlite3`。相手の負荷は既存の peer の負荷の同期で見る） | 同期しない（鍵は各機械で入れる） |

## 3. 正本の変更の記録（全部の表・抜けない）

- 各同期対象の表に、INSERT・UPDATE・DELETE の trigger を足し、`repl_log(seq INTEGER PRIMARY KEY AUTOINCREMENT, tbl, pk, op, at)` に 1 行を書く。pk はその表の主キー（複合キーは JSON の配列）。
- 同じ行の古い記録は消して最新の 1 行だけ残す（既存の `change_log` と同じ「圧縮」）。消した行は `op='delete'`（墓標）を残す。
- 写しへ渡すときは、記録の行の**いまの中身**を読んで送る（`GET /api/v1/replication/changes?since=<seq>&limit=`。正本の鍵つき）。返すのは `{epoch, cluster_id, since, until, latest, has_more, reset, rows:[{seq, tbl, pk, op, row}]}`。
- **墓標の保ち**: 既定 90 日（`TOMBSTONE_DAYS`）。写しの since がそれより古い（墓標が消えた後）なら `reset=true` を返し、写しは**全部の取り直し**（4.3）をする。
- **受け取り済みの記録の片付け**（2026-12-25。`replication.trim`。6 時間に 1 回）: 写しが続きを取りに来た since を「そこまで受け取った」と覚え（`note_ack`・`repl_meta` の `acks`）、生きている鍵の写し**全部**が受け取って 1 日たった記録を消す。90 日以内に使われた鍵で、受け取りの分からない写しが 1 つでもあれば消さない。**突き合わせ（6.3）が読む表（`replication_merge.HANDLED`）と設定の文書の記録は残す**: 分かれた 2 台は最後に合っていた所からあとの記録で足し合わせるので、消すと負けた側の書いた分が黙って落ちる。実データ（193 万行・403MB）の約 9 割は集計の表（`ana_*`）と文書の記録で、突き合わせには使わない。
- **期限で消える集計の行**（`analytics._prune`）は墓標を残さない（`replication.expire`）。写しは同じ期限で自分で消す（`analytics.expire_replica`。追いついたとき・1 時間に 1 回）。前は 90 日ぶんの墓標が溜まり、記録の 4 割を占めていた。
- 主キーは正本の値をそのまま使う。写しは同じ id を持つので、画面・API・物の id がどちらでも同じになる。

## 4. 写しの取り込み（電源が落ちても抜けない）

### 4.1 続きの取り込み
1. 写しは `since = 最後に取り込んだ seq` で問い合わせる。
2. 受け取った 1 ページを **1 つのトランザクション**で取り込む: `upsert`（`INSERT OR REPLACE` を主キーで）・`delete`（主キーで消す）と、`replication_state.applied_seq = until` の更新を同じトランザクションで。途中で電源が落ちても、次は同じ since から取り直すので、**抜けも二重も起きない**（取り込みは冪等）。
3. 取り込みの間は外部キーの検査を止める（`PRAGMA foreign_keys=OFF` を取り込みの接続だけで。圧縮で親が子より後の番号になることがあるため）。ページの終わりに `PRAGMA foreign_key_check` を数え、正本の追いつき（`has_more=false`）の後に 0 であることを診断で見る。
4. 間隔: 追いついているとき 15 秒・遅れているときは続けて（1 回の時間の上限つき）。正本へ届かないときは 30 秒から 5 分まで延ばしながら試す。

### 4.2 写しの FTS・派生
- 元の表を書けば、写しの側の FTS の trigger が自分の FTS を作る（FTS は同期しない）。
- 分析の集計・地図の配置などの派生の表は、正本が作ったものをそのまま写す（写しは重い仕事をしない。QNAP が写しのときも重くならない）。

### 4.3 全部の取り直し（初めて・reset・食い違い）
- 正本の DB を **一貫した写真**（SQLite の `VACUUM INTO` か既存のデータの移行の書き出し `migration.export`）として作り、その時点の `repl_log` の最大の seq を一緒に渡す。
- 写しは別の置き場に受け取り、確かめて（件数・sha256）から差し替え、`applied_seq` をその seq にする。差し替えの前の DB は `replication/before-<時刻>` に 1 世代残す。
- 写しは取り直しの間も古い DB で画面を出す（差し替えは一瞬）。

### 4.4 設定の文書
- 共有の設定は「文書」（名前・版・中身・更新した世代）として `repl_log` に `tbl='config:<名前>'` で載せる。写しは版が新しいときだけ置き換える。

### 4.5 取得先・詳細設定を項目ごとに合わせる（2026-12-02 利用者「情報の取得先も差分同期して。片方に同じ ID の別取得先があれば、正本を基準に ID の再振り分けを行って。取得設定などの詳細設定も合わせること」）

実装は `config_merge.py`（純粋な関数）・`settings_share.py`（共有の表）・`replication_ops.py`（送り箱での合わせ）・`replication_merge.py`（突き合わせ）。

**どこで項目ごとに合わせるか**
1. 正本→写しは今までどおり文書ごと（正本が正）。
2. 写しの操作（`PUT /news/sources`・`/news/channels`・`/news/settings`）は、送り箱へ入れるとき**操作の前の文書（`_base`）を添え**、正本が当てる前に「正本のいまの文書」と 3 者で合わせる（`merge_request`）。写しが古い文書から送っても、正本が同時に足した項目を消さない。`_base` の無い古い操作は今までどおり。
3. 突き合わせ（6.3）で、両方が分かれたあとに変えた文書は項目ごとに合わせる（勝った側の値を優先・相手にだけある項目は足す・同じ項目を別の値にしていたら食い違いとして要対応に出す）。自分が分かれたあとに触っていなければ相手の物をそのまま採る。相手の削除は base が無いので反映しない（和集合）。`users` は今までどおり勝った側。

**取得先の「id」と振り直し**

| 文書 | 項目の鍵 | 同じ鍵で別の物になりうるか |
|---|---|---|
| sources.json | github・codeberg・reddit は名前、discourse はドメイン、rss・pages は URL（`source_key` = `rss:<URL>` など） | ならない（鍵そのものが同一性）。名前・間隔・出どころなどは項目の設定の違いで、勝った側の値 |
| connectors.json | 固定の connector id | ならない（項目の設定を合わせるだけ） |
| channels.json | チャンネルの `id`（利用者が付けるか `ch<番号>`） | **なりうる**。ここだけ振り直す |

- チャンネルの同一性は「名前・含める語・種類の絞り込み」（`channel_identity`。色・件数・言語・外す語は設定の違い）。
- **同じ id で同一性が違う**: 正本（勝った側）の id を残し、相手を新しい id（`<id>-2`、使われていれば `-3`…）へ。**同一性が同じで id だけ違う**: 1 つにまとめ、正本の id へ寄せる。上限 12 を超える分は足さず数える。
- 3 者の合わせでは、元からある id の編集は編集として合わせる（取り違えとしない）。
- 振り直しの表（相手の id → 新しい id）は、**突き合わせの全ページで同じ答え**になる（負けた側の channels 文書を全ページに付け、合わせたあとの文書との同一性で毎回作る。冪等）。付け替える物:
  1. 記事の `news_items.source_key`（`search:<チャンネル id>:…`）。行は消さず、足すときに新しい鍵で入れる。
  2. 取得の状態（`fetch-state.json`: ETag・間隔・失敗の連続）。最後のページで負けた側の物を、勝った側に無い鍵だけ足す（付け替えた鍵で）。
  3. sources.json の取得先ごとの表（`intervals`・`origins`・`categories`・`disabled`・`fixed`）の `search:<id>:` の鍵。
  4. 派生（`ana_*`・`news_fetch_log`）は勝った側が作り直す・負けた側は取り直しで捨てるので運ばない。
- 1 ページごとに 1 トランザクション（記事）・原子的なファイル置き換え（設定・取得の状態）。どこで止まっても同じページをもう一度当てて同じ結果になる。

**settings.json の共有／機械ごと**（`settings_share.SHARED`・`LOCAL`。新しい項目は分類しないと試験が落ちる。迷うものは機械ごと）

| 区分 | 項目 | 理由 |
|---|---|---|
| 共有 | `feed_refresh_minutes`・`digest_daily`・`digest_weekly`・`quiet`・`body`（本文の取り出しの上限） | 取得・夜の仕事・表示の既定。どちらが正本でも同じであってほしい |
| 共有 | `translate` の `body_enabled`・`body_per_day`・`body_max_chars`・`ondemand`・`hq_jobs`・`llm_wait_hours`・`glossary`・`keep`・`max_en_ratio` | 何をどこまで訳すかの方針 |
| 共有 | `map.window_days`・`map.weights` | 分析の見せ方 |
| 共有 | `llm` の モデル名・`*_enabled`・`digest_focus`・`prep_max_per_run`・`daily_limit`・`minute_limit`・`quota`・`fallback_models`・`night_from`・`backfill_enabled`、`llm.analysis` の `enabled`・`model`・`thinking`・`lead_chars`・`relation_pass`・`verify`・`verify_add` | 費用の上限と分析の中身。昇格したとき利用者の上限が消えない |
| 機械ごと | `rest`（お休み）・`storage`（まとめ書き・ログ・圧縮・取り込みの上限） | その機械の電力・ディスク（QNAP は SSD 保護で間隔が違う） |
| 機械ごと | `link`（つなぐ許す範囲）・`peer`・`load` | 機械ごとの信頼・同期の設定・負荷の記録 |
| 機械ごと | `translate` の `engine`・`threads`・`batch`・`beam`・`cpu_isa` | その機械の CPU・入れたモデル |
| 機械ごと | `map.limits` | 描画・メモリの上限（機械の資源） |
| 機械ごと | `llm.gateway`（URL・有効・モデル・件数・時間切れ） | URL の届き方が機械で違う（有効にするには URL が要る検査があるので一式） |
| 機械ごと | `llm.analysis` の `batch`・`parallel`・`idle_minutes`・`swap_when_idle`・`max_per_run` | 同時数・1 回の量はその機械と載せ替えの都合 |

- 文書は共有の項目だけの JSON（`config:settings`）。写しは受け取ると**共有の項目だけ**を手元の設定へ重ねて書く（機械ごとはそのまま・検査を通す・同じなら書かない）。
- 写しで共有の項目を変えると送り箱で正本へ（`news.settings.save`）。正本は共有の項目だけ 3 者で合わせて、機械ごとの項目は正本のまま。

### 4.6 二重に訳さない（2026-12-02 利用者「OpenRouter で二重翻訳を行わないこと」）

- **写し（と書き込みを止めている正本）は訳さない**: 巡回（`translate_flow.run_once`・`work`）は何もしない（QuickMT もローカル LLM も呼ばない）。`translate_hq`（ControlDeck が借りる高品質の訳）の**仕事を作らない・借りに出さない・結果を受けない**（`jobs.py`）。したがって OpenRouter・ローカル LLM を使う訳は正本だけが出す。
- **記事を開いたとき**（`POST /translate/articles/{id}`）: 写しは、同期で届いた訳（`mt`・`hq`・`ja`）があればそれを出す。無ければ訳さず **202**（`pending_primary`・「正本で訳しています」）を返し、送り箱が `translate.request` を正本へ送る（正本が訳し、訳は次の取り込みで届く。正本が訳せない理由〔切・モデル無し〕は要対応に積まない）。
- **QuickMT を写しで走らせるか**: 走らせない（表示だけでも）。記事の訳は正本が先に訳す（題・概要は新着のたびに、重要な本文は空き時間に）ので、写しの表示は届いた訳で足りる。写しで走らせると、同じ記事を 2 台が別の設定の訳で上書きし合い、`news_translation` が行ごとに食い違って同期が往復する。例外: 設定画面の「試し訳」（`POST /translate/try`・500 文字・保存しない）は、その機械のモデルの確認なので許す。
- **`news_tr_cache`（文ごとの覚え）は同期しない**: ①写しが訳さないので使う者がいない ②昇格したあとの正本が訳し直さないのは、訳の有無（`news_translation` の行）で決まり、覚えではない（巡回は `news_translation` に行がある記事を候補にしない・本文は `body_ja` がある `mt` を、高品質は `kind=hq` を訳し直さない・`hq_candidates` と借りに出す前の検査は `kind=hq` の記事を除く）③覚えの行は文ごと（記事 1 件で数十行・1 行が原文の hash 約 20B＋訳 約 200B＋時刻）で、同期すると変更の記録が記事の数倍になり、QNAP の書き込みを増やす（`noesis-qnap-minimal-io`）。効果は「昇格直後に新しい文の訳だけ少し速くなる」程度。実データでの大きさは測っていない（常駐に触れない決まり）。
- 切り替え直後に新しい正本が訳し直さない: 記事を開いたときは、本文の訳があれば（別の機械が別の設定〔beam・エンジンの版〕で訳した物でも）そのまま出す（以前は版が違うと訳し直した）。

### 4.8 DB の外にある物の同期（2026-12-02 利用者「同期は、データベースへ投入する全てのデータを想定しているが合っているか？」）

答え: **足りなかった**。DB の表（51）と設定の文書だけでは、画像・取得の状態・上限の集計・外した語・局の設定が写しに行かなかった（正本が落ちて写しが昇格すると、画像が欠け、全部の取り直しを始め、1 日の上限を 2 台で別々に数える）。次のとおり足した。実装は `replication_files.py`。

- **画像**（`artifacts/images/<sha256>.<ext>`）: 名前が中身の sha256。写しは正本の一覧（`GET /replication/files/images`＝名前と大きさ）と手元を比べ、**無い・大きさが違う物だけ**を `POST /replication/files/images`（1 回 64 枚・約 4MB）で受け取る。受け取った中身の sha256 が名前と合わなければ置かない。1 枚ずつ原子的に置く。**正本の一覧に無い物は写しでも消す**（一覧が空のときは消さない）。全部の取り直しの直後は必ず確かめる。
- **取得の状態**（`fetch-state.json`・`connector-state.json`）: 写しが取得先ごとの短い hash を送り（`POST /replication/files/state`）、**変わった・新しい取得先だけ**を受け取り、無くなった取得先は消す。写しは 1 回のまとめ書き（変化が無ければ書かない）。切り替え直後の新しい正本は ETag・間隔・失敗の連続・その日の使用を持っていて、続きから取る。
- **上限の集計**（`llm-calls.json`＝今日の用途ごとの回数・予備の消費）: 正本の値と手元の値を**項目ごとに大きい方**で合わせる（減らない・違う日は採らない）。connector の「その日の使用」も同じ。切り替えた日に 1 日の上限を超えない。
- **外した語**（`muted.json`）・**局の設定**（`station.json`）: 設定の文書（4.4）に足した（`config:muted`・`config:station`）。突き合わせでは勝った側を採る（項目ごとの合わせはしない）。
- **知識の分野**: 設定 `peer.shards` が空だと何も写らなかった。`peer.sync_all_shards`（既定 true）で、相手の**公開の分野をすべて**写す（金庫は従来どおり、設定に並べて正本が許したときだけ）。
- 間隔: 画像・状態は、追いついたあと 60 秒に 1 回（`NOESIS_REPL_FILES_EVERY`）・取り直しの直後・予定した切り替えの最後の追いつきで必ず。失敗しても DB の同期は止めず、次の回に再試行する。
- QNAP の読み書き: 一覧の差分が無ければ何も書かない。画像は無い物だけをまとめて受け取る。

**同期するもの／機械ごとのもの（全部）**

| 置き場・ファイル | 扱い | 理由 |
|---|---|---|
| `news/news.sqlite3` の表 51 | 同期（変更の記録 4 章） | 正本のデータ |
| `auth.sqlite3` の `users` | 同期（設定の文書） | どちらでもログイン |
| `auth.sqlite3` の `sessions`・`api_tokens`・`link_*` | 機械ごと | 信頼・ログイン中の状態 |
| `news/sources.json`・`connectors.json`・`channels.json`・`prefs.json`・`settings.json`（共有の項目） | 同期（設定の文書・4.5） | 取得・表示の方針 |
| `news/muted.json`・`news/station.json` | 同期（設定の文書・今回） | 利用者の設定。切り替えで消えない |
| `artifacts/images/*` | 同期（名前の差分・今回） | DB は URL だけ。正本にしか無かった |
| `news/fetch-state.json`・`connector-state.json` | 正本→写し（変わった取得先だけ・今回） | 切り替え後に全部を取り直さない |
| `news/llm-calls.json` | 正本→写し（大きい方・今回） | 日の上限を 2 台で別々に数えない |
| `knowledge/*`（公開の分野） | 同期（`sync_all_shards`・今回で既定に） | 資料。金庫は許可制 |
| `news/funnel.json`・`diag-daily.json`・`llm-models-daily.json` | 機械ごと | その機械が実際に取得・送信した数の診断。合算すると診断が嘘になり、上限の判断には使わない |
| `loadlog.sqlite3`・`logs/` | 機械ごと | 負荷・ログは各機械のもの（相手の負荷は peer の負荷の同期で見る） |
| `hub.json`・`secrets.json`・`secret.key`・`update-settings.json`・`updates/`・`models/` | 機械ごと | 待ち受け・鍵・更新・取得し直せるモデル |
| `replication.json`・`replication/`・`replication_outbox.sqlite3`・`peer/` | 機械ごと | 同期そのものの状態 |
| `news_tr_cache`・`jobs`・FTS・`change_log` | 機械ごと | 4.6・各機械で作る |

### 4.7 取得先が急に減る置き換えを当てない（2026-12-02 事故・`config_guard.py`）

- **事故**: 移行の途中、空の QNAP が正本になって突き合わせで勝ち、0.2.10 の同期が `sources.json` をファイル丸ごとで置き換えた。推論 PC の取得先が rss 460 → 2・github 21 → 1・categories 400 → 0 に減った（手元が分かれたあとに変えていないとき相手の文書をそのまま採るため、項目ごとの合わせ〔4.5〕では防げなかった）。
- **守り**: 文書を手元へ書く直前の 1 か所（`replica._apply_config`。ページの取り込み・写真のあとの取り直し・突き合わせの書き込みが全部通る）で、sources・connectors・channels の項目数を見る。**半分以下になり 3 件以上減る**・または **50 件以上減る**置き換えは当てない。相手の文書が既定の件数以下で、手元にデータ（記事）があり手元の方が多い置き換え（記事 0 件の機械の既定の文書）も当てない。
- **残す**: 止めた文書は `news/config-blocked.json` に本文ごと残し（同じ本文は 1 件のまま）、要対応に「取得先が大きく減る変更を止めました」と出す。利用者が確かめて `POST /diagnostics/config-blocked/{name}/apply`（当てる）か `DELETE /diagnostics/config-blocked/{name}`（捨てる）。
- **診断**: 1 日の要約（`diag-daily.json`）に取得先の数（`sources`）を積み、診断の「取得先の数の推移」にする。直近の最大（要約と、14 日以内に取りに行った取得先の数）から半分以下・または 50 件以上減っていれば要対応。
- 試験: `tests/test_config_guard.py`（事故の再現: 空の機械の既定の文書が来ても rss 460・github 21・categories 400 のまま）。

## 5. 写しで押した操作（送り箱）

- 写しの画面で押した利用者の操作（保存・既読・隠す・好み・見張り・分野や取得先の設定の変更など、正本の DB や設定を書くもの）は、**正本へ送る**（正本の API を写しが代わりに呼ぶ）。返った結果は、正本の変更として次の取り込みで写しにも入る。
- 正本へ届かないときは、写しの `outbox`（`id UUID・作った時刻・操作の種類・中身`）に溜め、画面には「正本へ送る待ち N 件」と出す。写しの手元にも仮に当てて、画面の操作がすぐ見えるようにする（正本から同じ行が来たら上書き）。
- 届いたら古い順に 1 件ずつ送る。正本は `outbox` の id を `repl_applied_ops` に覚え、**同じ id は 2 回当てない**（冪等）。
- 送れない操作（正本で消えた記事への操作など）は「送れなかった操作」として要対応に出す（捨てない）。

## 6. 役割の切り替え

### 6.1 予定した切り替え（両方とも動いている。データは失わない）
1. 利用者（または 6.3 の自動の戻し）が切り替えを始める。
2. 今の正本は**書き込みを止める**（取得・分析・API の書き込みを断る「読むだけ」の状態。画面に出す）。
3. 写しは最後の seq まで追いつき、送り箱を空にする。
4. 世代を +1 して、写しが正本になる（`replication.json` を書く）。旧い正本は新しい正本の写しになる。
5. どこかで止まったら（相手が落ちた等）、元の正本が書き込みを再開する（時間切れ 2 分）。

### 6.2 自動の昇格（正本が落ちた）
- 写しは正本の生存を 15 秒ごとに確かめる（`/api/v1/replication/status`。取り込みの問い合わせも生存の印として数える）。
- **10 分続けて**届かなければ、写しは自分を正本へ上げる（世代 +1・`promoted_at`・`last_seen_primary_seq` を記録）。取得・分析を始める。
- 要対応に「QNAP の Noesis に届かないため、推論 PC が正本になりました（世代 N）」を出す（知らせ。操作は要らない）。
- 10 分は設定で変えられる（最短 3 分）。

### 6.3 戻ってきたとき（2 台の正本の突き合わせ）
2 台しかないので「落ちた」と「通信が切れた」は区別できない。通信だけが切れていた場合、その間は 2 台とも正本として書いている（分かれた状態）。これを**防ぐのではなく、戻ったときに必ず 1 つへ合わせる**。

1. 互いに届いたら、`cluster_id` と世代を比べる。**世代が高い方が正本**。同じ世代はありえない（上げるときに必ず +1 し、相手の世代より大きくする）。
2. 世代の低い側（負けた側）は**すぐ書き込みを止める**。
3. 負けた側が、分かれた後に書いた分（`repl_log` の seq が「最後に相手と合っていた seq」より後のもの）を集め、自然な鍵で勝った側へ足す:
   - 記事: URL（`canonical_url`）。勝った側に同じ URL があれば捨てる。無ければ新しい id で足す。本文・訳・要約も一緒に。
   - 物: `key`。同じ鍵があれば別名・数の和で寄せる（既存の名寄せ `entity_merge`）。
   - 関係・主張・出来事: 両端の物の鍵＋種類／記事の URL で照らし、無いものだけ足す。
   - 利用者の操作: 送り箱と同じ（id で冪等）。
   - 派生（分析の集計・地図）: 足さない（勝った側が次に作り直す）。
   - 設定の文書: 自分が分かれたあとに変えていなければ相手の物を採る。両方で変えていれば**項目ごとに**合わせる（4.5。検索テーマの id がぶつかれば勝った側の id を残して相手を振り直し、記事の source_key も付け替える）。同じ項目を別の値にしていた分だけ「食い違い」として要対応に出す。
4. 足し終えたら、負けた側は全部の取り直し（4.3）で勝った側の写しになる。取り直しの前の自分の DB は `replication/diverged-<時刻>` に残す（足しきれなかった物の調べ用。30 日で消す）。
5. 結果（足した件数・捨てた重複・食い違い）を両方の診断と要対応に出す。

### 6.4 好みの正本へ戻す（自動）
- 好みの正本（既定 QNAP）が写しになっていて、追いつき（遅れ 0・送り箱 0）が 5 分続いたら、**予定した切り替え（6.1）で自動で正本へ戻す**。夜間の重い仕事の最中は避ける（分析の仕事が無いとき）。
- 好みの正本は設定で替えられる（「この機械を普段の正本にする」）。

## 7. 初めて（推論 PC → QNAP の移行）

1. QNAP に Noesis 0.2.6 以降を入れ、管理者を作る。
2. 推論 PC（データあり）を**仮の正本**、QNAP を写しにしてつなぐ（つなぐ番号は既存の仕組み。PC で番号を出し、QNAP の画面で入れる）。好みの正本は QNAP。
3. QNAP は全部の取り直し（4.3）で PC の DB をそのまま受け取り、続きの取り込みで追いつく。
4. 追いついたら 6.4 で **自動で QNAP が正本になる**。PC は写しになる。
- 手作業の書き出し・取り込みは要らない。移行の途中で PC が止まっても、続きから再開する。
- QNAP の容量: 今の PC の DB は約 210MB。QNAP の読み書きは最小（`noesis-qnap-minimal-io` の決まり）: 取り込みはまとめ書き（1 ページ = 1 トランザクション）、全部の取り直しは 1 回の書き込み。

## 8. 安全

- 同期の API は、つないだときの鍵（既存の連携の鍵・`Authorization: Bearer`）だけで読める。鍵は機械ごとで同期しない。
- 金庫の分野・機密の物は、正本の設定 `link.allow_vault`・`link.allow_confidential` が許すときだけ渡す（既存の決まりのまま）。外部の LLM に触れない決まりは、写しでも同じ（区分は行と一緒に写る）。
- 世代と cluster_id の合わない相手の書き込みは受けない（別の組の機械を間違えてつないでも混ざらない）。
- 1 つの機械が「正本」と「写し」の両方の状態になることはない（`replication.json` の 1 つの役割。起動の最初に読む）。

## 9. 画面と診断

- 設定 → つなぐ →「同期」（「QNAP の Noesis」を置き換え）: 自分と相手の役割（正本・写し）・機械（QNAP・Linux）・世代・遅れ（件・時間）・送り箱・最後の取り込み・「この機械を普段の正本にする」・「いま切り替える」・自動の昇格までの時間。
- 上の行の要対応: 自動の昇格・突き合わせの結果・送れなかった操作・設定の食い違い・取り直しの失敗。
- 診断: 取り込みの速さ・ページの時間・外部キーの検査の数・全部の取り直しの回数と時間。

## 10. 段（1 段 1 PR。各段で試験と 2 台の模擬で確かめる）

| 段 | 中身 | 確かめ方 |
|---|---|---|
| R1 | `replication.json`（役割・世代・cluster_id・好みの正本）、全部の表の `repl_log` と trigger、`/replication/changes`・`/replication/status`、写しの続きの取り込み（同じ DB・同じ id）・全部の取り直し、写しは取得・分析を止める。既存の `peer`（mirror）を置き換え | 2 つの Noesis を別の置き場・別のポートで起こし、正本で書く → 写しで同じ中身。取り込みの途中で写しを kill → 再開して抜け・二重が無い。墓標の切れで reset → 取り直し |
| R2 | 送り箱（写しの操作を正本へ・冪等・溜める・送れなかった操作） | 正本を止めて写しで操作 → 正本を戻すと 1 回だけ当たる |
| R3 | 予定した切り替え・自動の昇格・戻ったときの突き合わせ・好みの正本へ戻す | 正本を kill → 10 分（試験では短く）で昇格。通信だけ切って両方で書く → 戻すと 1 つに合う（重複なし・足りない記事なし）。好みの正本へ自動で戻る |
| R4（済・16 章） | 画面・要対応・診断 | 320・390・1280 の E2E |
| R5 | 実機: 推論 PC → QNAP の移行（7 章）と、QNAP を止めて PC が正本になり、戻ると QNAP へ戻ること | 利用者の QNAP で |

## 11. 比べた案

| 案 | 採否 | 理由 |
|---|---|---|
| **行ごとの変更の記録＋写しの取り込み＋世代（採用）** | 採用 | 既存の `change_log`・`/changes`・peer の作りを広げるだけ。SQLite のまま・QNAP の追加の仕組みなし。電源断に強い（1 ページ = 1 トランザクション） |
| Litestream（WAL を写す） | 不採用 | 一方向の写し専用で、写しの側は読むだけの DB を開けない（取り直し用）。切り替え・突き合わせが無い |
| LiteFS | 不採用 | FUSE が要り、QNAP の QPKG では使えない |
| cr-sqlite（CRDT） | 不採用 | 拡張の読み込み（QNAP の同梱の Python で動くか不明）・すべての表を CRR にする作り直し・自動採番の id が使えない |
| 両方を正本にして常に突き合わせる | 不採用 | 取得・分析を両方で行うと重複と QNAP の負荷が増える。利用者の決定（正本は 1 台・QNAP） |

## 12. 確かめていないこと（設計の時点）

- QNAP（TS-253Be・J3455）での 210MB の全部の取り直しの時間と、続きの取り込みの CPU・読み書き。
- 54 表すべてに trigger を足したときの正本の書き込みの重さ（分析の集計の表は書き込みが多い。重ければ派生の表は「全部の取り直し」だけで写し、続きの取り込みから外す案を R1 で測って決める）。

---

## 13. R1 の実装の状況（2026-12-01・feat/replication-r1）

**入った物**: `replication.py`（役割の設定・repl_log・配る側）・`replica.py`（写しの取り込み・取り直し・復帰・見張り）・`replication_router.py`（API）。`peer.py` は、つなぐ番号・鍵・知識の分野・負荷の同期だけを持ち、ニュースの DB は replica へ渡す（`peer/mirror.sqlite3` の rows と `/peer/rows` は無くした）。

| 項目 | 実装 |
|---|---|
| 役割の設定 | `data_dir/replication.json`（`role` none｜primary｜replica・`epoch`・`cluster_id`・`preferred`・`peer{url,name,enabled}`・`applied_seq`）。writer.write_file で原子的に。`replica.boot()` が起動の最初（DB を開く前）に、差し替えの途中の復帰（recover）→ 前の peer の移行を行う。正本の API を初めて呼ばれた機械は primary になる（cluster_id・epoch=1）。正本のままの機械は写しにしない（つなぐ番号を使う前に断る）。写しは配らない（409） |
| 変更の記録 | `repl_log(seq AUTOINCREMENT, tbl, pk, op, at, UNIQUE(tbl,pk))`。同期する表は `sqlite_master` から自動で作る（今の DB で 51 表。`change_log`・`repl_*`・`jobs`・`news_tr_cache`・`ana_topic`・名前に fts の入る表を除く）ので、表を足せば trigger も増える。pk は主キーの JSON の配列（`json_array`。複合キーも同じ。主キーが無い表は rowid）。trigger は insert・update（主キーが変わったら古い方の墓標も）・delete の 3 つ。圧縮は「古い行を DELETE して INSERT」（下の落とし穴）。`repl_meta`（floor・applied_seq・cluster_id・epoch・mute）・`repl_docs`（設定の文書）。古い DB には `db._open` の `replication.install` が冪等に足す。墓標は 90 日（`TOMBSTONE_DAYS`）で、書き手のまとめ書きの中で消し、消した最大の seq を `floor` にする |
| 配る API（scope=peer のトークンだけ・GET） | `GET /api/v1/replication/status`（役割・世代・cluster_id・latest・floor・設定の文書の版）・`/changes?since=&limit=`（`{epoch, cluster_id, since, until, latest, has_more, reset, rows:[{seq, tbl, pk, op, row}]}`。1 ページは最大 2000 行・約 8MB）・`/configs`（設定の文書の全部）・`/snapshot`（全部の取り直しの写真。`VACUUM INTO` を流して返す。見出しに `X-Repl-Seq・Sha256・Bytes・Counts・Cluster・Epoch`）。認証は新しい `auth.peer_user`（`route_verify.AUTH_DEPS` に追加） |
| reset の条件 | since が floor より小さい（0 を含む）・最新より大きい。応答は `reset=true`・rows 空 |
| 許されない区分 | トークンの区分の外の行（`sensitivity` 列のある表）と、それを指す行（`entity_id`・`subject_id`・`object_id`・`claim_id`・`measurement_id`・`document_id` が許されない行を指す。別名・カード・引用・測定の条件など）は、中身を出さず `delete` で渡す（写しに古い写しがあっても消える）。写真は同じ決まりで消した版 |
| 設定の文書 | `sources`・`connectors`・`channels`・`prefs`（`news/*.json`）と `users`（auth の利用者。パスワードの hash を含む）。配るとき（5 秒に 1 回まで）中身の hash を見て、変わっていれば版を上げて `config:<名前>` を repl_log に載せる。写しは DB の取り込みより先にファイル・users を置く（冪等）。利用者が 0 人の文書では置き換えない。**写しの手元にだけある利用者は消える**（同じ利用者でログインできるため） |
| 写しの取り込み | 1 ページ = 1 トランザクション（`BEGIN IMMEDIATE`。行と `repl_meta.applied_seq` を同時に確定）。取り込みの接続だけ `foreign_keys=OFF`。upsert は「UPDATE して無ければ INSERT」（FTS の update trigger を動かすため）。主キー以外の UNIQUE の衝突は後回しにして繰り返し、解けなければページごと戻して全部の取り直しへ。手元に無い表の行も同じ（黙って読み飛ばさない）。取り込みの間は `repl_meta.mute` で trigger の記録を止める。追いついたら `foreign_key_check`（上限 2 万件）の数を `fk_violations` に残す |
| 全部の取り直し | 写真を `replication/incoming` へ受け取り（前に空き `size + max(64MB, 10%)` を確かめ、足りなければ始めず要対応）→ sha256・大きさ・`quick_check`・表ごとの件数を確かめ → 印（applied_seq・cluster_id・epoch）を書く → 書き手のスレッドで差し替え（`swap.json` を置き、前の DB を checkpoint(TRUNCATE) して `before-<時刻>` へ・写真を置く・WAL を残さない・前の `before-*` は消して 1 世代）。動いている間の失敗はその場で前の DB を戻す。kill・電源断は次の起動の `recover` が、状態（news・incoming・before）から前か次へ揃える |
| 自動 | `replica.loop` が 15 秒ごと（続きがあれば続けて・1 回の枠 25 秒）。失敗は 30 秒から 5 分まで延ばす。連続 6 回の失敗・ディスクの空き・別の組・世代が古いは `attention`（診断の要対応に 1 行。条件が変われば自動で消える） |
| 取得・分析 | role=replica の間、`rest.blocks_fetch`・`blocks_analysis`・`service.news_loop`・`maintenance.tick`・`analysis.run`・起動時の集計と段の移行を止める（手動の「更新」も `started:false`）。設定 `peer.stop_own_fetch` は使わない |
| peer の置き換え | `peer.pair` が役割を replica にして DB の印（applied_seq）を消す＝次の同期で必ず取り直し。止める（`PUT /peer/enabled false`）＝役割 none（独立）・再開＝また写し（取り直し）。つなぎを解く＝役割 none。前の版でつないでいた状態は、起動で `migrate_legacy_peer` が `replication.json`（replica）にして `mirror.sqlite3` の rows を捨てる（番号・トークンはそのまま。最初の取り直しで手元の DB は写しになり、前の DB は `before-*` に残る） |

**設計と違えたところ**
- 設計 2 章の「54 表」は固定でなく、表の一覧は実行時に作る（今の DB で同期する表は 51。設計の 54 は除外の表を数えていた）。
- `repl_log` の先頭に seq=1 の印（`op='origin'`）を置き、`floor` の初期値を 1 にした（基準の無い `since=0` の写しは取り直しにするため。正本の DB が作り直され seq が戻った場合も `since > latest` で取り直し）。
- `replication.json` の `applied_seq` は目安で、正は DB の `repl_meta.applied_seq`（行と同じトランザクション）。ページごとには書かない（QNAP の書き込みを増やさない）。
- 設定の文書は `ver`（整数）で比べ、「更新した世代」は持たない（R3 の食い違いの扱いで足す）。`/replication/configs` を足した（取り直しのあとに全部を取るため）。
- 写しが取り込むときの trigger の止め方は、設計に無かった `repl_meta.mute`（取り込みのトランザクションの中だけ立つ）。
- `settings.peer.sync_news`・`sync_things` は、両方 false のときだけ「ニュースの DB を写さない」。個別の選択はできない（DB 全体の写しのため）。
- 取り直しの写真は `replication.build_snapshot`（`VACUUM INTO` を使い、`migration.export` は使わない。大きさと件数・hash を見出しに付けるため。差し替えの作りは migration の apply とは別: こちらは起動を待たずに動く）。

**測定（開発 PC・外へ通信しない・同じ入力の前後）**
- trigger の重さ（`scratchpad/perf.py`・5,000 件の DB に 1,000 件を取り込む／分析の集計 `analytics.rebuild_in` を 3 回。各 3 回の中央値）: 記事 1,000 件の取り込み 0.25〜0.29 秒 → 0.26〜0.30 秒（+0〜+10%・雑音の範囲）。集計の作り直し（`ana_*` 約 2,700 行）0.23 秒 → 0.34 秒（+0.11 秒・+48%）。この作り直しで repl_log は約 20,000 行（うち `ana_*` が 13,000 行）。
- 判断: 取り込みの増分は小さく、集計の作り直しは数が多くても 0.1 秒台。作り直しは設定が変わったときと手動だけで、定常の追加の集計（`analytics.apply`）は変わった行だけ。**派生の表（`ana_*`）を続きの取り込みから外す案は採らない**（実装の量に見合う効果が無く、外すと写しの集計が取り直しまで古くなる）。作り直しの直後は派生の行が全部また届く（約 2 万行・取り込み 1.4 秒）。
- 再確認（2026-12-25）: `ana_*` を外す案はもう一度測って採らなかった（1 回の保存 120→81 ミリ秒の差だけで、写しの分析の画面が古くなる）。代わりに、上の「受け取り済みの記録の片付け」と「墓標を残さない期限切れ」で容量と書き込みを減らした。
- **語の集計だけを外した**（2026-12-25・0.2.38）: 本番の 1 回の保存 26MB のうち 43% が同期の記録で、記録の 4 割近くが語の集計だった。写しが古くならないように、写しは届いた**新しい記事**から同じ集計を自分で足す（`analytics.follow`。取り込みと同じトランザクション。届いた記事の題の直しは、正本と同じく数え直さない）。ほかの `ana_*` は今までどおり配る。
  - 版の違う 2 台でも止まらない（新旧 3 通りの組み合わせで確かめた）: 前の版の正本から届いた語の集計の行は読み飛ばす（`LOCAL_NOW`）。写真の件数の突き合わせは、新しい正本は前の版のために `ana_topic` も申告に入れ、新しい写しはこの表を比べない。**前から同期していた表を外すときは、この両方が要る**（片方が無いと、取り直しが永久に失敗する）。
  - 前の版が残した記録は `trim` が 1 回 1 万行ずつ消す（`STALE_LOG_ROWS`。floor は動かさないので取り直しにならない）。
- 取り直し（開発 PC・21,909 行・31MB）: 写真を作る 0.31 秒。続きの取り込みは 1,000 行のページで約 15,000 行/秒（読み取り 0.47 秒・書き込み 1.44 秒）。
- 2 台の試験で kill -9 は、取り込みのページが 50 行のとき applied_seq が進み始めた直後に撃った（約 10,500 行のうち途中で止まり、再開して全表の件数・全行の hash が一致）。

**確かめていないこと**
- QNAP（TS-253Be）の実機での取り直し（約 210MB）・続きの取り込みの時間・CPU・読み書き。本番の DB の大きさでの trigger の重さ（常駐には触れていないので、合成のデータだけ）。
- 差し替えの途中での kill -9 / 電源断は、状態を作って `recover` を動かす単体の試験で確かめた（実プロセスを差し替えの最中に撃つ試験は無い）。ディスクが本当にいっぱいになる状況は、空きを偽る試験と ENOSPC の処理の読み取りだけ。
- 知識の分野（既存の `/changes?shard=`）と金庫の許可を通した写しは、既存の試験のまま（R1 では変えていない）。
- 画面（R4）・送り箱（R2）・切り替えと昇格（R3）は未実装。写しの画面の操作（保存・既読など）は、R2 まで写しの DB に書かれ、次の取り直しで前の DB（`before-*`）へ退避される。

**落とし穴（HANDOFF にも）**
- trigger の中の `INSERT OR REPLACE` は、引き金の文に `ON CONFLICT DO UPDATE`・`OR IGNORE` などがあると**上書きされ**、UNIQUE で元の書き込みごと落ちる・記録が落ちる（SQLite の trigger の決まり）。repl_log の trigger は DELETE → INSERT にした。**既存の `change_log` の trigger（`changes.install`）は `INSERT OR REPLACE` のまま**で、記事・物・辺・イベントへ upsert を使うコードが入ると同じ不具合になる（今は使っていない。写しの取り込みは UPDATE → INSERT で避けた）。
- 別のプロセスが認証 DB を書き換えている間は、起きているサーバーの接続が 1 回だけ `disk I/O error` になることがある（試験の準備は、サーバーを起こす前に利用者を作る）。

---

## 14. R2 の実装の状況（2026-12-01・feat/replication-r2）

**入った物**: `replication_ops.py`（送る操作の表・写しの ASGI の層・正本で当てる側）・`outbox.py`（写しの送り箱）・`replication_router.py` に `POST /replication/ops`（正本）と `GET /replication/outbox`・`DELETE /replication/outbox/{id}`（写しの管理者）。

**仕組み**
- 写し（role=replica）で、表にある書き込みの要求が来ると（ログイン・同じオリジンを確かめたうえで）、(1) 送り箱 `data_dir/replication_outbox.sqlite3` に `staged` で書く → (2) 写し自身の API が**仮に当てる**（画面にすぐ見える・検査は同じ）→ (3) 2xx なら、利用者に答える前に `pending`（送る待ち）にする（応答に `X-Noesis-Queued: <id>`）。通らなければ答える前に取り消す。`staged` のまま落ちた操作は、次の起動で `pending` にする（正本が同じ検査で受ける・断る＝失われない）。
- 送り箱は news の DB の**外**（全部の取り直しで DB が差し替わっても消えない。取り直しで手元の仮の反映が消えても、送る待ちは正本へ届いて次の取り込みで戻る）。WAL・synchronous=FULL。
- 送るのは `peer._flush_then_sync`（15 秒の見張りと手動の同期の両方）。古い順に最大 20 件を `POST /api/v1/replication/ops` へ。**正本の答え（applied・duplicate・rejected）を確かめてから消す**。届かない・正本の内部の失敗（error）・同時の処理（busy）はそこで止めて順番を守り、次の回に再送する。
- 正本は `repl_applied_ops(id, at, kind, user_id, state, status, detail)`（news DB・同期しない・180 日で消す）に id を**先に**書き（`applying`）、**通常の書き込みと同じ API を、プロセスの中で（ASGI を直接呼ぶ）通して**から `applied`／`rejected` にする。同じ id は結果を返すだけ（`duplicate`）。5xx は覚えを消して再試行できるようにする。`applying` のまま止まった id は、同じ結果になる操作（idem）なら当て直し、作る・確定する操作（merge 確定・kg 追加・昇格）は当たったものとして扱う（二重より安全。detail に印）。
- 正本で消えた記事への操作・権限の無い操作は `rejected` → 写しの送り箱に `failed` として**残す**。診断の要対応に 1 行（「正本へ送れなかった操作が N 件あります」）。利用者が確かめて `DELETE /replication/outbox/{id}` で消せる（送る待ちは消せない）。
- 状態: `GET /peer` の `replication.outbox = {pending, failed, oldest_at, last_error, last_ok}`（R4 の画面が「正本へ送る待ち N 件」に使う）。

**鍵と scope の決め方**: 新しい scope `peer_write` は**足さなかった**。理由: ①前の peer のつなぎは「つなぎ直しなし」で新しい同期へ移る決まりで、新しい scope は既存の鍵では使えず再びつなぐ番号が要る ②scope=peer の鍵は「つないだ Noesis（追う側）の機械の鍵」としてすでに機械ごとに 1 つで、`peer_user` が session・read・link の鍵を 403 にする（写しの機械の鍵でだけ受ける）。代わりに、書ける範囲を**道の側**で絞った: 鍵の持ち主が書けるのは `POST /replication/ops` だけで、そこから先は送る操作の表（下）にある操作だけ。鍵・トークン・更新・取得の実行・この機械の設定は表に無く、鍵が正しくても 403 で断る。cluster_id が違えば 409。内部へ通すときの利用者は、操作を押した利用者の id（users は同じ id で同期済み）で、無効・不在なら 401 → `rejected`。内部の入口は `auth` のプロセスごとの乱数の合言葉（保存しない・外からは偽造できない）。**残る前提**: 写しの鍵の持ち主は、表の範囲で任意の利用者として書ける（読む側ですでに users の hash まで渡している信頼と同じ）。公開だけを許した鍵でも、id を知っていれば機密の物へ書ける（R1 では機密の行は写しに来ないので、id を知る経路が無い）。

**送る操作の一覧（`replication_ops.OPS`）**

| 種類 | 道 | 書き先 | 当て直し |
|---|---|---|---|
| news.item.action | POST /news/items/{id}/action | DB（news_actions） | 可 |
| news.profile.mute | PUT /news/profile/mute | news/profile の語（ファイル） | 可 |
| news.sources.save / bulk / add / import | PUT /news/sources・POST /news/sources/manage/bulk（check 以外）・manage/add・import/commit | sources.json | 可 |
| news.channels.save | PUT /news/channels | channels.json | 可 |
| news.prefs.save | PUT /news/prefs | prefs.json（利用者ごと） | 可 |
| watch.add / remove / seen | POST /watch・DELETE /watch/{id}・POST /watch/seen | DB（見張り） | 可 |
| things.merge.confirm / undo | POST /things/merge-candidates/{id}/confirm・/things/merges/{id}/undo | DB（名寄せ） | 不可 |
| things.merge.dismiss・mention.confirm・mention.dismiss | POST /things/merge-candidates/{id}/dismiss・/things/{id}/mentions/{aid}/confirm・dismiss | DB | 可 |
| kg.note | PUT /kg/entities/{id}/note | DB（物のメモ） | 可 |
| kg.document.add / claim.add / relationship.add | POST /kg/documents・claims・relationships | DB（知識） | 不可 |
| station.config | PUT /station/config | station.json | 可 |
| connectors.save / promotion | PUT /connectors/{cid}・/connectors/promotion | connectors.json | 可 |
| documents.promote | POST /documents/{id}/promote | DB | 不可 |

送らない（写しの機械だけのもの・正本の仕事）: 鍵（OpenRouter・gateway・つなぎ口の key）・更新・取得の実行（refresh・connectors run・sources discover/check/generate・bulk の check）・翻訳・分析の作り直し・つなぐ操作・トークン・知識の分野（`/knowledge/*`。既存の分野ごとの同期のまま）。

**試験**: `backend/tests/test_replication_outbox.py`（2 つのプロセス・本物の通信）。正本に 1 回だけ当たる／正本を止めて写しで操作 → 画面にすぐ見える・古い順に溜まる → 正本を戻すと 1 回だけ／正本が受けた直後に写しを kill -9 → 再開しても当て直さない（正本で外した星が戻らない）／準備中のまま kill → 起動で送る待ち → 当たる／正本で消えた記事への操作 → 送れなかった操作に残り診断に出る／読み取りのトークン・鍵なし・偽の合言葉・別の組・表に無い操作は断る。

**確かめていないこと**
- 送りの最中（HTTP の途中）に写しや正本のプロセスを撃つ試験は無い。「正本は受けたが写しは答えを見ていない」状態を、同じ操作を直接 `/replication/ops` へ送って作った（結果は同じ）。正本が `applying` のまま落ちる窓は、`_claim` の読み取りだけ（実プロセスでは撃っていない）。
- 画面（R4）は未実装。操作した利用者への「正本へ送る待ち」の表示は API の件数だけ。
- 正本に当たった結果が写しの手元の仮の反映と食い違う場合（正本が別の値を返す）は、次の取り込みで正本の値に揃う（設定の文書は版が新しいとき）。写しの手元にだけある `profile`（語の抑制）・`station.json` は同期の対象外なので、正本に当たった後も写しの手元の値は仮のまま。
- 役割が替わる（R3）ときの送り箱の空にする手順・`repl_applied_ops` の引き継ぎは R3。

---

## 15. R3 の実装の状況（2026-12-01・feat/replication-r3）

**入った物**: `replication_switch.py`（切り替え・昇格・見張り・書き込みの止め `WriteFence`）・`replication_merge.py`（分かれた分の足し方）・`replication_router.py` に切り替えの道・`replication.py` に記録の揃え直し（`rebase_log`・`set_marks`・`applied_ops_*`・`forbidden_total`・`fence_state`・`is_passive`）・`peer.py` に相手へ届く道（`set_back_channel`・`mint_back_token`）。

**道の渡し合い**: 最初につなぐ番号（写し→正本の鍵）のあと、写しが正本へ **hello**（自分の port・自分が作った scope=peer の鍵・版）を送る。正本はそれを `peer` の状態（URL は届いた接続の相手のアドレス＋port）に覚える。
以後は**どの手順も、道を持っている側が動かし、相手は受け身**。役割が入れ替わっても同じ道を使う（鍵は両方向に 1 つずつ）。`peer.sync_once`（分野・負荷の取り込み）は役割が primary のときは何もしない。

| 仕組み | 作り |
|---|---|
| 書き込みの止め（fence） | `replication.json` の `fence`。`kind=switch`（予定した切り替え。期限 `until`＝既定 2 分で自然に切れる＝元の正本が再開）と `kind=yield`（突き合わせで負けた側。勝った側が demote するまで解けない）。`WriteFence`（ASGI）が API の書き込みを 503 にする。通すもの: GET・`/replication/*`・ログイン・正本の中の呼び出し（写しの操作を当てる内部の合言葉）。取得・分析・保守は `is_passive`（写し＋止め中）で止まる |
| 予定した切り替え | 写しが動かす `switch_to_me`: ①`switch/begin`（正本が止まる。許されない区分の行を持てば断る・自動の戻しは夜の重い仕事の最中なら断る）②送り箱を空に（止め中も `/replication/ops` は通る）③`switch/status` の最新まで追いつく ④`switch/prepare`（正本が「最新の seq と同じ」を確かめ、期限を延ばす）⑤`applied_ops` を引き継ぐ（`repl_applied_ops`。新しい正本が同じ操作を 2 回当てない）⑥自分が正本へ（世代 +1）⑦`switch/finish`（旧い正本が写しになる。DB が同じ seq ならそのまま続きから）。どこかで失敗すれば `switch/abort`、届かなくても期限で元の正本が再開 |
| 自動の昇格 | 見張り（既定 15 秒ごと）が正本の `/replication/info` を確かめる。**届かない・正本の役割でない状態が `promote_seconds`（既定 10 分・最短 3 分・設定 `PUT /replication/settings`）続いたら**自分を正本へ（`promote`）。条件: 最初の取り直しが済んでいる（`applied_seq` があり cluster_id がある）・差し替えの最中でない。世代は `max(自分, 相手)+1`・`promoted_at`・`last_seen_primary_seq`＝最後に取り込んだ seq。`repl_log` はその seq の続きから番号を振り（`rebase_log`。写しの手元だけの書き込みは新しい番号で記録し直す＝次の写しへ配られる）、正本へ送る待ちの操作は手元の反映をそのまま採用する。要対応に知らせの 1 行（7 日・画面で消せる） |
| 戻ったときの突き合わせ | 互いに届き、両方が正本なら、世代の高い方が勝つ（同じ世代は好みの正本→指紋で決める）。負けた側は**すぐ止まる**（`yield`。負けた側が自分で気づいても止まり、hello で勝った側へ道を渡す）。勝った側が `GET /replication/diverged`（負けた側の `repl_log` の seq が `last_seen_primary_seq` より後の行を、記事は URL・物は key へ直した形で 1 ページずつ）を取り、`replication_merge.apply` で 1 ページ 1 トランザクションに足す（**冪等**。途中で止まっても続きから・`merge.cursor`）。最後に `demote`（負けた側が足し終えた最新と同じか確かめる）→ 負けた側は前の DB を `replication/diverged-<時刻>` に残して全部の取り直しで写しになる（30 日で消す）。負けた側が勝った側へ長く届かなければ、止まったままにせず自分を正本へ戻す（世代は相手より上） |
| 足し方（自然な鍵） | 記事＝URL（本文・訳は無いときだけ・物との結び付きも）・物＝key（別名は和集合）・関係＝両端の key＋種類・主張＝（記事 URL・物 key・種類・文・値）・出来事＝代表記事の URL（所属の記事も）・利用者の操作＝（利用者・URL・種類）・見張り＝物の key・物のメモ＝新しい方・設定の文書＝自分が分かれたあとに変えていなければ相手の物、両方で変えていれば勝った側を採って食い違いとして知らせる。**足さないもの**: 派生（集計・地図・カード・埋め込み）・分かれたあとに既存の行を書き換えた分・取り消した操作。件数を結果（`not_merged`）に出し、中身は `diverged-*` に残る |
| 好みの正本 | `preferred`（機械の指紋。空なら platform=qnap の機械）と `preferred_at`。新しい方を採り、確認のたびに両方へ伝わる。好みの正本が写しで、遅れ 0・送り箱 0・取り込みの失敗なしが `NOESIS_REPL_RETURN_SECONDS`（既定 5 分）続いたら、`switch_to_me(auto=True)`。相手が取得・分析の最中なら断られて、しばらくして再び |
| 相手の版 | 同期の通信に `X-Noesis-Version` を付ける。受けた側は `replication.json` の `peer_seen` に版と時刻を覚える（版が変わったときと 1 時間に 1 回だけ書く）。`autoupdate.peer_info` が `peer_version`・`peer_silent_hours` を返し、正本は写しが先に更新するのを待つ。切り替え・突き合わせの最中は自動更新も待つ（`switching`） |
| status の読み手 | `GET /replication/status` だけは scope=link（つないだ ControlDeck）も読める（`status_user`。役割・世代・cluster_id・latest・floor・platform・version。読むだけ・役割を変えない＝役割 none の機械を正本にしない。写しでも 200）。changes・snapshot・configs・ops は scope=peer だけ |
| 画面・診断 | `GET /replication/state`（管理者）・`POST /replication/switch`（いま切り替える。写しなら自分が動き、正本なら写しへ頼む）・`PUT /replication/settings`（preferred=self・peer・auto・promote_minutes）・`DELETE /replication/notice`。`/peer` の `replication.switch` と診断の要対応（昇格・突き合わせの結果・食い違い・止まったままの印）。画面は R4 |

**設計と違えたところ**
- 昇格・突き合わせの「道」を、設計の「`peer` を写しだけが持つ」から**両方向に持つ**へ広げた（正本が写しを呼べないと、予定した切り替えを正本の画面から始められず、昇格した側が戻った元の正本を見つけられない）。
- 負けた側が書き足す設計（6.3 の 3）を、**勝った側が取りに行く**（pull）にした。道を持つのは勝った側（昇格した写し）で、負けた側の鍵は要らないため。結果は同じ（負けた側の変更が勝った側へ足される）。
- 負けた側が足し終えたあとは、**常に全部の取り直し**（planned の finish が DB 同一なら、取り直さず続きから）。
- 設定の文書の「新しい方」は、更新の時刻（`repl_docs.at`）と勝った側の `promoted_at` で比べる（版の番号は機械ごとに違うため）。
- 分かれたあとの**削除・取り消し・既存の行の書き換え**は足さない（id の衝突で別の行を消す・上書きする恐れがあるため。`diverged-*` に残す）。

**試験**: `tests/test_replication_switch.py`（単体: 記録の揃え直し・昇格の条件・fence・足し方の冪等と鍵の付け替え・設定の食い違い・渡せない行の検査）・`tests/test_replication_switch_duo.py`（2 つのプロセス・本物の通信。予定した切り替えでデータが失われず世代 +1・役割が入れ替わる／切り替えの途中で止まれば元の正本が再開／正本を kill -9 → 写しが昇格して取得を始める／分かれて両方が書いた → 戻すと 1 つに合う（重複なし・足りない記事なし・全行の照合・負けた側の前の DB が残る）／好みの正本へ自動で戻る／切り替えの最中に駆動側を kill -9 してもちょうど 1 つの正本に戻る）。時間は `NOESIS_REPL_TICK`・`_PROMOTE_SECONDS`・`_SWITCH_SECONDS`・`_RETURN_SECONDS` で短くする。

**落とし穴（2026-12-02）**: 見張りは古い設定の読みのまま役割・止めを書き戻してはいけない。切り替えの `finish` で写しになった直後の機械へ、見張りが（相手が先に正本になったのを見て）`yield` の止めを書き戻し、写しなのに書き込みが 503 のままになる競合があった（duo を 10 回続けて流して 1/3 の割合で再現）。直し: 書くのは `replication.save_if`（読む・確かめる・書くを同じ錠の中で）、`fence_state` は正本の止めだけを有効にする、予定した切り替えの途中の正本は見張りが止め直さない。

**確かめていないこと**
- QNAP の実機・実データの大きさでの突き合わせの時間（1 ページ 300 行）。分かれた期間が長いとき、既存の記事の更新も 1 つずつ運ぶため通信が増える。
- 3 台以上・NAT をまたぐ・URL が変わる（DHCP）場合: 相手の URL は届いた接続のアドレスから覚えるので、アドレスが変わると hello のやり直し（再起動か相手の世代の変化）まで古いまま。
- 機密の区分: 写しへ渡せない行（許されない区分）を持つ正本からの**予定した切り替えは断る**。自動の昇格のあと戻った元の正本が写しになる取り直しでは、その行は前の DB（diverged-*）にだけ残る。
- 分かれた間に両方が同じ設定の文書を変えたときの利用者（users）の食い違い・id の違う利用者の突き合わせ。
- 実プロセスを突き合わせの途中（ページの間）で撃つ試験は無い（冪等と `merge.cursor` の単体の確かめのみ）。

---

## 16. R4 の実装の状況（2026-12-02・feat/replication-r4）

**入った物**: `frontend/src/features/news/ReplicationCard.tsx`（設定 → 同期の欄）・`layouts/ReplicaBanner.tsx`（写しの帯）・`api/replication.ts`。backend は `replication_switch.state()` に `me`（platform・名前・cluster_id・latest・floor・applied_seq・送り箱）・`diverged`（置き場と期限）・`switching`・`unreachable_seconds` を足し、`banner()` と `GET /replication/banner`（ログインした利用者なら誰でも・機密なし）、要対応の行「正本に N 分届いていません」（写しだけ・5 分から。`NOESIS_REPL_UNREACHABLE_NOTICE`）、`info()` に `name`、`diagnostics.forget_notice()`（既読で 60 秒の覚えを捨てる）を足した。

| 場所 | 中身 |
|---|---|
| 同期の欄（普段） | この機械と相手の役割（正本・写し）・種類と名前（QNAP「名前」）・届いているか・遅れ（件数と時間）・正本へ送る待ち・最後に同期した時刻・「いま切り替える」（確認で何が起きるか 1 行。最中は進み具合と書き込み停止）・普段の正本（自動 QNAP／この機械／相手）・自動の昇格までの分（既定 10・最短 3）。独立（つないでいない）なら出さない |
| エキスパートだけ | 世代・cluster_id・seq・取り込み済み・floor・fence・相手の世代・版・送り箱の失敗（確かめて消す）・突き合わせの結果（足した・重複・足せなかった・足さなかった件数・設定の食い違い）・diverged の置き場と期限 |
| 帯 | 写し:「この機械は写しです（正本: QNAP「名前」）。書き込みは正本へ送ります」。切り替え中・突き合わせで止まったまま（yield）は書き込み停止を帯で。正本・独立は出さない。押すと同期の欄へ |
| 要対応 | 昇格・突き合わせの結果・止まったままの印・相手に長く届かない・送り箱の失敗（backend の problems の area=peer）。各行は同期の欄へ飛ぶ。既読は同期の欄の「既読にする」 |

**試験**: `e2e/replication.spec.ts`（320・390・1280＋ダーク。独立・正本・写し・切り替え中・昇格・食い違い・届かない・止まったまま・送り箱の失敗）・`tests/test_replication_state_r4.py`。

**確かめていないこと**: 実機の 2 台での表示（mock の API で確かめた。backend は単体）・要対応の行から直接の既読（行は文言だけの設計のため、同期の欄で）・正本側から見た「写しに長く届かない」の要対応（落ちている写しを責めない設計で出していない）・利用者が複数の管理者のときの既読の競合。
