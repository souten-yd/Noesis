# 引き継ぎ（HANDOFF）

> 2026-12-26（設定の統廃合と PC の画面の刷新・feat/lux-ui-pc・0.2.39）: 利用者「関連する設定を散りばめずに集めて」「大画面を活かした構成に」。設計の正本は `docs/design-lux-desktop.md`。
> - **設定**: 分類を 7 → 5 に（1 つの値に、変える部品は 1 つ）。前の URL は全部、新しい場所へ送る。設定の中の案内だけの面は無くした。
> - **PC（1024px〜）**: 左の棒・上の帯・一覧＋詳細・週刊紙の一面・夜空の地図。携帯の見た目と操作は変えていない。
> - **土台の CSS**: `lux.css` は AONEXIS からの写し（1 字も変えない）。Noesis だけの殻は `lux-noesis.css`、書斎の層は `study.css`。
> - **文言**: 画面と知らせの「ControlDeck」を「AONEXIS」に。通信の約束（`qnapnewshub-*`・API の名前）は変えていない。

> 2026-12-25（保存で書く量を減らす・perf/less-writes・0.2.38）: 1 回の保存で書く量を、変わった分だけにした（本番の写しでの再現: 新しい記事 100＋中身の同じ取り直し 700 で 22MB → 5MB・時間 519〜710 → 363〜542 ミリ秒）。画面の数字は変えない（日ごと 123 万行・時間ごと 10.8 万行・出どころ 12.7 万組などが新旧で全行一致）。
> - **語の集計**: 書き先を「昨日と今日の 1 つの表」（`ana_fts_term`）にまとめ、日が変わったら日ごとの表へまとめて移す。同期から外し、写しは届いた記事から自分で作る（`docs/ARCHITECTURE.md` 7.5・`docs/REPLICATION.md`）。
> - **中身が同じ取り直し**: 記事の行を書かない。「最後に見た時刻」はメモリに持ち（`store.seen_since`）、DB の `fetched_at` は 1 日に 1 回だけ書く。**近ごろの記事を `fetched_at` で選ぶ処理を足すときは `store.seen_since` を重ねる**（今は dedup・priority・translate_flow）。
> - **書き手が永久に止まる待ち合いを直した**（前からの不具合。全体の試験で見つけた）: 切り替えの見張りが `replication.json` の錠を持って書き手を待ち、書き手は写しの差し替えの中で同じ錠を待っていた。2 台をつないだ直後などに約 20 回に 1 回起き、再起動するまで記事の保存も止まる。錠をやめ、読んで書くまでを書き手の 1 つの仕事にした（`replication._config_job`）。**錠を持ったまま `writer.run`・`write_file` を呼ぶ所の錠を、書き手の中で取らない**。
> - **変えていないこと**: 同じ URL が複数のフィードにある記事は、取るたびに出どころが行き来して書き直される（BBC で 1 回 50 件ほど）。どちらを出どころにするかは見た目が変わるので触っていない。

> 2026-12-25（処理の軽量化と統廃合・perf/overhaul・0.2.37）: 利用者「全面データ処理効率化」「処理の統廃合とルートの適正化」「無駄な処理をなくして極力軽量高効率、検索の高速化」。遅い順に実測して、**結果を変えずに**無駄を消した。
> - **保存**: 全文索引の入れ直しは確定の直前に 1 回（`searchindex.drain`）。出来事のまとめは、相手を題の語の鍵（表 `event_fts_keys`。同期しない・トリガーが付け外し）で探す（新着のたびに中央 17 万件を読み直していた）。害のある・重複した索引 18 本を捨て、要る所だけの部分索引を足した（`db._DROP_INDEXES`・`_LATE_INDEX_SQL`）。
> - **同期の記録（repl_log）**: 生きている写し全部が受け取った分は 1 日で消す。ただし `replication_merge.HANDLED`・設定・`_origin` は、分かれた 2 台の突き合わせが読むので墓標の保ち（90 日）まで残す（消すと負けた側の記事が黙って落ちる）。
> - **取得**: 取った後の仕事（画像・要約・訳・取り出し）を取得から切り離した背景の 1 本へ（`service._drain`）。
> - **検索・画面の API**: 種の検索・名前引き・文書の一覧・ホットトピック・上の一行の知らせ・取得先の管理。大きい応答は `rcache.json_response`（gzip・304）に寄せた。画面は開くときに読む形に分け、取得先の一覧は 40 行ずつ描く。
> - **ルートマップ**: 分け方を「流れの段」1 つに（分野 `area` は廃止）。背景の仕事（`LOOPS`）と、ControlDeck が読みに来る API（`calls`）も検査の対象にした。呼び手の無い API 6 本（atlas の taxonomy・fields・suggest、hn_search の道具、diagnostics の write-status・rest）と、変更の配りの辺（rels）を削除。
> - **気づけるように**: 保存 1 回のふだんの時間が 20 秒以上なら要対応に出す（`diagnostics.SLOW_FLUSH_MS`）。
> - **残り（判断が要る）**: ①`measurements`（約 13.5 万行）は書くだけで、読む元はまだ numeric のまま（MEASUREMENT.md §6.3） ②呼び手の見つからない API（graph/expand・ppr・retrieve/evidence・/documents・/kg の手入力・/backup）を残すか ③表 `taxonomy`・`doc_classes` は読み書きが無い（同期の対象なので、落とすなら両方の機械の版をそろえてから） ④地図の夜の配置は 5,000 点まで・表示は 10,000 点までで、あふれた分は画面が毎回置く ⑤QNAP の実機では未計測（キャッシュ 24MB の模擬だけ） ⑥2 台とも正本のまま（下の 12/24）。

> 2026-12-24（Linux の「更新する」・fix/linux-update-button・0.2.36）: Linux でもボタンで更新できるようにし、同期の切れた相手の古い版を待ち続ける不具合を直した（`docs/UPDATE.md`）。**残り**: 推論 PC（世代 7）と QNAP（世代 6）が両方とも正本のまま（12/20 から同期していない）。突き合わせが始まらない原因は調査中。

> 2026-12-23（AI の設定を 1 枚に・feat/settings-overhaul・0.2.35）: 利用者「設定が分かりづらい」「LLM を使う作業の入り切りをまとめて」「メインの Noesis だけが ControlDeck の LLM を使う」「OpenRouter も選べるように」。設定 →「AI」（`features/settings/AiCard.tsx`）で、まとめて止める・行き先（ControlDeck を先に／OpenRouter を先に／ControlDeck だけ／OpenRouter だけ）・モデル・作業ごとの入切を変える。元のカードから同じ入切は消した。**値の置き場は今までの settings.json のまま**で、入口は `ai_tasks.py`（TASKS・ROUTES・view・apply）1 つ。作業を足すときは TASKS に 1 行足す。API は `GET/PUT /ai`（管理者）と `GET/PUT /link/ai`（つないだ ControlDeck。link トークン）。ゲートウェイの鍵は封じて受け取る（`link.ALLOWED_SECRETS` の gateway）。ゲートウェイが 401・403 を返したら（＝メインでない・鍵が違う）、その回は順番から外して次の行き先へ回す。「ControlDeck だけ」（`llm.gateway.only`）のときは OpenRouter へ回さない。要求には用途 `X-LLM-Usage: noesis` を付ける（#222 の内容を含む）。

> 2026-12-20（最初の管理者の番号・fix/setup-token-lazy）: QNAP でデータの置き場が空になった事故（15:35 ごろ。外の原因・調査中）の副産物の不具合を直した。置き場が動いている間に空になると、利用者が 0 人になって「最初の管理者を作る」画面が出るのに、**一回限りの番号（setup-token.txt）は起動のときの 1 回しか作らない**ため、番号が無く（setup は必ず 403）QTS のログにも出なかった。直し: ①`GET /auth/status` が「管理者がいない」を見たら番号を用意する（`auth.ensure_setup_token`。照合のときも）②番号の書き込みは `writer.write_file(durable=True)`（ファイルと置き場を fsync。**書き込みはもともとまとめ書きではなく即時**）③起動台本 `Noesis.sh` の待ちを 30 秒 → 180 秒（`QNH_TOKEN_WAIT`）にし、サーバーが答えたら auth/status を 1 回読んで番号を作らせる④台本に `token` を足した（SSH で `sh /etc/init.d/Noesis.sh token` → 番号を出して QTS のログへ 1 度だけ）。試験 `tests/test_setup_token_lazy.py`。**確かめていない**: QNAP 実機（busybox sh の `$((i % 3))`・`log_tool`）。置き場が空になった原因そのものは Noesis のコードには見つからなかった（置き場を消す道が無い。QTS・手作業・別の道具を疑う）。

> 2026-12-13: **探す →「たずねる」を ControlDeck の AI アシスタントへつないだ**（feat/ask-via-controldeck）。ControlDeck が `POST /link/ui-url` で自分の画面の URL を知らせ（link_peers.ui_url・相手ごと）、`GET /link/ask-target` が最新の 1 台を返す。URL がある間だけ「たずねる」の札が出て、押すと新しいタブで ControlDeck の `/assistant?ask=<問い>` が開く（ControlDeck 側が入力欄に入れる。自動では送らない）。URL が無い間は札を出さない。古い ControlDeck は URL を知らせないので札は出ない。版は上げていない。設計は ARCHITECTURE.md 5 の続き。

> 2026-12-14（測定の保存を軽く・4 段目）: `measure_store.save_drafts` が 1 記事ごとに全指紋（約 8.5 万件）を読んでいたのを、その記事の下書きの指紋だけを一意の索引で引く形に直した（300 記事の 1 回: 85 秒・1,800 万行 → 11 秒・520 行。結果は同じ）。`measure_job.pick` も済みの記事を SQL で除く。読み先（read_compare・read_entity）は確認表の × が 1 割を切らないので両方 claims のまま（利用者に戻してもらった）。
> 2026-12-14（更新の間隔を設定に）: 新しい版の確認間隔 `check_minutes`（既定 10 分・5〜1440）・窓までの `quiet_after_minutes`（既定 60 分・旧 hours は読み替え）・窓の最低の間 `window_gap_minutes`（既定 60 分）を設定 → 更新（エキスパート）へ。窓は版ごとに 1 回。GitHub 60 回/時の枠は 2 台×10 分で 12 回。落ち着いたら 1440 へ。詳細は docs/UPDATE.md。
> 2026-12-14（自動更新の窓）: QNAP で自動更新が何日も入らなかった（取得・借りた仕事・まとめ書きで瞬間の暇がほぼ無い）。見つけて `quiet_after_hours`（6）たっても入らなければ、新しい取得・分析・仕事の貸し出しを止める**窓**を最大 15 分・1 日 1 回作って入れる（`autoupdate._window_step`・`rest.set_update_window`）。見送りの回数はメモリだけ。画面（更新・エキスパート）と診断に 1 行。詳細は docs/UPDATE.md「更新の窓」。
> 2026-12-01（自動更新）: **自動更新を入れた**（利用者「ControlDeck のように自動更新するように」）。確認は 1 時間に 1 回（ETag）。新しい正式版を、暇なとき（画面の操作が 10 分無い・夜でない・取得/分析/同期/借りた仕事/まとめ書きが無い）に自動で入れる（既定 入）。QPKG は入れたあと health を待ち、だめなら前の .qpkg へ自分で戻して保留（`rc=90`）。Linux は git の checkout が detach・きれいで、タグが今の版より新しいときだけ（`autoupdate.py`・`proc.run_allowed`・`systemd-run --user` の見張り）。保留は診断の要対応に 1 行。**落とし穴**: 常駐の checkout が作業ブランチ（main）だと自動更新しない（`git checkout --detach v<版>` にすると対象）。同期の版の約束は R1 側（`autoupdate.sync_blocker`・`peer_info` を差し替える）。詳細は docs/UPDATE.md「自動更新」。
> 2026-12-01（4）: **名前を全面的に Noesis へ改めた**（利用者の決定「NewsHub の名前を全て改訂して。インストーラはやり直す」）。Python パッケージ `backend/noesis/`・環境変数 `NOESIS_*`・データの置き場 `~/.local/share/noesis`・systemd `noesis.service`・QPKG 名 `Noesis`（起動台本 `Noesis.sh`・置き場 `.qpkg/Noesis-data`・成果物 `Noesis_<版>_x86_64.qpkg`）・User-Agent・画面の文言。旧い QPKG からの更新の道（互換）は無い。**QNAP は入れ直す**: 旧い QPKG `QnapNewsHub` は App Center で削除する。データを残したいときは旧い版の 設定 → データの移行 で書き出し、新しい Noesis で取り込む（書き出しの印 `qnapnewshub-backup` は旧い版のファイルを読めるよう残した）。常駐の PC はデータの置き場（`~/.local/share/qnapnewshub` → `noesis`）・サービス名・環境変数を読み替える。**通信の約束は変えていない**（ControlDeck と文字どおり一致が要る）: LAN の発見の `qnapnewshub-discover`・`qnapnewshub-here`、鍵を封じる HKDF の info・追加データ `qnapnewshub-link-v1`。署名の鍵ファイル `~/.keys/qnapnewshub-release.pem` も既存のファイル名のまま。CSS の `nh-`・`nw-` は略称なので残した。
> 2026-11-29: GitHub のリポジトリ名を QnapNewsHub → **Noesis** に変えた（旧名は GitHub が自動で転送）。更新の取得先（updater.REPO）・Release の作成先（hub.sh）を直した。（QPKG 名などは 2026-12-01 に改めた）

> 2026-12-01（3）: **画面の作り直し（Fable の設計 `docs/UI-REDESIGN.md`）の段 0〜7 を main へ**（#108〜#120）。行き先は 今週・探す・知識・動き・設定 の 5 つ。携帯は案 A（指に付くメニュー＋下の「探す」入力欄・既定）と案 B（下のタブ）を設定 → 表示 →「移動の仕方」で切り替え。要対応の印は全画面の右上（`useAttention`・軽い `/diagnostics/notice` の items だけを読む）。記事は板（携帯は下・PC は右）、地図は画面いっぱい、設定は普段 11 行＋エキスパート。エキスパートは利用者ごと（prefs の `ui.expert`）。段 2 より前に保存された `display.design=broadcast` は「今週」と読む（`design_v`）。常駐を更新したあと開いたままの画面は、戻ってきたとき新しい版へ読み直す（#117）。同じ日に重複の整理（registry の書き込み・timeutil・net の間隔。#109・#111・#112）。**残り**: 段 8（たずねる・アシスタント。QnapAssistant の統合の backend 待ち）・段 9（片付け。古い 5 デザイン・「前のメニュー/トップに戻す」を 1〜2 版後に消す）・実機の iPhone での確認・QNAP への Release（0.2.5）。実装の状況は `docs/UI-REDESIGN.md` 8 章。

> 2026-12-01（2）: 待ち受けのポートを **8790 に固定**した（利用者の決定。8787 は使わない）。QNAP の別のアプリ（node）が 8787・8788 を使っていたため。TCP の待ち受け・LAN の発見の UDP・QPKG（更新でも 8790 に戻る）・画面の案内・ControlDeck の探し方（8790 だけ）。推論 PC の常駐も hub.json を 8790 にした。
> 2026-12-01: 既定の待ち受けのポートを 8787 → **8788** にそろえた（config.DEFAULT_PORT・QPKG の qpkg.cfg・起動台本・画面の案内・docs）。推論 PC の常駐が 8788 のため。LAN の発見の UDP 8788 とは TCP/UDP で別なのでぶつからない。QPKG の更新時は package_routines が、qpkg.conf の Web_Port・Service_Port がちょうど 8787 のときだけ 8788 に直す（QDK が上書きしない場合の保険。QNAP 実機では未確認）。試験用の 18787 は変えない。

> 2026-12-05: **分散の掲示板 段 3（スキルの台帳）**（feat/skills-registry）。台帳の表（skill_docs・skill_versions）・API（/skills）・移行・評価・画面（/skills）を入れた。入口は `docs/PLAN-board.md` の末尾。**権限の移行**: ControlDeck から台帳へ書く機械には管理者が `PUT /api/v1/board/machines/<つないだ名前>` で `"skills"` を足した roles を与える（読むだけなら read で足りる）。本番の移行は司令塔が ControlDeck 側の手順で行う。

> 2026-12-04: **分散の掲示板 段 1**（feat/board-stage1）。板の表・API・取得（claim・取得の番号）・期限の回収・突き合わせを Noesis に入れた。設計の入口は `docs/PLAN-board.md`。ControlDeck 側の送り箱と MCP は ControlDeck の feat/board-stage1。
> 2026-12-05: **掲示板 段 2（つまずきの台帳）**（feat/pitfalls）。`pitfalls.py`（stumble を指紋で畳む整理の層・別の表なし）・`GET /board/pitfalls`・`/pitfalls` 画面・試験 `test_pitfalls.py`。入口は `docs/PLAN-board.md`「つまずきの台帳」。送る側は ControlDeck の feat/board-stage2-pitfalls。

開発を途中から引き継ぐ人（人でも AI でも）が、最初に読む文書。**新しい段を終えるたびに、この文書の「今の状態」と「次にやること」を更新する**。

最終更新: 2026-12-13（測定の取り出しを measure_extract へ一本化・流れへ接続〔feat/measure-connect。読む元の切り替え〔compare を先に〕と numeric の廃止は利用者の判断待ち。MEASUREMENT.md §6.2〜6.3〕。その前は 2026-12-01（画面の作り直し 段 0〜7・重複の整理。その前は 2026-11-30 の QNAP の読み書きの最小化とメモリの計画〔feat/qnap-io-memory〕。その前は Noesis 同士のデータリンクと負荷の計測〔feat/peer-link〕。その前は 知識の分野 N2〔feat/n2-knowledge-shards〕。その前は 2026-11-29 の画面の共通の形〔feat/ui-refresh〕。その前は同日の C2・C3 を main へ・Claude の確認で単位の無い数の指標を直した）。前回: 2026-11-27（「変化と矛盾」を指標・条件で判定し直した後〔fix/history-metric-cond〕。その前は 2026-11-26（数値パス〔feat/numeric-pass〕の後。その前は ウォッチリストと変化・条件つきの数値の比較・変化点〔feat/watch-changes〕の後。その前は 名寄せの自動化〔feat/auto-resolve〕の後。その前は 取得元の名前の漏れ・物差しの作り直し〔fix/source-leak-yardstick〕の後。その前は 2026-11-25 の Things の取り出しの精度〔feat/extract-quality〕の後。その前は LAN での発見の応答〔feat/lan-discovery〕・軽い翻訳〔feat/translate〕の後。その前はつながりの精度〔feat/link-precision〕・検索の評価の物差し〔feat/retrieval-eval〕）

## 1. 読む順番
1. `AGENTS.md`: 開発の決まり（ControlDeck と同じ。迷ったら ControlDeck の AGENTS.md を正とする）
2. この文書
3. `docs/ARCHITECTURE.md`: **設計の正**（v2・2026-11-24）。食い違ったらこちら
4. `docs/PLAN.md`: マイルストーン（v0.1〜v1.0）と状態
5. `docs/DESIGN.md`: 1 段からの実装の詳しい形（モジュール・認証・API の一覧〔2.5〕・画面〔2.7〕・各段で確かめたこと／確かめていないこと〔2.6・7 章〕）
6. 数値・条件・比較を触るときは `docs/MEASUREMENT.md`（測定の記録の計画と詳細設計・2026-11-26）
7. 必要に応じて `docs/KNOWLEDGE.md`（知識化の最初の案。ARCHITECTURE に統合済み）・`docs/research-free-llm-batch.md`（無料 LLM の 1 回の件数の実測）

## 2. これは何か
- ずっと電源の入っている QNAP（または Linux の PC）で、ニュースを集める・ためる・検索する・集計する・知識に変えるサーバー。**データの正本はNoesis**。
- ControlDeck（GPU のある PC 上の個人 AI 基盤。https://github.com/souten-yd/ControlDeck ）は「重い分析の係」で、API でつなぐ（v0.3）。ControlDeck は電源を切ることがあるので、Noesisは単体で集め続ける。
- 文章の分析（概要・要素の取り出し・まとめ）は、**Noesisから OpenRouter の無料 LLM を積極的に呼ぶ**（ARCHITECTURE 5.1。QNAP 自身では LLM を動かさない）。
- 対象の機械: QNAP TS-253Be 相当（Intel Celeron J3455・x86_64・メモリ 16GB）。正確な型番は未確認（利用者の記憶は「TS-254BE」だが、その名の機種は見つからなかった）。QPKG は x86_64 向け。

## 3. 今の状態（2026-11-29）
| PR | 中身 |
|---|---|
| #1 | 0.5・1 段: ControlDeck のニュースの核を移植（取得・目録 472 件・取得先ごとの間隔と履歴・通信確認・一覧の巡回・フィードの生成・記事 DB・FTS5・画像・Google ニュース・チャンネル・好み）、OpenRouter の下ごしらえ（20 件ずつ。2026-11-24 に 30 → 20、理由は research-free-llm-batch.md の追記・上限・送り直し）、認証（管理者の session・読み取りの API トークン）、暗号化した鍵、`./hub.sh` |
| #2・#3・#4 | 設計: 知識化 → 設計 v2（ARCHITECTURE.md）→ 無料 LLM を QNAP 側の主力に・新着の傾向・診断 |
| #5 | 画面（React ＋ Vite。ControlDeck の 5 デザイン・まとめのバブル・取得先の管理・設定・ログイン）・PWA とアイコン（iOS・QPKG 用）・E2E |
| #6 | v0.1: Write Coordinator（まとめ書き 30 分）・お休みモード・診断・systemd のユーザーの単位の生成 |
| #9 | v0.1: QPKG（x86_64）`./hub.sh qpkg`・QTS の模擬での確かめ（`packaging/qpkg/test/run-sim.sh`）・LAN に待ち受けるときの最初の管理者の一回限りの番号（`NOESIS_SETUP_TOKEN=1`）。docs/QPKG.md |
| 更新（0.1.1） | 署名つきの Release（Ed25519）・更新の確認（1 日 1 回・ETag・メモリだけ）・QPKG の入れ替え（切り離した子で `sh <qpkg>`）・前の版への戻し・設定の更新の節・ホームの知らせ・診断。docs/UPDATE.md。`./hub.sh release <版>` が Release の台本（作るだけ。実際の Release は司令塔が作る） |
| ニュースステーション（feat/news-station・2026-11-30） | トップ最上部に分野ごとの「今週の流れ」とトップニュースカード（めくる）。分野は機械で振り分け（取得先の目録の分野＋題の語）・話題は events・順位は出どころ数ほか・LLM は分野ごとに 1 回（用途 digest・1 日 10 回前後）・数字は材料にあるものだけ・表 station_weeks に 8 週。`station.py`。ARCHITECTURE「ニュースステーション」・DESIGN 34 章。**未確認**: 実データでの振り分けの精度・実 LLM の質・分野の編集画面（API だけ） |
| 分析（第 1 版） | 集計の表（`analytics.py`・まとめ書きと同じトランザクションで増分・作り直し）・`/api/v1/analytics`（概要・推移・ホットトピック・取得先・比較）・画面「分析」（ECharts 5.6.0 を遅延読み込み）・ホームの上位 5。PLAN v0.4 の一部を前倒し。ARCHITECTURE 7・7.5・11 章の「実装と違った点」、DESIGN 9 章（速さの実測） |
| v0.1.1 | **Release 済み**（GitHub の Release、署名つき） |
| v0.2 前半（feat/llm-worker） | 無料の外部 LLM の係（予算 1 日 800 回・1 分 15 回・用途ごとの割り当て・夜の後回し・モデルの順番と切り替え）・**ControlDeck のゲートウェイ**（OpenAI 互換。先に使い、つながらなければ OpenRouter へ）・概要と要素の取り出しを 1 回の呼び出しで・物（entities）と fact（claims）の保存・`/api/v1/entities`・画面「物」・カードの札・`./hub.sh llm-try`。ARCHITECTURE 5.1 の「実装と違った点」・DESIGN 10 章 |
| v0.2 後半の一部（feat/events-trends） | イベントへの粗いまとめ（`events.py`・表 events／event_articles・まとめ書きで増分）・イベントの画面・ニュースの「ほか N 件」・イベントの要約（用途 event・既定 100）・新着の傾向（分析の節）と「今日の傾向」の解説（用途 trend）・物のホットトピック。ARCHITECTURE 4・7.5 の「実装と違った点」・DESIGN 11 章 |
| v0.3 Noesis側（feat/link-controldeck） | **ControlDeck とつなぐ**: ペアリング（6 桁・10 分・総当たり制限・`link.py`）・scope=link のトークン（管理 API 不可。試験が全ルートを調べる）・封じた鍵の受け取り（ECIES・許可は openrouter だけ）・`GET /changes`（trigger の `change_log`・`changes.py`）・仕事の列（`jobs.py`。lease・冪等・期限切れは claim で列へ。作り手は claim のとき）・画像の受け取り（`artifacts.py`。形の検査・hash の重複・AI 生成の印）・調査の記録・つなぐ画面（`LinkCard.tsx`）・診断の「つないだ ControlDeck」。ControlDeck 側は別の PR。DESIGN 3 章・ARCHITECTURE 5 章の「実装と違った点」 |
| v0.2 後半（feat/search-storage） | **日本語の全文検索**（trigram＋英語 porter の 2 つの索引・BM25・短い語は LIKE・古い DB はバッチで作り直し）・**本文の取り出し**（Trafilatura・robots・Zstandard の BLOB・1 日 200 件・1 分 6 件・取れない記事は二度と試さない・下ごしらえは本文の頭 1,500 文字）・**保存の圧縮**（1 年より古い記事の抜粋を圧縮・索引から外す）・性能の実測（`backend/tools/bench_search.py`）・画面（「本文あり」の印・設定・診断）。ARCHITECTURE 8・9 章の「実装と違った点」・DESIGN 12 章 |
| v0.5 知識グラフ（feat/knowledge-graph） | **統合の土台として汎用に**: 表 documents・news_documents（記事の対応）・evidences・relationships・entity_notes・entity_cards（`kg.py`・`kg_view.py`・`kg_job.py`・`kg_router.py`）・機密の区分の引き継ぎ（既定は public だけ・confidential は管理者だけ）・LLM の型つきの関係（下ごしらえの同じ 1 回の呼び出しに relations。引用が原文に無ければ「推測」）・co_occurs の集計（夜・回数 3・比 2）・履歴と矛盾（読むときに計算）・知識カード（概要は夜に変化のあった物だけ・メモは別の表に即時保存）・知識の地図（Cytoscape.js 3.33.1・`POST /graph/neighbors`）・Obsidian の書き出し（zip）。試験 351 件・性能 P95 216 ms 以下（10 万件の模擬）。ARCHITECTURE 6 章・DESIGN 13 章 |
| v0.6 検索の道具の API（feat/retrieval-api） | **ControlDeck の MPKR が使う道具**（`retrieval.py`・`retrieval_router.py`・`rcache.py`）: `POST /retrieve/seeds`（全文 OR・物・イベント・ニュース以外の文書）・`POST /graph/neighbors` の拡張（向き・時系列・矛盾だけ・ハブの抑制・次数）・`POST /graph/ppr`（局所 push 法）・`POST /retrieve/evidence`・`GET /research?topic=`・**区分の強制**（link のトークンは、つないだときの設定 `link.allow_confidential` の範囲だけ。既定 public）・版つきメモリキャッシュ・時間と大きさの上限・datetime の警告 0。ARCHITECTURE 8 章（v0.6）・DESIGN 15 |
| v0.7 前半（feat/connectors） | **収集の connector の枠組み**（`connectors.py`・種類 feed／api／historical／change／discovery／market・取得の間隔・1 日の件数と通信量の予算・鍵〔任意〕・利用条件の記録〔`connector_terms.py`。未確認は既定で切〕・取得先の管理の「connector」の節）・**保存の段 L0〜L4 と昇格**（`docstore.py`。documents.tier・document_promotions・昇格の規則）・論文の同定（document_aliases）・document_links・Metric の時系列（metric_points）・L0 の検索（doc_fts）・connector: GitHub の発見とスターの急増・HF の新しいモデルと派生版・OpenAlex・Crossref・Semantic Scholar・HN 検索・Sitemap・変化の検出（既存の RSS・Release・arXiv・HN・HF は載せ替え）。試験 376 件。ARCHITECTURE 10 章の続き・DESIGN 14 章 |
| v0.8 収集の connector（feat/connectors-v08） | 日銀・e-Stat・国会会議録・e-Gov 法令・EDINET・DefiLlama・CoinGecko・GDELT・PyPI・npm・OSV（`conn_v08.py`）。**鍵が要る 3 つ（e-Stat・EDINET・CoinGecko）は `Spec.key_required`＝鍵が無いと入にできない**・数値は Metric（名前空間 `SUBJECT_KINDS`。rwa_token と digital_security は別）・法令は版ごとの law（meta.stage）・`ids.ref` で同じ物を 1 件に・GDELT は未確認の印。試験 606・E2E 269。**実走（鍵なし各 1 回）で GDELT は 429**。ARCHITECTURE 10 章の続き・DESIGN 24 |
| Things の脳（feat/things-brain） | 画面の「物」を **Things** へ（API の道は互換）・**カードの帯**（定義・状態・確かさ〔根拠の数だけで決める〕・根拠の数と新しさ）・**関係を型ごとに**（上位・下位・仲間・使う・使われる・置き換え・矛盾）・夜のカードの LLM に**定義・状態・未解決の問い・反対の見方**（材料に無い数字・英字の名前を捨てる）・主な数値・**つなぐ候補**（リンクされていない言及。押すと確定）・**まとまり（Louvain）と MOC**（`/moc`）・**全体の地図**（最初に主要 1,500 点・検索は強調／絞る・ローカル深さ 1〜3・孤立した点の切り替え）・**LLM の脳の API**（`/things/{id}/context`・`POST /things/context`・`/things/lookup`）・Obsidian の書き出し（frontmatter・Connections・Open Questions・`_MOC/`・README）。`things.py`・`things_router.py`・`features/knowledge/mapLayout.ts`・`pages/Moc.tsx`。試験 11 件・性能 P95 73ms 以下（10 万件の模擬）。ARCHITECTURE 6 章の続き・DESIGN 16 |
| Things の取り出しの精度（feat/extract-quality） | **機械の除外**（`thing_filter.py`）・**版・repo の寄せ**（`entity_merge.compute_variants`）・**関係の型 made_by／develops と定義域・値域の検査**（型 other は作らない）・**根拠の段階**（exact／paraphrase／none・`evidences.tier`・`claims.stated_at`）・**gleaning**（`prep.run_gleaning`）・プロンプト ex3→**ex4**（fix/generic-things: 一般名詞・カテゴリ・説明的な句の機械の規則 `thing_filter.generic_phrase`・DESIGN 23）。夜の掃除は `kg_job.aggregate`。ARCHITECTURE 6 章の続き・DESIGN 21。**ex4・gleaning は本物の LLM で未測定**（次: `./hub.sh llm-try` で質を見る）。 |
| 取得元の名前の漏れ・物差しの作り直し（fix/source-leak-yardstick） | 媒体名の接尾辞違い（Ars Technica AI・WIRED Japan）と YC の期の表記（YC W24）を物にしない（`thing_filter`）。物差しの検査 `checks.py`（正解が DB に無い物を指す問いを、作るときと測るときに警告）。問いと基準値を 2026-11-26 に作り直し（古い問いは通常 14/60・橋渡し 80/100 が消えた参照を指していた）。DESIGN 17.2 |
| 検索の精度・密度（feat/retrieval-boost・2026-11-26） | LLM なしの 2 つの手を入れた: ①3 文字未満の日本語の語を fts5vocab で「その語で始まる 3 文字の語」へ広げる（短い語だけの問いは検索・ほかの語があれば加点だけ）②主張に当たった上位 3 件の根拠文書・主語の物を種に足す（重複は加点）。文脈の前置は差なしで見送り。通常 60 の ② R@10 0.682→0.702・③' 0.776→0.817、短い語の問い 50 で 0.658→0.817。ARCHITECTURE 12.2・DESIGN 27 章。`--build-short`・`breakdown.py` を足した |
| 検索の評価の物差し（feat/retrieval-eval） | **統合の段 I0 の前倒し**（`backend/tools/eval_retrieval/`・`./hub.sh eval-retrieval --data <評価用 DB のコピー> --questions <json> --out <md> [--build]`）: 評価のハブの DB から**規則と雛形だけで**（LLM なし）問いを作る（事実・比較・変化・複数の文書・関係・日本語の問い→英語の記事の 6 種類。各問いに文書・物・主張・関係・イベントの正解）。5 つの道（①全文 ②種 ③種＋周り ④種＋局所 PPR ⑤物の文脈）を既存 API で流し、Recall@5/10/20・MRR・nDCG@10・**文脈の密度**（1,000 トークンあたりの正解の根拠）・時間 P50/P95 を種類ごとに出す。**問いと結果は実データ由来なのでリポジトリに入れない**（非公開の評価の置き場）。DESIGN 18 章 |
| つながりの精度（feat/link-precision） | **つなぐ候補の雑音を減らした**（一般語・長い名前の一部・大文字小文字・媒体名・種類／短い語。実データ 1,089 → 193 件・無作為 30 件の誤り 14 → 4）・**名寄せ**（規則で確かな組は夜に自動、迷う組は候補で管理者が確定。記事・主張・関係・別名・集計を付け替え、`entity_merges` の記録で完全に戻せる）・**まとまりの名前**（番号でなく「代表・特徴の語」）・**全体の地図の名前の出し方**（上位 24 点だけ・拡大するほど出す）。`entity_merge.py`・`things.py`・`pages/Entities.tsx`。試験 9 件。ARCHITECTURE 6 章の続き・DESIGN 18 |
| 検索の改善（feat/retrieval-density） | 物差しの基準値の弱い所 3 点: ①文脈の密度（text の context は URL でなく「出どころ 日付 d<id>」・evidence に `label`・`compact`）②**主張を種に**（`claim_fts_*` の全文索引・`/retrieve/seeds` が `kind: claim`）③**周りの点数**（`/graph/neighbors` に `seed_scores`・`q` → 辺・物の `score`。必ず元の種より低い）。③ R@10 0.634→0.762・主張 R@20 0→0.85・⑤ 文脈 1068→752 トークン。下がった所（② 複数の文書など）と理由は評価の置き場。ARCHITECTURE 8 章の続き・DESIGN 17.1 |
| 接続の深さ・会合・カードの形（feat/depth-cards） | **既定の深さは 1・つなぐ問いだけ最大 5**（`retrieval.expand_meet`・`depth_plan`・`POST /graph/expand`・会合の加点 +0.3・最初の会合の段 +1 で止める）・地図のローカルの深さ 1〜5・カードの固定の形（context text／画面）・カードの夜の仕事の診断（通信の失敗は数えず再試行）。橋渡し R@10 0.323→0.446・普通の問いは下がった問い 0。物差しに橋渡しの問い（`--build-bridge`）と道 ③'。比較は nDCG が下がる。ARCHITECTURE 6・8 章の続き・DESIGN 21 |
| 名寄せの自動化（feat/auto-resolve） | **利用者の操作なしで寄せる**（`auto_resolve.py`・`wikidata.py`）: 段 1 規則（従来）→ **段 2 Wikidata**（名前を日英で `wbsearchentities`・説明が種類に合う 1 件だけ QID・同じ QID を自動で寄せる・QID と説明を `entity_wikidata` に保存・1 晩 500 回・2 秒おき・429 は待って続ける・結果は `wikidata_cache`）→ **段 3 LLM**（決まらない組を 20 組ずつ・用途 `resolve`・same で確かさ 0.85 以上だけ・different は二度と聞かない）。機密・allowed 以外は外へ送らない。記録は `entity_merges`（段 `mode`・根拠 `basis`）・戻せる。画面は「最近自動で寄せたもの」と「戻す」だけ。診断に段ごとの数。ARCHITECTURE 6 章の続き・DESIGN 25。**1 晩ぶんの実走・有料モデルでの質は未確認** |
| 数値パス（feat/numeric-pass） | `numeric.py`: 本文全体から規則で「数字＋単位」の文を選び（前後 1 文・見出し・表の行つき）、候補のある記事だけ 5 件ずつ 1 回、数値ごとの平らな固定の欄（quote 先・条件 6 欄は null 可）を構造化出力で聞く → 渡した文に照らす検査 → 規則と合流して claims.cond へ。夜の埋め戻し・1 日の上限つき・設定 `llm.numeric_enabled`（既定 入）。**本物の LLM での歩留まりは未測定**（`./hub.sh numeric-try`・DESIGN 26.3） |
| ウォッチと変化（feat/watch-changes） | **ウォッチリスト**（`watch.py`・表 `watch_items`・画面 `/watch`。既定は空）と **「前回から何が変わったか」**（`GET /watch/changes`。LLM なし・読むだけでは起点は進まない）・**条件つきの数値の比較**（`bench.py`・`claims.cond`・`GET /metrics/compare`。条件の違うものを平均しない・条件は文からの規則）・**変化点**（`changepoint.py`・カードの context にも）。物差しに変化・比較の問いと道 ⑥ を足した（変化 R@10 0.636→0.819・比較 0.316→0.437。限界は DESIGN 26）。意見の違い・トピックの分類は設計のメモだけ（ARCHITECTURE 12.1） |
| 軽い翻訳（feat/translate） | **QuickMT 英→日（CTranslate2 int8）**（`translate.py`・`translate_flow.py`・`translate_router.py`・表 `news_translation`・`news_tr_cache`）: エンジンの枠・モデルを利用者の操作で取得（設定の「翻訳」・版と sha256 固定）・用語の保護（印 `ZQnZ`）と対訳表・訳の検査（落ちた文は原文のまま〔未訳〕）・文ごとのキャッシュ・全文検索の索引に訳を足す（「概要（日本語）」の列）・LLM が使えないときは題と本文だけ・重要な記事の本文は空き時間に 1 日の上限まで・開いたとき訳す API・`translate_hq` の仕事（実行は ControlDeck 側）・画面の「機械翻訳」の印と原文・診断の節。ARCHITECTURE 8.5・DESIGN 19。**物差しでは点数は変わらない**（飽和。評価の置き場の md）。依存は ctranslate2 4.6.2・sentencepiece 0.2.0（manylinux2014 の最後の版。上げない） |
| #8 | v0.1: 取得のエンジン（ETag/Last-Modified・Adaptive Polling とバックオフ・URL の正規化と SimHash の近い重複・CSV/OPML・出どころの種類）。実走で 5 件中 4 件が 2 回目に 304 |
| 丸が必ず重ならない・流星（feat/map-meteor） | **どの型の配置も最後に `mapgrav.separate`（重なり 0 まで離し、収まらなければ全体を広げる）**。画面は倍率を計算で決める（`autoFit`）＋再配置・足した点のあとに `separateCircles`。新しい型「流星」（`meteor_layout`・次数が主・大きい点ほど中心・親の周りに集まる・別の表 `map_layout_meteor`・API の mx/my/mimportance）。数字と、力で整える案を捨てた理由は ARCHITECTURE 6 章の続き・DESIGN 34。残り: 実機の iPhone・QNAP の夜の計算時間 |
| 銀河の地図（feat/galaxy-map） | 重力の地図の見た目を Obsidian・Nebula 風に作り直した（丸 2〜9・放射状の葉・色はまとまり・光・設定の枠・型の保存）。ARCHITECTURE 6 章の続き・DESIGN 20 |
| 重力の地図（feat/gravity-map） | **丸の大きさ＝重要度（検索で当たった回数・カードを開いた回数・直近の記事・関係の中心性）・付随する点は大きな点の周りに**。夜に ForceAtlas2（依存なしの Python・Barnes-Hut）で配置して保存（`mapgrav.py`・`map_layout`・版）。数えはメモリ→まとめ書き（`entity_usage_daily`）。画面は sigma.js＋graphology（Cytoscape は外した）。保存が無いときは従来の塊（フォールバック）。計算 1,500 点 約 4 秒・5,000 点 約 13 秒（開発の PC）。**QNAP 実機の計算時間は未測定**。記録は ARCHITECTURE 6 章の続き・DESIGN 19 |
| 発見の応答（feat/lan-discovery） | LAN に出しているときだけ UDP 8790 で ControlDeck の「探す」に答える（名前・版・URL の候補・公開鍵の指紋。秘密なし・1 秒あたりの上限つき）。設定の「待ち受け」で切／ポート変更・「つなぐ」の画面に LAN の URL を表示。DESIGN 3.5。落とし穴: QTS のファイアウォールが UDP を止めると見つからない（URL を手で入れれば従来どおり） |
| QNAP の読み書きの最小化（feat/qnap-io-memory・2026-11-30） | **まとめ書きの間隔を選択制に**（5 分〜24 時間・既定 1 時間・古い値は近い選択肢へ）・溜まった件数／量の上限を画面で選べる・`Coordinator.status()` と `GET /diagnostics/write-status`・停止で負荷の点も必ず書く。**読み込みの削減**（`filecache.py`: settings・channels・sources・hub を変わるまでメモリから）。**測る道具**（`loadlog.io_hourly`: 1 時間あたりの書き込み・読み込みのバイトと回数・まとめ書きの回数。要約の `io`・負荷の詳細の表）。**QPKG の起動の台本**（`packaging/qpkg/shared/ram-stage.sh`: python・site・app・web を tmpfs へ展開して動かす。失敗したらディスクのまま）と **16GB の予算**（docs/QPKG.md）。**未確認**: QNAP 実機（`/dev/shm` の大きさ・mount・busybox・展開の時間・実機の書き込み量）。QPKG はまだ作り直していない（次の Release で入る） |
| ルートマップ・機能マップ・関所の検査（2026-11-30・feat/route-feature-map。QnapAssistant の統合の段 1） | **`route_map.py`（情報の流れ。28 本・作成中 1 本）・`route_verify.py`（地図とコードの一致・守りの裏付け・認証の無い API・外への出口・LLM の入口・subprocess）・`feature_map.py`（機能 22 件）**→ `docs/ROUTE-MAP.md`・`FEATURE-MAP.md`（生成物。`./hub.sh route-map`・`feature-map`・`route-verify`・`check`）。診断の画面に「ルートマップ」「機能マップ」。**関所へ寄せた道**: 設定の LLM ゲートウェイは `egress.lan_client`（私的は通しメタデータは通さない）・評価の CLI は `llm.trial_complete`（台帳に数えず金庫の検査と 400 回の上限）・subprocess は `proc.py`（許した命令だけ）・CLI のハブ確認は `egress.local_status`。AGENTS.md「道は関所に集める」。落とし穴: **peer-link（#79）の追う側は素の httpx を直に使っていたので `egress.lan_sync_client`（同期版の LAN の関所）へ寄せた**（route_map の `peer-link` は active・`WIP_FEATURES` は空。別ブランチの道は `status="wip"` で地図に先に載せられる）・生成物は ROUTE-MAP → FEATURE-MAP の順に作る（資料の一覧に入る）・画面を build していない環境では `GET /{path:path}` が登録されない（PUBLIC_OPTIONAL）|
| C2 形（☑ 2026-11-28） | **測定の記録の形を加算で**: `measure_vocab.py`（分野の条件・指標・単位・名寄せ。標準ライブラリだけ。bench が委譲）・`measure_store.py`（measurements／measurement_conds／measurement_conflicts の表・`claims.cond` からの移行・fingerprint で冪等・`--dry-run`・`--undo`・`./hub.sh measure-migrate`）。移行分は `scope=legacy`・`confidence=none`・`span=null` で比較の確定に使わない。`/metrics/compare` は claims のまま。backend 724 件合格（当時。現在は 774 件）。MEASUREMENT §2・6.1 |
| C3 結び付け（☑ 実装のみ 2026-11-29・物差し C6a 未） | **S1〜S2・S4・S6**: `measure_blocks.py`（構造のブロック）・`measure_extract.py`（全部の位置つき候補・適応の予算・規則の結び付け・原文の揃え）・`measure_store.save_drafts`（fingerprint 冪等・衝突の記録・版を上げた行は `superseded`）・`./hub.sh measure-extract`。**合成の試験だけ**。実データの物差し（C6a）・結び付けの正確さ・原文に無い条件 0 の数値は未測定。MEASUREMENT §3・6.1 |
| 再レビュー #9（2026-11-29） | 助数詞・日付・見出しの数の除外、指標を数値ごとに最も近い語へ（並列は順番で 1 対 1）、位取り（万・億・千・桁区切り）、単位の正規化（$ / USD / 円 / ¥・tok/s / tokens/s）、範囲と「約」、from…to… の両端、価格の通貨・税、値が戻ったときの active の逆転（古い本文の保存し直しで最新の本文を失効させない・戻す行と条件の位置も更新）、claims.cond が変わったときの移行分の条件の入れ替え、移行済み DB の旧い単位表記でも増やさない、CLI `--limit` の既定 0（全件）。backend 774 件合格。MEASUREMENT §6.1 |
| 最終レビュー M-1（2026-11-29） | C3 の単位の走査を `measure_vocab` の正規化に一本化（`t/s`・`tokens/second`・`msec` を落とさない・税込は同じ節の最も近い価格 1 つにだけ付ける）。backend 774 件合格。MEASUREMENT §6.1 |
| Claude の取り込み前の確認（2026-11-29） | 実データの写しで移行（冪等・戻せる・`/metrics/compare` 不変）と取り出しを確かめた。節の見出しの「メモリ」「価格」が単位の無い数（引用番号・版・層の数・設定値）に付く誤りを直した: **単位の要る指標（速さ・時間・金額・大きさ）は単位の無い数に付けない**（表のセルは除く）。通貨の印の無い数は価格にしない（MEASUREMENT §6.1） |
| 知識の分野の検索を bigram へ（2026-11-30・feat/knowledge-bigram） | **分野の全文検索を、2 文字ずつ（bigram）の 1 つの索引＋「合う語の数が先・点が次」の順位づけへ置き換えた**（`knowledge/shardstore.py`。`docs_bi`・`chunks_bi`。古い trigram の表と `*_fts_word` は廃止）。2 字の語だけの問いが引ける・1 字の語は候補に含まれるかで数える（全部 1 字なら LIKE）。古い DB は開くとき 1 回だけ作り直す（1 つの取引・meta の `fts` が印）。落とし穴: 索引は中身を持たない（contentless_delete）ので、消すときは chunks の行から rowid を作る・抜粋は chunks から取る・句読点は索引に入らない（句は並びだけで当たる）・古い DB のファイルは縮まない。ニュース側の検索は未変更（別の PR）。評価は ~/ControlDeck-評価/2026-11-30-日本語の全文検索の方式の比較.md |
| 知識の分野の検索の改善（2026-11-30・feat/n2-search-or-bm25） | **分野の全文検索を、語に分けた OR＋BM25 の順位づけ＋句の一致の加点にした**（`knowledge/shardstore.search_text`）。日本語（3 文字以上）は trigram・英語は語幹（porter の語の索引 `docs_fts_word`・`chunks_fts_word` を足した）。順位づけは news の `searchindex.rank_any` を使い回し（二重に作らない）。題・要旨は本文の補助（重み 0.2）。区分（scopes）の守りは不変。古い DB は開くとき 1 回だけ語の索引を写す。N4 の写し（1,500 件・120 問）で Recall@10 全体 0.67→0.94・離れた語 3 つ 0.00→0.83。評価は ~/ControlDeck-評価/2026-11-30-N4の写しでの移行と影の読み.md の 8 章。落とし穴: FTS5 の `snippet()` を 1 件ずつ `rowid=? AND MATCH` で呼ぶと遅い（取り出した本文から切る）・題・要旨と本文の同じ語を二重に数えると雑音（実測で重み 0.1〜0.2 が最良）・ControlDeck 側の `hub_link.call` は呼ぶたびに 22 ms かけてクライアントを作る（Noesis 側は keep-alive で 6 ms） |
| 世代のバックアップ（2026-12-04・feat/backup-generations） | 金庫の前提。`backup.py`・`backup_router.py`・CLI `backup-gen`。日ごと 7＋週ごと 4 世代を別のディスクへ（sqlite backup API・quick_check・tar.gz）、戻す前に今の状態も 1 世代・月 1 回の戻す試験・診断・休止中と未設定では動かない。**migration.TOP に knowledge/ を足した**（漏れていた）。画面は未（API・CLI だけ）。置き場を設定するまで何も作らない（診断が warn）。ARCHITECTURE 9 章の続き |
| 情報収集の強化 S1・S2（2026-11-30・feat/collect-s1s2） | **漏斗の計測**（`funnel.py`・診断の「収集の漏斗」。取得先・connector・日ごとに 発見→落とした→保存→本文→要約→抽出）・**Sitemap の自動発見と差分**（`sitemap_discover.py`・画面から候補→調べる→追加）・**礼儀の自動調整**（`politeness.py`・AutoThrottle の式・Retry-After・Crawl-delay）・GDELT の問いを関心から（公開の物だけ）・OpenAlex の鍵を必須に。ARCHITECTURE 10 章「情報収集の強化」。落とし穴: 漏斗は日ごとの流量（コホートではない）・politeness は net.get の 1 か所で全取得に効く（試験は conftest が待ちを無効化）・sitemap 状態は connector-state.json の sitemap.sites.<host>・Protego は venv に無く robotparser で動く |
| 地図の上限（2026-11-29・feat/map-limits） | 利用者「地図の点数制限をもっと緩和・後からベンチマークして決定」。**点・線・孤立・まとまりの上限を設定 `map.limits` に**（既定 10,000 / 30,000 / 500 / 2,000 / 10,000・天井 100,000 / 300,000 …。API が使った値を `limits` で返し、画面は固定の数を持たない。設定の「知識の地図」の節・数はエキスパート）。点の番号の `IN (?,…)` を `json_each(?)` へ（40,000 点の試験）。画面は点 4,000 超で動かす間は線・名前を省く等。**`./hub.sh map-bench`** で点の数ごとのサーバー・描画・操作を測って既定を決める（結果と決め方は ARCHITECTURE 6 章「地図の上限」）。落とし穴: 点の大きさの自動調整の格子が 40px 固定で 2 万点が 8.9 秒（直した）・`Math.max(...配列)` は約 10 万点で落ちる・`./hub.sh map-bench` の測定用サーバーは SIGTERM で止まらないことがある（`ss -ltnp | grep 18799` で確かめる） |
| 地図の初期表示（2026-12-04・feat/map-performance） | 利用者「知識の地図も、抜本的に初期表示を軽量化できないか」。設計と実測は `docs/design-map-performance.md`。**①1 回で描く**: `KnowledgeMap.tsx` の `draw` は新しいグラフを sigma につながずに組み立て、最後に `sg.setGraph` で 1 回だけつなぐ（つないだまま足すと sigma が点 8 回・線 3 回計算していた）。丸の倍率は `mapLayout.frameScale`（sigma 3.0.2 の変換と同じ式）でつなぐ前に決める。**②最初の 1 枚 → 全体**: `GET /things/map/overview?first=1500`（`things.overview` の `first`。全体と同じ順位の先頭・応答の `first` に全体の degree と見える範囲）を先に描き、描けたら全体を取りに行って入れ替える（銀河だけ・触っている最中は入れ替えない）。既定の 1 万点・3 万本で最初の絵まで PC 1.48 → 0.26 秒・携帯の模擬（CPU 1/4）3.14 → 0.50 秒。測るのは `./hub.sh map-bench --viewport 390x844 --cpu 4`。落とし穴: sigma は空のグラフのとき render が途中で戻り、座標の変換の行列が古いまま（空のグラフで `graphToViewport` を測らない）。グラフは描くたびに作り直すので、sigma を作った所の閉じ込めた `g` を使わない（`graphRef.current`）。試験は `e2e/map-first.spec.ts`・`tests/test_map_limits.py`。 |

| PC の配置（2026-12-04・feat/pc-layout） | 利用者「PC 向けにも並行して最適化して」「まとめをいい感じにして」。設計は `docs/design-pc-layout.md`。**今週**: 上に「要点」（全体の 3 行・今朝｜今週・全文と出典は板。`features/news/DigestBrief.tsx`）、以前の 2 つのバブルは新しい「今週」では出さない（古い 5 デザインはそのまま）。PC（1024px〜）は分野のカードを横送りにせず格子（`NewsStation` の `layout="grid"`）。**出来事・物**: 1280px〜は一覧と 1 件の 2 列（`layouts/SplitView.tsx`・j / k）。`/events` と `/events/:id` は同じ部品が受ける（絞り込みを残すため。App.tsx の route は 1 行 1 つのまま＝feature_map が読む）。**カードの 2 段組み**は `.pc-cols`（container query。入れ物が 960px 以上）。試験は `e2e/pc-layout.spec.ts`（撮影つき）。落とし穴: 殻の左から出るメニューは PC でも DOM にあり `role=dialog aria-modal` を持つ（閉じているときは inert）。「板が開いているか」は `:not([inert])` を付けて調べる。auto-fit の格子は、全幅の子（1 / -1）があると空の列がつぶれない（枚数を変数で渡して等分した）。 |
| 画面の共通の形（2026-11-29・feat/ui-refresh） | 利用者「使いやすい UI/UX・見てて楽しくなるデザイン」。`components/ui.tsx` に共通の部品（`PageHeader`・`Segmented`・`ChipLink`・`TypeBadge`・`Delta`・`Meter`・`LoadingRows`・`ErrorNote`・`EmptyState`）を置き、分析・イベント・Things・ウォッチ・主題の入口・取得先・診断・設定・知識の地図・ログインをそれに寄せた（ページごとに書いていた選ぶボタン 3 か所・札 8 か所・種類の札 3 か所・読み込み中と空の表示をまとめた）。Things とイベントの一覧はカード（種類の色＝地図と同じ・数を大きく・新しい動きに点）、分析の札に変化の矢印、取得先は状態ごとの数で絞れる、メニューは「読む・調べる・整える」。押せる所は 44px。動きは `index.css` の `nh-*`（動きを減らす設定でもフェードと点の明滅は残す）。API・backend は変えていない。決まりは DESIGN.md 29 章。E2E `look.spec.ts` 13 件 |
| 知識の分野 N2（2026-11-30・feat/n2-knowledge-shards） | **知識の正本の器と口**（`knowledge/`・`knowledge_router.py`）: 分野ごとの DB（索引と本体の 2 ファイル・状態 常駐／索引のみ／休止・本体は LRU で閉じる）・**公開と金庫を別のフォルダ・別の接続に**（金庫は連携の鍵 `vault` と本人のログインだけ・Noesis の LLM に入らない〔構造・印・汚染・試験の 4 重〕）・**入口 intake 1 つ**（policy を一度だけ決める。規格は ControlDeck の判定済み policy に従う）・スコープつきの検索・読み出し・書き込み・`GET /changes?shard=`・設定の「知識の分野」。PC のデータはまだ移していない（N4〜）。ARCHITECTURE 14.6・DESIGN 30 |
| 物・関係・主張の物差し（2026-11-30・feat/eval-extract） | **`./hub.sh eval-extract`**（`backend/tools/eval_extract/`・MEASUREMENT 5.3）: 正解（評価の置き場の `noesis-gold/`・原文から別に付けた 58 記事）と DB の物・関係・主張を突き合わせ、物の P・R・F1・種類・誤りの分類・記事数別・関係の P・R・述語違い・向き違い・確かさの閾値ごとの表を出す。DB は `mode=ro`・LLM なし・通信なし。判定の規則は `tools/eval_extract/names.py` の 1 か所（試験 `test_eval_extract.py` が固定）。基準値は評価の置き場の 2026-11-30-物と関係の基準値.md（物 P 68.7%・R 38.5%、関係 P 25.5%・R 7.4%）。落とし穴: 正解は主題の物だけなので適合率は下限・再現率は入力（題＋抜粋）が上限を決める（題＋抜粋に出る物だけの再現率も併記）・確かさ（0.7〜0.9 の 3 値）と根拠の段階（全部 exact）は関係の正しさを区別しない |
| 関係の後処理の直し（2026-12-01・fix/rel-postprocess） | 保存した返事（e05・本番の設定・relfix）の関係を、後処理の段ごとに数えると、正しい関係を失う主因は**確かさの閾値**（e05: 85 → 59 のうち 23 本）。`rel_quality.score` を「素点の合計に閾値」から**関門**へ（引用に端が出ない・一般語・残る develops・弱い型で手がかりも題の端も無い → 出さない／他は出す）。人 made_by 組織 → part_of（肩書きの手がかりつき・`rewrite`）。supports の対応先に組織を許す。`VERSION` を rq2 に（`./hub.sh post-extract` で既存の DB を付け直す。**本番へは未適用**）。**`eval-extract --replies` に「後処理の段ごとの内訳」**（`replies.stages`・段ごとの TP を失う／FP を消す・rewrite の前後）を足した。数字は評価の置き場の 2026-12-01-関係の後処理の直し.md（dev で作り confirm を 1 回だけ測った）。落とし穴: **`eval-extract` の採点は物の上限（MAX_ENTITIES=8）・関係の上限（MAX_RELATIONS=5）が効く**（上限を上げた数字と混ぜない）・e05 の返事は物の種類が全部 other（関係の型の規則が効かない）・取り出しの指示は「other は使わない」のまま（正解は出資・買収に other を使う。提案のみ・保存した返事では測れない） |
| 物と関係の後処理（2026-11-30・feat/entity-relation-quality） | **規則だけ・LLM なし**。関係: `rel_quality.py` が根拠の文の形（引用に両端が出る・述語の手がかり・端が題に出る・端の質）から確かさを付け直し（根拠 0.3〜0.7）、`kg.REL_SHOW_MIN`（0.45）未満の型つきの関係は文脈（`kg_view.relations_of`・検索の周り）へ出さない（カード・地図は `weak_ok`・消さない）。組織 develops 完成した物は 物 made_by 組織へ選び直す。物: `thing_name.py`（所有格・括弧の注記・種類の語の尾・複合名・括弧の別名）と `thing_filter.shape_reason`（題・説明句・人の呼び名・小文字 1 語）。夜の `kg_job.aggregate` と **`./hub.sh post-extract`**（冪等・カーソルは news_meta・版 `VERSION` を上げると全部やり直す）。**本番へは未適用**（Claude が判断）。確認用の前後は評価の置き場の 2026-11-30-物と関係の改善 1.md。落とし穴: 推測（根拠の無い）関係は確かさ 0.3 以下で文脈に出なくなった（試験の作りものは根拠つきにする）・`.venv` の editable は本番の checkout を指すので worktree では `PYTHONPATH=backend` を付ける・DB の写しの `-wal`/`-shm` を消してから差し替える |

- 試験（2026-11-29・画面の共通の形）: E2E **286 件合格**（それまでの 273 件は 1 件も書き換えずに通過＋ `look.spec.ts` 13 件）・build 合格・backend は変更なし。
- 試験: backend 376 件（v0.7 前半の時点）・E2E 223 件（v0.5 で 211 件・v0.7 前半で `connectors.spec.ts` 12 件を足した）。QPKG は `packaging/qpkg/test/run-sim.sh` で合格。
- 試験（2026-11-29・C2/C3 の統合後）: backend **774 件合格**（`../.venv/bin/python -m pytest -q -p no:cacheprovider`・警告 2 件は Starlette の非推奨と urllib3 の SOCKS 任意依存で、失敗ではない）。C3 は夜の仕事・比較に繋いでいない・QNAP 実機の時間は未測定。画面の build・E2E はこの回では流していない。
- 実測（開発の PC）: 待機中の書き込み 0 バイト／10 分、お休み中も 0、常駐 114〜190MB、待機 CPU 0.1〜0.4%。
- **作業中**: なし（#13 の時点）。
- まだ無いもの: **本物の ControlDeck とのつなぎ（ControlDeck 側の PR のあと）**・QNAP 実機での確認・長時間の連続運転・QNAP 実機・**本物の LLM での取り出しの質の評価**・本物の LLM でのイベントの要約・解説の質・イベントのしきい値の実データでの調整・一緒に出る分析（v0.5 で集計は済み）・知識グラフ（v0.5 で作った。実データ・本物の LLM での質は未）（分析の画面の「知識の地図」「物のノート」は空き枠だけ）。
- 既知の小さなずれ: 古い設定ファイルに保存済みの 1 日 300 回は、そのまま残る（既定の 800 回は新しい設定だけ）。まとめ・一言要約はモデルの順番に乗っていない（固定のモデル）。試験で StarletteDeprecationWarning が 1 件出る（動作に影響なし）。

## 4. 次にやること（順番）
**取得先の優先度を自動計算に（2026-12-05・feat/source-priority。PR 確認待ち・常駐へ未導入）**: 設計は ARCHITECTURE 10.5。`priority.py` が毎日 1 回、直近 7 日の記録（一次情報・本文・重複・新しさ・下流の使われ方）から点と段を計算し直す。新しい取得先は試用から。重複が続くと間隔を伸ばす（最低 1 日 1 回は残す）。手で固定できる（設定 `pins`）。Google ニュースは #179 の遮断のまま（利用者「今のままで」）。次: 常駐へ入れて 1 週間の変化（取得数・中身）を測る。別の回で先に入った低い点の記事を代表から入れ替える処理は未対応。

**Google ニュースを外した（2026-12-04・feat/drop-google-news。PR 確認待ち・常駐へ未導入）**: 利用者「Google ニュースは外しておきたい」。`news.google.com/robots.txt` が `User-agent: *` に `Disallow: /`（`/rss/search` も）で、利用規約も機械が読める指示に反する自動取得を禁じる。**① 入口の遮断**: `egress.DENIED_HOSTS`（`denied_reason`）が `resolve_public`・`resolve_public_sync` で断る（net・probe・画像・本文の全部がここを通る）。`sources.fetch_rss` は設定に残る古い項目を通信せず `SkippedSource` で止める（設定は消さない）。`sourcemgr.add`・`portability.build_preview` は足せない。② **目録**: 既存の 122 件（サイト検索 87・語の検索 35）を `items` から `excluded` へ移し（削除でなく「取得しない」＋置き換え先か置き換えられない理由）、直接の RSS 5 件を足した（CRYPTO TIMES・Stablecoin Intelligence Japan・Ethereum Foundation・JSTA・Ledger Insights。確かめた日 2026-12-04）。③ **作る道を止めた**: `feedgen.google_news`・`channels.gnews_url`・`sources.gnews_items/fetch_gnews` を削除。チャンネルの検索は HN・Discourse・Reddit だけ（日本語のチャンネルは検索なし）。画面「フィードを作る」のキーワードも外した。④ **`gnews.resolve` は通信しない**（古い形式の URL を解くだけ。署名の取得・batchexecute の POST は削除）。⑤ **取り込み済みの記事は消さない**: `store.present` が `via: "google_news"` を付け、カードに「Google ニュース経由」の印（エキスパートのときだけ）。**GDELT**: 試験の取得 3 回がすべて 429（40 秒空けても）だったので、チャンネル検索の代わりには**入れていない**（既存の `gdelt` connector は既定で切のまま。再試験の条件は評価の文書）。置き換えられなかった語・サイトの一覧は `~/ControlDeck-評価/2026-12-04-Googleニュースを外す.md`。試験 `test_google_news_dropped.py`。**#176 とは別の PR**（catalog.json の `verified` と一部の試験の行が重なる。後からマージする側で衝突を解く）。

**情報源の候補 CSV 433 件の評価と採用（2026-12-04・feat/sources-433。PR 確認待ち）**: 利用者の CSV（パワエレ 170・航空 159・一般 85・発見 13・論文 6）を `backend/tools/verify_candidates.py` で 1 件 1 回だけ確かめた（並列 2・同じホストへ 1 秒以上・robots.txt を守る・Noesis と同じ User-Agent）。結果と表は `~/ControlDeck-評価/2026-12-04-Noesisの情報源433件の検証.md`。**採ったのは目録に 24 件（新しい 19 件＋既存の 5 件へ分野のタグ）**: 新しい分野 `power-electronics`（パワエレ・電力変換）・`aerospace`（航空・航空宇宙）・`power-aero`（交わり。`also` のタグ）。項目に `terms`（`org_release`＝組織の発表・`media_per_site`＝媒体で個別の規約は未読）を持たせ、**未読の媒体は おすすめ（一括で入）に入れない**（既定で切の決まり。試験 `test_source_candidates.py`）。間隔は記事の頻度で 60〜720 分（CSV の A=30 分は使わない。大きい応答 500KB 超は 360 分以上）。新しい 19 件の 1 日の要求数は約 100 回（上限）。**採らなかった理由**: Google ニュースの検索 RSS 87 件は `news.google.com/robots.txt` が `/` を全面的に断る（取らない）・arXiv の API 6 件は `export.arxiv.org` の robots が全面禁止・403 のロボット確認（取得を断られる・すり抜けない）46 サイト・有料／購読制（FlightGlobal・The Air Current）・更新なし・XML 不正。**未決**: 既存の目録に Google ニュースの検索 RSS が 122 件（RSS の 24%）あり、`feedgen`・`channels` も作る。robots を守る決まりと食い違うので、利用者の判断が要る（評価の文書 6 章）。**発見の connector（設計のみ・未実装）**: 評価の文書 7 章。
**分析用の取り出し（2026-11-30・feat/analysis-extract。PR 確認待ち・常駐へ未導入）**: 推論 PC で、取り出しだけ・思考オフ・2 記事・8 並列を、ゲートウェイが空いたとき 5 分ごとにまとめて流す（`analysis.py`。ARCHITECTURE 15.6・DESIGN 32）。ControlDeck の `GET /status`・`POST /models/{model}/load` の実装が入ってから実機で確かめる（本番の記事の写しで、前景のチャットを動かして譲るかを見る）。入れたら診断の `llm.analysis`（譲った回・載せ替えた回）を 1 週間見て、間隔 5 分・空き 10 分を決め直す。

**関係の判定（2026-12-01・feat/relation-verify。PR 確認待ち）**: 分析の取り出しに、③全文での一括の判定（yes は採る・partial と no は消さずに文脈に出ない確かさで保存・`evidences.verdict`）と「足す」モード、②関係を重く見た追加の取り出し（既定は切）を足した（ARCHITECTURE 15.6）。次の手: 実機の常駐へ入れたら診断の calls1〜3・ms1〜3・判定の内訳を 1 週間見て、②を入にする価値（足すモードで足りるか）を決める。報道・計画・噂の区別は未対応。`rel_quality` の `VERSION` は上げていない（判定の無い関係は今までどおり）。

**正本と写しの同期 段 R1（2026-12-01・feat/replication-r1）**: 全部の表の `repl_log`・`/replication/{status,changes,snapshot,configs}`・写しの取り込みと取り直し（同じ DB・同じ id）・取得と分析の停止・前の peer の自動の移行まで入った。状況・測定・設計との違い・落とし穴は `docs/REPLICATION.md` 13 章。次: R2（送り箱）→ R3（切り替え・昇格・突き合わせ）→ R4（画面。今の PeerCard はまだ旧い文言）→ R5（QNAP の実機）。落とし穴: trigger の中の `OR REPLACE` は引き金の文の OR 句に上書きされる（既存の `change_log` の trigger は未対応）。

**正本と写しの同期 段 R3（2026-12-01・feat/replication-r3）**: 予定した切り替え・自動の昇格・戻ったときの突き合わせ・好みの正本への自動の戻りが入った（`replication_switch.py`・`replication_merge.py`）。作り・設計との違い・確かめていないことは `docs/REPLICATION.md` 15 章。次: R4（画面。`GET /replication/state`・`POST /replication/switch`・`PUT /replication/settings` を使う）→ R5（QNAP の実機）。落とし穴: 昇格した写しの `repl_log` は「最後に取り込んだ seq」の続きから番号を振り直す（`rebase_log`。忘れると旧い正本が写しになったとき seq が合わない）／負けた側は役割を替える前に DB の印（applied_seq）を消す（古い続きを当てない）。

**正本と写しの同期 段 R4（2026-12-02・feat/replication-r4）**: 画面・要対応・診断が入った。設定 → 同期（`ReplicationCard`。PeerCard の上）・写しの帯（`layouts/ReplicaBanner.tsx`）・要対応（area=peer は `/settings/peer` へ飛ぶ）。作りは `docs/REPLICATION.md` 16 章。次: R5（QNAP の実機）。落とし穴: 要対応の行は文言だけなので、既読は同期の欄（`DELETE /replication/notice`）でだけ押せる。診断の 60 秒の覚えは既読で `diagnostics.forget_notice()` が捨てる。

**Noesis 同士のデータリンクと負荷の計測（2026-11-30・feat/peer-link。コミットのみ・常駐へ未導入）**: 実装・試験・E2E・文書まで済み（ARCHITECTURE 14.7・DESIGN 31・QPKG.md の手順）。次: ①PR・マージ・Release ②**QNAP に入れて PC を follower にして、診断の「相手の負荷」を実機で見る**（QNAP 実機の計測の重さ・30 日の大きさ・`/proc/diskstats` の物理ディスクの判定を確かめる）③実際の負荷を見て、遅い問い合わせ・処理の改善を始める ④（必要なら）follower の画面に写した記事・物を出す（今は `peer/mirror.sqlite3` に置くだけ。診断と `/peer/rows` で見る）。
**N4 の受け口（2026-11-30・feat/n4-general-import）**: `GET /knowledge/manifest/{分野}`（中身の指紋の目録）を足した。ControlDeck の `knowledge/noesis_migrate.py` が一般の公開の知識を `POST /knowledge/documents` で移し、この目録で照合・再開する（ARCHITECTURE 14.6）。
**知識の統合（2026-11-30）**: N2（分野ごとの DB・金庫・入口・スコープ・`/changes?shard=`）まで実装済み（コミットのみ・常駐へは未導入）。次は **N3（ControlDeck 側: 推論 PC の写しの ON/OFF と写す分野の選択。口は ARCHITECTURE 14.6 の「N3 へ渡す口」）** → N4 一般の RAG → N5 特許 → N6 規格（判定済み policy を連携の鍵で渡す）。落とし穴: 連携の鍵に `vault` を持たせるには、**つなぐ前に** 設定 `link.allow_vault` を true にする（つないだあとに変えても既存の鍵は変わらない。つなぎ直す）。

**金庫への機密の移行（2026-12-01・feat/migrate-vault）**: ControlDeck の一般の機密 298 件を金庫の分野 `general_vault` へ移す道具（ControlDeck 側 `noesis_migrate --sensitivity confidential`）を、Noesis の本物のサーバー（別の NOESIS_DATA・別ポート）で写しから流して確かめた。Noesis のコードは変えていない（試験 `test_controldeck_confidential_migration_lands_only_in_the_vault` を足しただけ）。手順の要点: ①設定の `link.allow_vault` は画面に項目が無く、管理者のログインで `GET /api/v1/news/settings` → `link.allow_vault=true` → `PUT /api/v1/news/settings`（設定は丸ごと置き換え）②`POST /api/v1/knowledge/shards`（`{"id":"general_vault","label":"…"}`。`_vault` で終わる id は常に金庫）③つなぐ番号（画面か `POST /api/v1/link/pairing`）で ControlDeck をつなぎ直す（つないだあとに設定を変えても既存の鍵は変わらない）。金庫の分野は ai_use を `local_only` に上げて入れる（ControlDeck 側の allowed でも）。

**情報収集の強化の続き（2026-11-30）**: S1・S2 は実装済み（本番へ入れたあと **1 週間測る**: ①診断の「収集の漏斗」の connector ごとの 保存/発見（新規率）と、新規 0 の案内が出た connector は切る ②sitemap の新しい URL の件数・robots.txt で除いた数・Retry-After で退いた回数（`politeness.snapshot`） ③本文の成否の理由 ④GDELT の関心の問いの新規率）。次は S3 以降（調査 4 章）。利用者の操作: OpenAlex の鍵を作って入れる・sitemap の候補を画面で調べて追加。

**利用者の決定（2026-11-24）: QNAP の QPKG への変換は、計画したもの（v1.0 まで）をすべて Linux で完成させてから。それまで Linux（この PC の systemd のユーザーのサービス）で評価する。**

**データの移行（2026-11-29・feat/data-migration）**: デスクトップの全データを QNAP へ移す書き出し・取り込み（画面「設定 → データの移行」・API `/api/v1/migration`・CLI `backup-*`）。設計と「移すもの・移さないもの」の表と手順は ARCHITECTURE 14.5。取得先の上限は 500 → 1000。**次**: 利用者が実機（QNAP の QPKG）で取り込み、`backup-verify` で確かめる。確かめていないこと: QNAP の App Center での停止→開始で適用されること（Linux の systemd 再起動と手元の起動では確認）、数 GB の大きさ（本物のデータ 51MB で 3 秒）。

**最優先（2026-11-29 更新）: 測定の記録（Cond 2.0）。計画と詳細設計は `docs/MEASUREMENT.md`。** C1（☑ 2026-11-26・fix/cond-c1-balanced。Codex の #42〜#61 の評価と採否は MEASUREMENT §7・DESIGN 28）→ C2（☑ 2026-11-28・形）→ C3（☑ 実装のみ 2026-11-29・結び付け S1/S2/S4/S6。**物差し C6a は未**）→ **C6a（独立した物差し。次はこれ）** → C4（表）→ C5（検索）→ C3b（S5・LLM の結び付け）→ C6b（取り出し直し）。**注意: C3 の統合のコミット名「C3b」は S4/S6 のことで、ここで言う段「C3b」（LLM へ候補の番号を選ばせる）とは別。**
0a. （済み 2026-11-27）**「変化と矛盾」の判定を直した**（利用者の画面: Inkling 2 Mini で 26.4B・16 GB・122 tok/s・0.59 ドルが全部「性能」で並び互いに矛盾）。`kg.history` は種類（kind）ではなく**指標（単位の次元。`bench.quantity`: パラメータ数・メモリ GB/MB・速さ〔`metric_id` の種類〕・倍率・割合・費用〔通貨別〕・時間・電力・無次元）**で束ね、数値は単位をそろえて比べ（±3% は同じ値。価格は厳密・版は文字列）、`cond`（保存済み＋文からの規則）が**両方に書かれて違えば矛盾でなく `cond_diff`（条件違い）**。片方だけの欄は比べ、画面は各行に条件を出す。読むたびの計算なので**既存の主張もそのまま新しい判定**（作り直しの Job は不要・DB は書き換えない）。`run_backfill` で足された条件も次に開いたときから効く。残る課題: 版（release の b12651 と b12652 など）の連続リリースを矛盾と数える・単位の無い数（「3 人」「135 件」）は指標が分からず同じ列に入る・別の物（SKU・場面）の同じ指標の値は区別できない。
0. （済み 2026-11-26）数値パスの本物の LLM での歩留まりを測る（評価の DB のコピーを `NOESIS_DATA` に指して `./hub.sh numeric-try ...`）。通った数値・条件の欄の埋まり方が低ければ、候補の選び方（`numeric.candidate_windows`）か 1 回の件数（`NUMERIC_BATCH`）を見直す。表のベンチマークは本文の取り出しが表を落とすので拾えない（`bodies.extract_text` の `include_tables` を試す余地）。
1. 開発の PC で動かす（利用者「24 時間も待たなくて良い」〔2026-11-24〕。長時間の運転は並行して、結果を待たずに次へ進む）（`./hub.sh install-service` か `./hub.sh run`、目録から 50〜100 件を有効に）。取得の実績・失敗・書き込みの量・メモリを診断の画面で見る。
2. QPKG を利用者の QNAP に入れてもらう（`./hub.sh qpkg` の .qpkg を渡す。手順は docs/QPKG.md。型番と CPU も QTS の画面で確認してもらう）。動いたら v0.1 を Release（.qpkg を Release の添付に）。
3. （済）分析の第 1 版（集計の表・API・画面）。続き: 実データを 1 週間ためてホットトピックの上位が一般語にならないか見る（ストップワードの調整）・集計の表の作り直しが長い（100 万件で約 34 秒）ので、必要なら分割する。
4. v0.2 の後半: （前半の無料 LLM の係・要素の取り出し・物の画面は済。**検索（trigram＋英語）・本文の取り出し（Trafilatura）・zstd・保存の圧縮・性能の実測は済〔10 万件・100 万件の温まった P95 は 1 秒以内。DESIGN 12〕**〔feat/search-storage〕）残り: **本物のゲートウェイ・OpenRouter での取り出しの評価**（`./hub.sh llm-try`。20 件のままでよいか・名寄せの精度）・粗いイベント・新着の傾向（7.5）。
5. （済）v0.1.1 は Release 済み。残り: 実機の QNAP で「古い版 → 更新」を確かめる（利用者の QNAP は 0.1.0 を手で入れた場合、更新の機能が無いので、0.1.1 だけは手で入れ直す）。
6. v0.3 の続き: **ControlDeck 側**（ControlDeck のリポジトリ・その決まりの関門と PR）。つなぐ画面・`/changes` の取り込み・仕事を借りる係（埋め込み・要約・取り出し・画像）・鍵を封じて渡す（`link.seal()` が見本）・画像を PUT する。つないだら本物同士で「止めていた間の記事が後でまとめて分析される」を確かめる。
7. （済）v0.5 知識グラフ（feat/knowledge-graph・2026-11-25）。残り: **本物の LLM で 20 件を 1 回流し、relations を足した出力が上限に収まるか（finish_reason）・引用が原文に出る率・推測の割合を見る**／実データで co_occurs のしきい値と、物の別名寄せの要否を見る／カードの概要の質。続きは v0.6（検索の統合: 局所 PageRank・`/research`。neighbors は済み）。
8b. （済）v0.8 の connector（feat/connectors-v08・2026-11-25）。残り: **利用者の鍵で e-Stat・EDINET・CoinGecko を 1 回ずつ**・GDELT の記事の形とレートを実物で・npm の本物・規約の本文を読めなかったもの（e-Gov・e-Stat・EDINET・PyPI・npm）を公式で確かめて connector_terms を直す・「提案」の段とデジタル証券の取り込み元・文書と Metric の画面。
8. （済）v0.7 前半（feat/connectors・2026-11-25）。残り: **実データで昇格の規則（既定のチャンネルの語は広い）と、1 日の予算の既定を調整**／本物の Semantic Scholar・Crossref・Sitemap・変化の検出を 1 回ずつ確かめる／HF の `filter=base_model:…` の効き／L2 に上がった非ニュースの本文の取得／診断・画面に文書（論文・リポジトリ・モデル）の見方を足す。v0.8 は e-Stat・日銀・国会会議録・e-Gov・EDINET・DefiLlama・CoinGecko・GDELT・Wikidata・PyPI／npm・OSV／NVD（ControlDeck の PLAN-integrated-knowledge 8.5）。
9. v0.6 の続き: **ControlDeck 側の MPKR（I4）が `/retrieve/seeds`・`/graph/neighbors`・`/graph/ppr`・`/retrieve/evidence`・`GET /research` を呼ぶ**（トークンは `Authorization: Bearer`・POST も通る・区分は `confidential: true` を付けたときだけ。機密を読ませるには、つなぐ前に設定 `link.allow_confidential` を true にする）。本物のデータでの評価（I0 の問い）・hub_k と ε の既定の調整。
10. v0.4・v0.6 以降は PLAN.md の順。**検索を変えるとき（MPKR・翻訳・名寄せ・意味の検索）は、前後で `./hub.sh eval-retrieval` を同じ問いで流して点数を比べる**（問いの JSON は `--build` で作り直さず、基準値と同じものを使う。DESIGN 18 章）。
11. （済）Things の脳（feat/things-brain・2026-11-25）。残り: **本物の LLM でカードの定義・状態・問い・反対の見方を夜に回し、検査の落ちる率と質を見る**／（済: つなぐ候補の雑音・名寄せ・まとまりの名前〔feat/link-precision〕。残り: 日英の名寄せの確かさ・本物の LLM で候補の質を見る）／スマホでの全体の地図の操作／**ControlDeck の MPKR・MCP が `/things/{id}/context`・`/things/lookup` を呼ぶ**（トークンは `Authorization: Bearer`。区分は既存の範囲）。


13. （済）重力の地図（feat/gravity-map・2026-11-25）。残り: **QNAP 実機で `./hub.sh map-layout` の時間を測る**・重要度の重みを使われ方がたまってから見直す（設定 `map.weights`）・実機の指での sigma の操作。
14. （済）銀河の地図（feat/galaxy-map・2026-11-25）。丸 2〜9（平方根・上位 5% で頭打ち）・弱い重力/強い反発/線形引力＋円盤化・葉は親の周りに放射状・線は 1 色の灰青（背景の canvas に半透明。sigma は透明度を無視する）・色はまとまりごと（設定で種類ごと）・光・左上の設定の枠（型の保存）。記録は ARCHITECTURE 6 章の続き・DESIGN 20。残り: **実機の iPhone・GPU のある端末で滑らかさ**・データが増えたときの放射の見え方・まとまり（Louvain）が夜に計算されていること（評価の DB では空だった）・力のスライダーと夜の配置の値の対応。
12. 軽い翻訳の続き: **QNAP 実機（AVX 無し）で QuickMT の速さ・メモリを測る**（見込みは実測ではない）・ControlDeck 側で `translate_hq`（高品質の訳）の係を作る・LLM の日本語の概要が無い記事から問いを作って翻訳の効果を点数で測る・題をまとめて訳して速くする。

## 5. 開発の仕方
```
./hub.sh setup                 # .venv と依存
./hub.sh test                  # backend の試験（pytest）
./hub.sh build                 # 画面の build（frontend/dist。サーバーの起動時には build しない）
./hub.sh e2e                   # Playwright。一時の置き場とポート 18787 でバックエンドを起こして流す
./hub.sh icons                 # アイコンの PNG を SVG から作り直す
./hub.sh create-admin          # 最初の管理者
./hub.sh run                   # 127.0.0.1:8790（データは NOESIS_DATA、既定 ~/.local/share/noesis）
./hub.sh print-service|install-service|uninstall-service   # systemd のユーザーの単位
```
- **関門**（マージの前に必ず自分で流す）: `./hub.sh test`・`./hub.sh build`・`./hub.sh e2e` がすべて合格。最後の行の「passed」を見てから進む（`| tail && merge` のように不合格でも進む書き方をしない）。画面を変えたら撮影を見る（320・390・1280、ライト・ダーク）。
- 流れ: 作業ブランチ → コミット（日本語・末尾に Co-Authored-By 等）→ PR（日本語。内容・検証・未確認）→ squash でマージ → ブランチを消す。マイルストーンの区切りで Release（日本語のノート）。
- 子エージェントに任せるときは、目的・触ってよい所・守ること・完了の条件・「報告は日本語で」を書き、報告を信じずに差分と関門を自分で確かめる。
- 新しい試験には docstring に「目的」と「根拠」を書く。不具合を直したら、それを検知する試験か診断も足す。
- docs は実装と一緒に直す: ARCHITECTURE の該当章に「実装と違った点」、DESIGN に「確かめたこと・確かめていないこと」、PLAN の状態、**この HANDOFF**。

## 6. 落とし穴（実際に踏んだもの）
- **データの移行**: 適用は `main.lifespan` の最初（DB を開く前）。適用の前に DB を開くコードを足さない。data_dir 直下に新しい名前を使うと `test_migration` が落ちる（`migration.TOP` と ARCHITECTURE 14.5 の表に足す）。CLI の書き出しは動いているハブのメモリのバッファを写せない（画面の書き出しは保存してから写す）。本物の置き場を読むだけにするには `--work-dir` を別の場所へ（既定は置き場の `restore-work/` に一時を作って消す）。起動して取得が進んだ DB と `backup-verify` を比べると、記事などの表は違って当然。
- **Playwright のブラウザ**: ControlDeck の `data/cache/ms-playwright` を ControlDeck の E2E と共有している（`PLAYWRIGHT_BROWSERS_PATH` で指定）。**`playwright install` をしない**（別の版を入れると他の版のブラウザが消える）。`@playwright/test` は ControlDeck の frontend と同じ 1.61.x。
- **残ったサーバー**: この開発の環境では SIGTERM が塞がれて子に引き継がれることがあり、`kill` で止まらない試験のサーバーが何時間も残った。起こしたら必ず止めたことを `pgrep -af noesis.cli` で確かめ、止まらなければ SIGKILL。一時の置き場（`.data/` など）も消す。
- **書き込み**: 永続化は必ず `writer.py`（Write Coordinator）を通す。直接 INSERT/UPDATE を足すと、まとめ書き・お休み・診断が崩れる。試験で保存を待つときは `writer.flush("test")`。
- **未保存**: バッファにある記事は `persisted:false`。ControlDeck への差分は保存済みだけ（`store.changes_persisted`）。
- **E2E の模擬**: `frontend/e2e/mock.ts` の値（お休みの終わり 06:00 など）は固定の見本。撮影の数字は実データではない。
- **claims.article_id は NULL 可になった（v0.5）**: 古いファイルは開いたとき 1 回だけ表が作り直される（`db._rebuild_claims`）。`Claim` を記事と inner join するコードは、記事の無い文書の主張を落とす（物のページの facts はそれで良い＝公開のニュースだけ）。新しく claims を読むコードは `sensitivity` で絞ること。
- **派生データの区分（v0.5）**: 主張・関係・物・カードを新しく作る経路は、必ず `kg.inherit` で文書から区分を引き継ぐ。読む API は `scopes_for`（confidential は session だけ）を通す。LLM に送る材料は public かつ allowed だけ（`kg_job.targets`）。ここを緩めない。
- **LLM の出力の上限**: `prep.TOKENS_PER_ITEM`（600）× 件数。relations を足すと 20 件は上限ぎりぎり。件数を増やす・出力の項目を足すときは、DESIGN 13 章の見積もりをやり直す（30 件は 2026-11-24 に切れた）。
- **Things の脳（2026-11-25）**: 画面の名前は Things、データ・API は entity のまま（物 1 件は `/things/{id}` が正で、旧い名前 `/entities/{id}` は同じ関数の別名〔ControlDeck が呼ぶ〕。カードは `/things/{id}/card` だけ〔`/kg/entities/{id}/card` は廃止〕）。カードの帯の確かさは根拠の数だけ（`things.confidence_of`）で、LLM の値を混ぜない。カードの LLM の検査（`kg_job._grounded_line`）を緩めない（材料に無い英字の名前・数字を捨てる）。夜の集計（`kg_job.aggregate`）がまとまり（`things.compute_communities`）と候補（`compute_mentions`）も作る＝検索の索引が無いと候補は 0。まとまりは public の関係だけで計算（機密の物は入れない）。まとまりの id は夜ごとに変わる（覚えない）。全体の地図の応答は 1MB 未満に保つ（`OVERVIEW_EDGES_MAX`。超えるとキャッシュされない）。`/things/context` は `read_user` なので POST でもトークンが通る（副作用を足さない）。
- **取り出しの精度（2026-11-25）**: 物の除外は `thing_filter.reject`（登録）と `retire_sweep`（夜）だけ。Entity を消すのは `thing_filter.retire`・`entity_merge.merge` のみ。関係の型を足すときは `extract.REL_RULES`・`kg.REL_TYPES`・`frontend/src/api/kg.ts` を一緒に。型 other の関係は作らない。
- **つながりの精度（2026-11-25）**: 名寄せは `entity_merge.py`。**Entity を直接消さない・付け替えない**（`entity_merge.merge`／`undo` だけ。関係・主張・結び付き・集計が一緒に動く）。新しい表（entity に結ぶ表）を足すときは `merge`／`undo` に付け替えを足す（足さないと寄せたとき外部キーの CASCADE で消える）。自動の寄せは規則の鍵（`rule_key`）が同じで種類が合うものだけ＝ゆるめない（括弧を除く・日英は候補止まり）。`Entity` の作り方は `entities._get_or_create` だけ（寄せた表記を勝った物へ向ける `resolve_key` が入っている）。つなぐ候補の絞りは `things.compute_mentions` の docstring の順（一般語・長い名前・大文字小文字…）。試験の実データ比較は評価のハブの DB を**読むだけでコピー**して一時の置き場で行う（コピーは消す）。
- **co_occurs の行の id は夜ごとに変わる**（置き換え）。id を覚えておく使い方をしない（物の id と型で引く）。
- **作業の場所**: 子エージェントが `Noesis` の checkout で作業している間に docs を直すときは、`git worktree add ../Noesis-xxx origin/main` で別の場所を作り、終わったら `git worktree remove` する。

- **ウォッチ・比較（v0.7 の続き）**: 新しい読む API は `read_user`＋`scopes_for`（`test_retrieval._tool_calls` に足してある）。変化の起点は世の中の時刻（`stated_at`・`first_at`・文書の公開日）で、**要約を読んでも `seen_at` は進まない**（進めるのは `POST /watch/seen`）。主張の `cond` を足す・直すときは `bench.COND_KEYS`・規則（`bench.cond_of`）・画面の `COND_LABEL` を揃える。**次の手**: 規則の GPU・エンジンの語を増やす・数週間分の DB で変化の問いを測り直す・LLM の解説（用途 trend）・意見の違い／トピックの分類の実装（設計は ARCHITECTURE 12.1）。
- **測定の移行の条件には位置が無い（C2・2026-11-28）**: `./hub.sh measure-migrate` が `claims.cond` から写した measurement_conds は `scope=legacy`・`confidence=none`・`span=null`（`claims.cond` に原文の位置が無いため）。比較の確定に使わず「不明」として扱う。C3 の `measure_extract.align` は新規の取り出しに効くだけで、移行分は揃え直していない（C6b の担当）。
- **`./hub.sh measure-migrate` は冪等で戻せる**: 同じ主張を 2 回流すと 2 回目は `added 0`（指紋と中身で判定）。`claims.cond` だけが後から変わったときは、移行した測定の条件（measurement_conds）を入れ替え、その分を `added` に数える（2 回目以降は 0。claims は書き換えない）。`--dry-run` は数えるだけで書かない。`--undo` は `extractor=legacy:claims` の測定とその conds／conflicts だけを消し、`claims` と `/metrics/compare` の答えは変えない。CLI `measure-extract --limit` の既定は 0（全件）で、部分保存のときだけ失効を止める。
- **（2026-12-13 に更新）`/metrics/compare` と `kg.history` は設定 `measure.read_compare`・`measure.read_entity` で読む元が読む側ごとに切り替わる**（既定 claims。MEASUREMENT.md §6.2）。**2026-12-13（fix/measure-binding）: 切り替えの前に結び付けを直した**（subject が物の名前の形のときは subject だけで決める・売り場／派生は結ばない・表は数値のセルと行頭のセル・表の繰り返しをまとめる・同じ記事の別の値を変化にしない・単位をそろえる。評価は `~/ControlDeck-評価/2026-12-13-測定の読み先の切り替えの比較.md` の「追記（直した後）」）。**3 段目（fix/measure-binding-3）**: 数値の持ち主として別の固有名が間に入る値は結ばない・順位（No 1s）と量のたとえ（15秒分）の数を取り出しで落とす・表の文章のセルの単位の無い数に列の指標を付けない・小文字の一般名詞の subject は近さで物に結ばない。印を 13・14 に上げた（旧い 1・2・11・12 は夜の仕事が流し直す）。結果は同じ評価の「追記（3 段目）」。**4 段目（2026-12-14・fix/measure-binding-4）**: 数の持ち主が部品・修飾・比べる相手になる形（S 風の・搭載の・と比べ・S の X の Y が…）と subject から 200 文字超離れた値は結ばない・数値の後ろの言及（「32MB … Ubuntu」）を近さで持ち主にしない・設定値（大文字の識別子＝値・既定値）・状態の符号（HTTP 500）・引用符の選択肢（"1hour"）・識別子の中の大きさ（qwen3.5:9b）は取り出しで落とす・尺度の語（billion・兆）を数に掛ける・印を 15・16 に上げた（旧い 1・2・11〜14 は夜の仕事が流し直す）。MEASUREMENT.md §6.2 の「4 段目」。結果は同じ評価の「追記（4 段目）」（確認表の × は 30% → 約 20%・目安の 1 割以下には届かず）。**本番へ入れたら、既存の記事は meas_v が 1・2（版 1）なので夜の仕事が少しずつ流し直して結び付けを直す**（300 件ずつ。急ぐなら `./hub.sh measure-extract --all`・ハブを止めて）。**2026-12-14（feat/measure-read-setting）: 切り替えは設定の画面（エキスパート → ためる → 測定値）でできる**（`NewsRuntimeSettings.tsx` の `news-measure` カード・E2E は settings.spec の「測定値」）。以下は切り替え前の注意:
- **`/metrics/compare` はまだ claims を読む**: `bench.compare` は `_claim_rows`（＋ `metric_points`）から組を作る。measurements を書き換えても答えは変わらない。C5 で比較を測定の表へ移すときに差し替える（移行の前後で答えが壊れないことを試験で確かめること）。
- **子エージェントの利用の上限**: 上限で途中で止まると、コミットされていない変更が作業の場所に残る。引き継ぐときは `git status` と `./hub.sh test` で状態を見てから続ける。

- **QPKG**: QDK の QPKG はインストールの成功で終了コード **10** を返す（0 ではない）。QDK はシステム全体に入れる作りなので、手元では podman のコンテナの中で使う（build.sh）。依存の wheel は manylinux2014 だけ（QTS の glibc が古い）。依存を足したら `packaging/qpkg/requirements.lock` も直し、`run-sim.sh` を流す。

- **更新の落とし穴**: 更新の試験用の差し替え（`NOESIS_UPDATE_TEST_FEED`）は `NOESIS_INSTALL=qpkg-sim` のときだけ効く（本番の qpkg では無視する）。署名の秘密鍵は `~/.keys/qnapnewshub-release.pem`（`NOESIS_SIGNING_KEY`）。読むだけ・中身を出さない・コミットしない。版を上げるときは `__init__.py`・`pyproject.toml`・`frontend/package.json`・`package-lock.json` の 4 か所（`./hub.sh release` が確かめる。`qpkg.cfg` の版は build が書く）。

- **要素の取り出し・LLM の係**:
  - 試験で LLM を模擬するときは `llm._post`（OpenRouter）・`llm._post_gateway`（ゲートウェイ）を差し替え、待ちは `llm._sleep`、モデルの時計は `llm_models._clock`。`llm._sleep` だけ差し替えて 1 分の窓が詰まると、時計が進まず空回りする（`llm.reset_minute_window()`）。
  - 割り当てを書かない設定は、既定の割合を上限に合わせて縮める。割り当ての合計が上限を超える保存は 422。
  - 取り出しは必ず `writer.get().stage_extraction`（まとめ書きに乗る）。DB へ直接 Entity を入れない。
  - ゲートウェイの URL は設定の値だけ。LAN の私的な IP を許すので、**記事の中の URL・取得先の URL から決して呼ばない**。診断の束には URL を出さない。
  - 古い DB の列・表は `db._LATE_COLUMNS`・`create_all` で足す（`news_items.extract_v`・entities 系の 4 表）。

- **ControlDeck との連携（v0.3 のNoesis側）**:
  - トークンの権限は `api_tokens.scope`（read／link）。書き込める link の API は `auth.link_user` を付けたものだけ。**新しい API を足すとき**: 管理は `require_admin`、ControlDeck が書くものは `link_user`、読むだけは `current_user`。`test_link_token_cannot_call_any_management_api` が全ルートを調べるので、許可の一覧（試験の `allowed_writes`）も直す。FastAPI は include したルーターを `_IncludedRouter` に包むので、試験は `effective_route_contexts()` で開く。
  - 差分の番号は **trigger**（`changes.install`・`_WATCH`）。記事・物・イベントの列を足して同期に出したい変化があれば `_WATCH` の列に足す（足さないと変化が差分に出ない）。列を DROP する移行の試験は先に trigger を落とす（SQLite は trigger が参照する列を落とせない）。`image_ai` のように記事の列を足したら `db._LATE_COLUMNS` にも。
  - 仕事の書き込みは `writer.run("news.jobs.*", user=False)` の中だけ。結果の取り込みで「まとめ書きに積む」ものは、done にする前に `_flush("action")` で保存する（途中で止まっても列に戻って同じ結果をもう一度入れるだけ）。仕事の種類を足すときは `jobs.KINDS`・`INPUT_V`・`_payload`・`_apply`（検査）と、作り手が要るなら `_CREATORS`。
  - つなぐ番号はメモリだけ（`link._pairing`）。試験は `link.reset_for_tests()`。ECIES の形は `link.py` の docstring が正。ControlDeck 側は `link.seal()` と同じ手順で実装する。
  - 画像は `artifacts.inspect_image` が唯一の関門。PNG の試験データは zlib で組み立てる（試験の `png()`・`jpeg()`・`webp()`）。差し替えは保存してから返す。
  - 仕事の列に対象が無い（記事・イベントが消えた）仕事は、claim のとき done で閉じる。イベントは作り直しで id が変わることがある。

- **機械翻訳の訳を索引の「題」の列に入れない**。重みが大きく、誤訳が上位を奪って日本語の問いが下がった（概要の列に入れる。`searchindex._row`）。ctranslate2・sentencepiece を上げるときは manylinux2014 の wheel があるか確かめる（4.7・0.2.1 以降は無い）。
- 翻訳の本文は、題・概要の行が**まとめ書きで保存されてから**背景で訳す（保存前は候補に出ない。最大 30 分遅れる）。

- **合成の試験だけでは取り出しの誤りが見えない（C3・2026-11-29）**: チームの試験 774 件は全部通っていたが、実データの写しで取り出すと、節の見出しの指標が節の全部の数に付く誤りが多かった。取り出しの規則を変えたら、常駐の DB の写し（`NOESIS_DATA` を写しに向ける）で抜き出して原文と照らす。

- **地図の表示の高速化（2026-12-02・perf/map-payload）**: 全体の地図（`/things/map/overview`・`/things/map/community/{id}`）の応答は、計算したときに **gzip と ETag を 1 回だけ作ってキャッシュに持つ**（`rcache.cached(request=…)`）。都度は圧縮しない（QNAP の CPU）。`Cache-Control: private, no-cache` ＋ ETag（中身の SHA-1）なので、2 回目以降は `If-None-Match` で 304（本文なし）。座標は小数 4 桁・重要度は 4 桁に丸めて載せる（保存した値は変えない。`things._q`）。画面の JS・CSS（`/assets/*`）も初回の要求で gzip を 1 回作ってメモリに持つ（`main._gz_asset`）。落とし穴: 新しい道具で `request=` を渡すと gzip・ETag が付く＝応答に個人ごとの内容があるなら `private` のままにする・画面の `performance.mark`（`map:build0/1`・`map:draw0`）は測定用の印（消さない）・sigma の `unbindGraphHandlers` で一括更新を試したが効果なし（測定は評価の置き場の 2026-12-02-Noesisの地図の表示の高速化.md）。
- **データの移行の照合（2026-11-29 Claude が本物のデータで確認）**: 常駐のデータを書き出し → 空の data へ取り込み → `verify` で 93 件すべて一致（記事 DB 79 表・約 51 万行・設定・取得先・鍵・利用者）。本物の DB とも sessions（意図して移さない）以外は一致。取り込んだ data でハブを起動し、同じ管理者でログイン・Things 8,095・イベント・知識の地図・分析が一致。**移らないのはメモリにだけある実行時の状態**（取得の最後の回・モデルの選び順）と、まだファイルへ書いていない今日の LLM の呼び出し回数（数回〜十数回。移した日だけ 1 日の上限が少しゆるむ）。CLI の `backup-export` は動いているハブのバッファを保存しない（画面の書き出しは保存してから写す）。

- **Atlas の運用の口（2026-12-12・0.2.22）**: ControlDeck の評価 E1 で見つかった足りない点を直した。①`jobs.claim` は atlas の種類を段の後ろから貸す（選別がたまると分割・抽出が回らなかった）②`POST /atlas/claims/status-bulk` で 1 冊の項目を状態・理由で選んでまとめて変える（概念ごとの 200・50 件の上限で誤った印を外せなかった）③`POST /atlas/books/{pid}/redo` で分割から作り直す（機械の項目・pending の言及・埋め込みを消し、人の判断は残す。前に同じ版の分割が済んでいても新しい仕事を作る。待っている仕事があれば作らない）。詳細は docs/ATLAS.md。
- **国会図書館の connector の設定に日本語の名前が無かった（2026-12-12）**: `contact_registered` が英語のまま出ていたため、利用者がチェックを付けたつもりでも保存に至っていなかった。また `depth` は、論文の connector 向けの「引用をたどる段」の名前で出ていた。connector ごとの名前 `CONNECTOR_LABEL` を足した（`ConnectorsPanel.tsx`）。設定を足すときは名前も足す。
- **公開講座の資料の種類 lecture（2026-12-13・0.2.25）**: 利用者「講座は推奨から順に全部入れて」（TU Delft OCW の 102 講座）。種類 `lecture` を `kg.DOC_KINDS` に足した（分野 engineering）。非営利のライセンスは ControlDeck の判定シートが ai_use=local_only を付けて送る。Noesis の LLM（`llm_text`）は断る（試験 `test_engineering_takes_lecture_as_local_only_and_keeps_it_from_the_llm`）。送るのは ControlDeck の `./deck.sh ocw push`。
- **国会図書館の全文で QNAP が止まった（2026-12-11 23:50・fix/ndl-toc-meta）**: 目次の長い本の meta が `intake.META_MAX`（8,000 字）を超えて「meta が大きすぎます」で書けず、取得の回がそこで終わっていた（同じ本が列の先頭に残るので先へ進まない）。その約 20 分後から、データベースを読む API が全部 30 秒以上返らなくなり（health と認証の手前は即答）、再起動で戻った。止まった直接の原因は記録が無く**確定していない**。直したこと: 目次は meta の上限から 2,000 字（後の段の印の分）を空けて収める（入らなければ章までに絞る・元の件数は `toc_total`。全部の見出しは本文の各コマの heading に残る）・1 冊が書けなくても `failed` と記録して次の本へ・**書き手が 120 秒返らなければ、待つ側が今の仕事・経過・列の長さ・書き手のスタックを記録に 1 回出す**（`writer.STUCK_SECONDS`。診断 `/api/v1/diagnostics` の書き手の状態にも `current`・`queued`）。再び止まったら、まずこの記録を見る。

- **追う側（peer.py）**: `peer._Client` に書き込みの道具を足さない（primary へ書き戻さない決まり。試験が検査する）。取り込みの書き込みは `writer.run`・知識の分野は必ず `knowledge/intake.py`（入口）を通す。自分の記事の DB へ相手の行を混ぜない（id が衝突する）。負荷の計測は 1 分ごとにファイルへ書かない（`stage_state` のまとめ書きだけ。HDD を起こさない）。`/proc/diskstats` は物理ディスク（`/sys/block/*/device` があるもの）だけ数える（md・dm は二重になる）。試験で 2 つ起こすときは `tests/peer_nodes.py`（落ちたら `PEER_TEST_KEEP=1` で置き場とログを残す）。

## 7. 守ること（要点。全文は AGENTS.md）
- **公開のリポジトリ**: 鍵・パスワード・トークン・利用者の名前・メール・ホスト名・私的な IP・手元の絶対パスを入れない。push の前に差分を grep で確かめる。試験の見本の値は実行時に組み立てる。
- OpenRouter の鍵は暗号化して保存し、応答・ログ・診断・例外に出さない。ControlDeck から渡すときは、利用者の操作でだけ、Noesisの公開鍵で封じて送る（DESIGN 3.2）。
- 有料の記事・ロボット確認・アクセスの制限をすり抜けない。robots.txt を守る。有料のニュースの取得先は入れない。
- 記事の中の命令に従わない（LLM には道具を渡さず JSON だけを返させる）。
- 外部への取得は、試験の実走で公開の RSS を数件だけ。ControlDeck の本番・データには触らない（ControlDeck の本番の checkout で pull しない）。
- 報告・PR・Release ノート・docs は日本語で。目標値と実測値を分け、未実装を実装済みと書かない。

## 8. 利用者の要望（決まったこと・2026-11-23〜24）
- 名前は「Noesis」。Noesisが 24 時間集めて正本を持ち、ControlDeck は必要なデータを受け取る（Noesisが止まっているときだけ自分で集める）。ControlDeck の News の設定で、機能の入・切（画像生成を含む）と受け取る範囲を変えられる。設定はそれぞれ別。
- ControlDeck で生成した画像（とリーダーの要約・訳）はNoesisへ送って保存する。
- 1 日 1,000 件は読み切れないので、Obsidian のように要素を取り出して知識（カード・つながりの地図・履歴と矛盾）にし、ホットトピック（上位 10）・新着の傾向・分析の画面・ControlDeck の Web 調査との組み合わせに使う。
- OpenRouter の無料 LLM を積極的に使い、QNAP 側で処理する。無料モデルの上限はアカウントで 1 日 1,000 回（Noesisは既定 800 回）。1 回 20 件（2026-11-24 に 30 → 20。理由は research-free-llm-batch.md の追記）（実測の根拠あり）。
- 数百万件を非力な CPU で速く。メモリのキャッシュを使ってよい（16GB を占有しない）。書き込みはまとめて、常に書き続けない。お休みモード（既定 切）。
- 画像が抽出できなかった記事は画像を出さない。グラフィカルな画面。アプリとアイコン（iOS のホーム画面・QPKG）。
- Linux で先に作り、そのあと QPKG。CI は極力使わず、手元の試験で。開発の決まりは ControlDeck と同じ。

- **分析の集計の表**: 記事を保存する経路（`writer._flush`）に `analytics.apply` が付いている。記事の列を足す・保存の経路を変えるときは、集計の表（`analytics._facts`）と増分・作り直しの一致の試験（`test_incremental_equals_rebuild`）を見る。
  `store.apply_staged` は「保存で初めて画像が付いた記事」を返す（画像のある数の増分のため）。直接 `upsert_items` で入れた記事（E2E の seed など）は増分に入らないので、集計の表は次の読みの作り直しで揃う（`ana_meta` が無いか指紋が違うとき）。
  E2E の分析の数字は模擬（`frontend/e2e/mock.ts` の HOT・OVERVIEW など）で、実データではない。
- **ECharts**: `frontend/src/features/analytics/echarts.ts` で部品を選び、`Chart.tsx` が動的 import で描く。版を上げるときは `package.json` の固定の版と別チャンクの大きさ（約 590KB）を見る。

- **検索の索引・本文・圧縮（v0.2 後半）**:
  - 索引は `searchindex.py`（news_items のトリガーが追う）。**news_items の列を足す・名前を変えるとき**は、トリガーと `_row()` の式（`title, summary_ja, 物の名前, summary, source`）を見る。トリガーを作り直すには、古い DB では `ensure` が `CREATE TRIGGER IF NOT EXISTS` のため、先に落とす。
  - 試験で「古い DB」を模擬するときは、列・表を落とす前にトリガー（`news_items_ai/ad/au`）も落とす（トリガーが物の表を参照していて、先に表を落とすと ALTER が失敗する）。
  - 本文の取り出しの試験は `bodies._http` を差し替える（`net.get` ではない）。`bodies._robots`・`_deferred`・`_host_last` はモジュールの状態なので試験の前に空にし、`HOST_PACE` を 0 に。
  - `trafilatura.extract` に `deduplicate=True` を付けない（プロセスの中で見た段落を覚えていて、同じ段落を持つ別の記事の本文が消える）。
  - 本文はまとめ書きに積む（`writer.stage_body`）。取れた・取れないの記録は 1 日の上限の数え（`bodies.used_today`＝保存済み＋未保存）に入る。再起動で未保存の分が消えると、その記事はまた試される（上限を少し超えうる）。
  - **NHK・BBC は X-Robots-Tag: noarchive を返す**ので、本文は取らない（取れない理由に「保存しない指示」と出る）。これは仕様。
  - 100 万件の索引は約 3GB（trigram が大半）。QNAP の SSD の容量に注意。圧縮（抜粋）では DB は縮まない（VACUUM が要る）。

- **connector（v0.7 前半）**:
  - 新しい connector を足すとき: `connectors.SPECS` に Spec（種類・既定の予算・設定の既定・鍵の有無・`run` の関数名）、`connector_terms.TERMS` に利用条件（**公式の資料で確かめてから。読めなければ unconfirmed**）、`conn_impl.py` に `async def <名前>(ctx) -> Result`（通信は `ctx.get`/`ctx.json` だけ。結果は `ctx.begin()` の入れ物へ。文書は rec の dict）、`connectors.normalize_settings` に設定の検査。試験は `connectors._http` を差し替える（`tests/test_connectors.py` の `fake`）。ページを取る connector は `conn_impl._robots_rules`（bodies の robots 判定）を通す。
  - 新しい connector は既定で切。既存の取得を載せ替えたもの（`Spec.adapted`）だけ既定で入。`gate` を通さない取得経路を足さない（`service._fetch_one` が既存の取得、`connectors.run_one` が新しい取得）。
  - 文書・辺・Metric の書き込みは `writer.stage_connector` → `docstore.apply`（まとめ書き）だけ。識別子は `docstore.paper_idents` で同定（論文は DOI・arXiv ID・OpenAlex・S2）。直接 `Document` を作らない。
  - 段は上げるだけ（`docstore.promote`）。ニュースの記事の段は `docstore.news_tiers`（本文は body_state・取り出しは extract_v）。extract_v を別の経路で書き換える処理を足したら、writer の `tiered` の集合（patches の `extract_v`）を見る。
  - テストが既定のチャンネルの語に偶然合って昇格しないよう、`test_connectors.py` の fixture は語による規則（channel・hot・watch）を切にしている。
  - 秘密: 鍵は `connector.<id>.key`（secretbox）。`ctx.get` が自動で付ける。診断の束・応答に値を出さない（試験あり）。

- **検索の道具（v0.6）**:
  - 読む API は必ず `kg_router.scopes_for(user, confidential, sensitivity)` を通す（範囲外は 403）。新しく物・主張・関係・文書・調査を返す API を足したら、`tests/test_retrieval.py` の `_tool_calls`（全部の読む API を機密の語で確かめる）にも足す。`entities` を直接返す古い API も同じ（v0.5 で漏れていた）。
  - `auth.read_user` は「読むだけの POST」専用。**書き込みや副作用のある API に付けない**（トークンが POST できてしまう）。`test_link_token_cannot_call_any_management_api` が `read_user` の付いた API を許可として扱うので、付けるときは副作用が無いことを確かめる。
  - **datetime を `text()`・`exec_driver_sql` に直接渡さない**（Python 3.12 の警告。pytest が落ちる）。`kg._sql_dt` か `strftime("%Y-%m-%d %H:%M:%S.%f")` の文字列で。
  - neighbors・ppr の辺の読みは `kg_view.edge_rows`・`adjacency` だけ。ハブは索引の順で k 本で止める（`hub_k`）。`relationships` に列・型を足したら両方の SQL と索引（`ix_rel_*`）を見る。
  - キャッシュの版は `PRAGMA data_version`。試験でキャッシュが邪魔なら `rcache.reset()`（autouse で入れる）。つないだ相手の区分は**つないだ時点**で決まる（設定を変えても既存の相手は変わらない）。


## QNAP の機械（QnapAssistant）の操作・計測・同期（feat/qnap-machine）
- 推論 PC から QNAP の QnapAssistant（souten-yd/QnapAssistant の `/api/remote/*`・docs/REMOTE.md）を、更新・負荷の計測・データの同期。設定の「QNAP の機械」カードと診断の「QNAP の機械の負荷」。コードは `qnap_machine.py`・`qnap_router.py`・`QnapMachineCard.tsx`。
- 実機の手順（利用者）: QNAP の管理画面（更新タブ）で遠隔の操作を有効にして「ペアリング番号を出す」→ Noesis の設定で住所（http://QNAP:11435）と 6 桁を入れる。QNAP の実機では未確認（qpkg_cli の書式・実際の負荷の点）。
- 落とし穴: QNAP の hwmon の温度の読みは機種で遅い（QnapAssistant 側で 1 ファイルに固定済み）。QnapAssistant の Release に署名は無い（SHA-256 は同じ Release の中なので壊れの検出まで）。

## QNAP のベンチマーク（feat/qnap-bench・2026-11-30）
- 設定の「QNAP のベンチマーク」カード（`QnapBenchCard.tsx`・`qnap_bench.py`・`/qnap/bench*`）。QNAP の QnapAssistant v0.7.0 の `/api/remote/bench*` を呼ぶ。QNAP 側は token 不要（LAN だけ）なのでペアリング無しで住所だけで測れる。更新・負荷・書き出しは token のまま。
- ふだんは「いまのモデルで測る」と前回の結果。エキスパートでモデル・設定（スレッド・文脈・ubatch・cache-reuse・端末・GPU 層・MTP）・仕事の組・記事の数・過去の結果の比較表・モデル取得（Hugging Face と SHA-256 必須）。記事は公開のニュース（user_id 空・重複でない）だけ。結果の記録は QNAP が持つ（最大 50 件）。
- 試験: backend 956 件合格・E2E の qnap.spec 16 件合格。**QNAP 実機では未測定**（QnapAssistant v0.7.0 の Release と導入のあと）。
- 落とし穴: E2E の自前のバックエンドがポートを掴んだまま残ると、次の実行は古いサーバーに当たって Internal Server Error になる（`ss -ltnp` で確かめて止める）。


## arXiv の取り込み（feat/arxiv-full・2026-11-30）
- 設計は ARCHITECTURE の「arXiv の取り込み」。部品は `arxiv.py`、補いと言及は connector `arxiv_api`（`conn_impl.arxiv_api`）、RSS の整理は `service.refresh` の `arxiv.merge_feed_items`。試験は `tests/test_arxiv.py`（偽の RSS・Atom。外へ通信しない）。
- **本番へ入れたあとに見ること**: ① arXiv の分野ごとの 1 日の新着の件数（funnel の arxiv・source_key ごとの saved／`same_arxiv_id`／`replace_not_stored`）② 保存済みの connectors.json に arxiv の件数（3,000/日）が残っていて足りるか ③ 新着の記事が全件になったので、下ごしらえ・取り出しの LLM の割り当てを食わないか（prep の上限・夜の埋め戻し）④ `arxiv_api` の 1 回の実行時間と、補い・言及の件数（connector の last）。
- 落とし穴: 補いの空きは `polling` の `ok_at`（この版から記録）。入れた直後は一度も記録が無いので、最初の成功の 1 回あとから補いが働く。RSS 取得の 3 秒の間隔は、同時 4 本の取得では sleep 上限 10 秒に当たり厳密ではない（既存の仕組み）。

## ニュースの保持の決まり（2026-12-04・feat/retention-tiers）

- 件数の上限で消す方式をやめ、古い記事は**消さずに縮める**（`backend/noesis/retention.py`。段 0 全部／1 本文の訳を手放す／2 本文を手放す／3 題・URL・日付だけ）。設定は settings.json の `storage.retention`（enabled・max_gb・tier_days・focus_categories・focus_channels・fetch_log_days）。
- 一般は 90 日・1 年・3 年で段 1・2・3、重点分野（情報源の分類・チャンネル）は 1 年・3 年で段 1・2。star・出来事の記事は縮めず、要素を取り出した記事は段 2 で止める。容量（max_gb、既定 20）の 90%・100%・110% で一般の境目を 1/2・1/4・1/10 に前倒し。取得の記録は 30 日。
- `archive_keep` は決まりが入っているあいだ最後の安全弁（500 万件まで消さない・star と知識の記事は残す）。`retention.enabled=false` で旧の動きへ戻る。
- 年ごとの別 DB（archive-YYYY.sqlite3）は**採らない**: 記事の url の一意・全文検索の trigger・複製の trigger・合流が 1 つの DB を前提にしており、横断の検索と重複の判定を作り直す費用に対し、本体の大きさの削減は段 3 の記事で 1 件あたり約 3〜4KB。本体が 10GB を超えたら再検討する。
- 段下げの戻し方: 手放した本文・訳は戻らない（元の記事は URL で開く）。戻したいときはバックアップ（世代）から。`store_level` を 0 に戻すだけでは中身は戻らない。再び縮めたくなければ `enabled=false`。
- 落とし穴: 段下げ前に取り直された記事（古い URL がまだ配信に残る）は抜粋が戻るが、段の印は残る（再度は縮めない）。

## 掲示板 段 1（feat/board-stage1・2026-12-04）
- 入口の設計は `docs/PLAN-board.md`。コードは `backend/noesis/board.py`（中身）・`board_router.py`（API）・`board_guard.py`（秘密・指示らしい文の検査）。表は news DB の `board_posts`・`board_tasks`・`board_machines`（複製の対象なので、既存の `repl_log` に自動で乗る）。
- 試験: `tests/test_board.py`（1 プロセス・37 件）・`tests/test_board_duo.py`（2 プロセス: 複製・写しの拒否・kill -9 のあとの取得・重複の送り・予定した切り替えをまたぐ取得の番号）。
- 未着手（次の段）: 閉じた仕事の保管庫への移動・swarm の claim_next への接続・分かれた状態の 2 プロセスでの突き合わせの試験（いまは突き合わせの関数の単体試験だけ）。
- **画面（feat/board-ui・2026-12-05）**: ナビ「動き」の 3 つ目「掲示板」（/board・`pages/Board.tsx`・`api/board.ts`）。普段は要対応（人の答えが要る質問・隔離・期限切れ・再開待ち・滞留）・終わっていない仕事・スレッドの一覧（仕事・質問・連絡・出来事で絞る）だけ。機械（名前・権限・最後に見た時刻）と板の健康（期限切れ・滞留・隔離・断った数と理由）はエキスパートだけ。人の操作: 質問に答える（既定のとおりにするも）・仕事を済みにする／やめる・15 分延長。API は `/board/view/*`（管理者の session だけ・`board_view.py`）。機械の最後に見た時刻と断った数はメモリだけ（再起動で 0）。
- **通知**: 新しい経路は作らず、`board_view.problems()` を診断の要対応（`diagnostics.problems`・area=board）に足した。要対応の札・設定の印・60 秒の覚えにそのまま乗る（押すと /board）。WebSocket の合図は、既存の通知が使っていないので作らず、画面は 15 秒ごとの軽い読み取り。
- 試験: `tests/test_board_view.py`・E2E `frontend/e2e/board.spec.ts`（320・390・1280・ライト／ダーク）。
- **権限の移行（重要）**: 機械の既定の権限は read・post・ask・claim。仕事を配る（task の投稿＝dispatch）機械と、合否・マージの出来事を書く（gate）機械には、管理者のログインで明示して与える: `PUT /api/v1/board/machines/<つないだ名前> {"roles": ["read","post","ask","claim","dispatch","gate"]}`（trust は `{"trust": "external"}` で絞れる）。機械の表 board_machines は複製されるので、正本で与えれば写しにも届く。与えるまでは task・関門の出来事・gate が 403/rejected になる（送り箱は死んだ手紙として理由を残す）。

## 停止（SIGTERM）が 2 分かかって SIGKILL された件（fix/graceful-stop・2026-12-05）

- 症状: 12/05 05:21 の `systemctl --user restart noesis.service` が `stop-sigterm timed out`（TimeoutStopSec=120）→ SIGKILL。
- 原因: `main.lifespan` の終わりの `writer.shutdown()` が、書き手のスレッドが長い仕事（1 回の書き込みの仕事）を実行している間、その後ろに積んだ「最後の保存」の結果を**期限なしで**待っていた（`fut.result()`）。一時の置き場で `writer.run` に 300 秒の仕事を流して SIGTERM を送ると再現（何も走っていなければ 0.5 秒で止まる）。待っている間は uvicorn は終われず、途中で取り消す手段も無い。ほかの背景のタスクの取り消し待ち（`await task`）も無期限だった。
- 直し: ①`writer.shutdown(timeout=10)` は 10 秒で諦め、理由（書き手が実行中の仕事の名前・秒数・未保存の件数）を標準エラー（journal）へ出す。SQLite の未確定の書き込みは戻る。停止後に残った仕事は失敗で返す。②背景のタスクの取り消しは最長 5 秒（応えないタスクは名前を出す）。③uvicorn は `timeout_graceful_shutdown=5`。④`cli._run` の `StopWatchServer` が合図の時点で 20 秒の見張りを起こし、止まっていなければ全スレッドの位置を標準エラーへ出して `os._exit(1)`。結果: 書き手が塞がっていても約 11 秒、見張りが働いても 20 秒で止まる（前は 120 秒＋SIGKILL）。
- 落とし穴: リングバッファのログ（`logbuf`）はプロセスと一緒に消える。停止の最中の記録は `logbuf.stop_note`（標準エラーへも出る）を使う。Claude の Bash 経由で起こした子は SIGTERM が塞がれて引き継がれる（試験・再現では `pthread_sigmask` で開ける）。
- 未対応: 書き手の長い仕事そのものは途中で止められない（協調の中断の印は無い）。その間のバッファ（未保存の取得結果）は 10 秒で諦めた分だけ失い得る（次の取得で取り直す）。単位ファイルの TimeoutStopSec=120 は変えていない（見張りが 20 秒で先に落とす）。
- 外の事例: uvicorn は `timeout_graceful_shutdown` が無いと、つなぎっぱなしの接続を無期限に待つ。Python 3.12 の `asyncio.run` はデフォルトの executor の終了を最長 300 秒待つ。systemd は TimeoutStopSec 後に SIGKILL。

## つまずきの台帳 段 2（feat/pitfalls・2026-12-05）
- 設計は `docs/PLAN-board.md`「つまずきの台帳」。コード: `backend/noesis/pitfalls.py`・`board_router.py` の `/board/pitfalls`・`frontend/src/pages/Pitfalls.tsx`。試験: `tests/test_pitfalls.py`・E2E `pitfalls.spec.ts`。
- 整理の層はメモリ（再起動で最初から畳み直す。stumble の行数に比例・上限 2 万件の指紋）。複製の突き合わせで古い番号の行が入っても、最大の番号が戻ったときは作り直す。
- 縮小（2026-12-05・feat/pitfalls-trim）: `find` は完全一致の指紋と同じファイルだけ（似た症状の語の重なりは削除。`text` は無視）。ControlDeck 側は送りを 1 日 1 回・MCP 道具を廃止・添え書きは直しあり完全一致の最大 2 行。
- 次の手: （似た症状の埋め込みは評価の結論で作らない）・整理の層の「知識の札」への昇格（段 4）。

## 国会図書館（NDL）専用のコードを削除した（chore/remove-ndl・2026-12-13）
- 利用者の決定「国会図書館関係のコードは不要」。データは 0.2.23 の取り除きで正本・写しとも消し済み（12/12 に atlas の段・生成物が 0 を確かめた）。取り除きの道具（`source_purge.py`・`/connectors/ndl/purge`・画面のカード・peer の `purge` 段）も役目を終えたので一緒に消した。
- **消したもの**: `conn_ndl.py`・`ndl_store.py`・`source_purge.py`・`atlas_priority.py`・`atlas_claims.py`・`knowledge/quota.py`、connector `ndl_catalog`・`ndl_text`、仕事 `atlas.*`、`/atlas/books*`・`/atlas/status`・`/atlas/progress`・`/atlas/claims*`・`/atlas/classes`・`/knowledge/demand`・`/knowledge/books/*`、表 `knowledge_demand` のモデル、分野 `books`（`registry.RETIRED`）、NDL の試験・見本・E2E（`ndl-purge.spec.ts`）。`registry.set_limits`・`connectors.clear_cursor`・`conn_ndl.parse_layout_xml` も呼び元が無くなり消えた。
- **残した部品（NDL 以外でも使う）**: `POST /atlas/mentions`（`shard` は engineering・software の必須）・`GET /atlas/concepts/lookup`・`POST /atlas/concepts/bulk`・概念の札・`/atlas/suggest`・taxonomy の読み取り・`ConceptDict`（ControlDeck の simbench が名寄せの辞書として引く）・`aliases` の名寄せ・汎用の続き（`Ctx.cursor`・`more`。使い手は今は無いが仕組みは汎用）。国会会議録の connector（`kokkai`・`conn_v08.py`）は NDL の API だが国会の発言を集める別の機能なので残した。
- **落とし穴**: ①ControlDeck の `atlas_worker`（`news/hub_sync.py` が呼ぶ）は `atlas.*` を借りに来る。Noesis は ValueError（422）で断る。ControlDeck 側で止める。②`shards.json` に `books` の行が残っていても `registry.load` が飛ばす（`test_atlas.py::test_retired_books_shard_and_atlas_jobs_do_not_come_back`）。③`data/knowledge/books/` のファイルは開かれないだけで残る。要らなければ手で消す。④NDC の記号の範囲で作る分野の木（`atlas.FIELDS`）は書き手が無い（読み取りだけ）。縮小は次の整理。
- 試験: `tests/test_atlas.py`（概念の入口に縮めた）・`tests/test_link.py`（allowed_writes）。画面: `ConnectorsPanel.tsx`・`api/connectors.ts`・`e2e/mock.ts`（connector は 12 行）。

## 話題のランキング（2026-12-13・feat/topic-ranking）

- `GET /api/v1/events/ranking`（`backend/noesis/ranking.py`。読むだけ・LLM なし）。sort＝size（記事が多い）・sources（出どころが多い）・surge（直近 24 時間 − その前 24 時間の記事。出どころ数×3 が上限）・recent。field＝ステーションの分野 id（決め方は `station.best_field`＋MIN_SCORE の 1 か所）・days（1〜60）・limit（既定 20・最大 50）・offset。出どころ 1 つのイベントは出さない。
- 分野の判定はイベント id＋記事数ごとにメモリへ覚える（上限 4 万）・伸びの集計は 60 秒覚える。分野で絞るときは並べ順に 200 件ずつ判定し、必要数で止める（total は null・has_more で続きを知る）。
- 使い手は ControlDeck の News 画面「話題」。`/events`（list_events）は別の用途（一覧の素の取り出し）で残す。
- 重要度（sort=importance）: `ranking.WEIGHTS`（出どころ 3.0・記事 0.7・一次情報 1.5・伸び 1.5・ホット 1.5・新しい物 1.5・新しさ 2.0・半減 24 時間）。評価は ControlDeck-評価/2026-12-13-読むべきニュースの抽出/（candidates.json・eval/）。重みは正解のラベルを見て直す。
