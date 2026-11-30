# QPKG（QNAP のアプリ）

QNAP（x86_64。例: TS-253Be の Celeron J3455）向けの QPKG の作り方・入れ方・確かめ方。2026-11-24。

## 中身
| 置き場（QPKG の中） | 中身 |
|---|---|
| `python/` | python-build-standalone の CPython 3.12（版と sha256 を `packaging/qpkg/build.sh` で固定。glibc 2.17 以上で動く） |
| `site/` | 依存（`packaging/qpkg/requirements.lock` の版。manylinux2014 = glibc 2.17 の wheel だけ） |
| `app/qnapnewshub/` | サーバー（backend） |
| `web/` | build 済みの画面（QNAP の上では build しない） |
| `QnapNewsHub.sh` | 起動・停止（App Center から） |
- `.pyc` は build のときに作る（`--invalidation-mode unchecked-hash`）。動いている間は QPKG の置き場に書かない（`PYTHONDONTWRITEBYTECODE`）。
- QPKG にまとめるのは公式の QDK 2.5.3 の `qbuild`。手元の機械にシステム全体で入れずに済むよう、podman のコンテナ（debian bookworm-slim ＋ QDK の deb〔sha256 固定〕＋ ImageMagick）の中で使う。アイコンは `packaging/qpkg/icons/` の PNG を GIF（64・80・灰色）に変える。

## 作る
```
./hub.sh setup && ./hub.sh build      # 依存と画面
./hub.sh qpkg                          # → dist/QnapNewsHub_<版>_x86_64.qpkg と .sha256
```
取得物（Python・QDK の deb）は `packaging/.cache/`（git に入れない）。大きさは約 90MB。

## 入れる（利用者の QNAP）
1. QTS の App Center → 右上の「手動でインストール」（＋の箱のアイコン）→ `QnapNewsHub_<版>_x86_64.qpkg` を選ぶ。QNAP の署名が無いアプリなので、QTS の設定で「デジタル署名の無いアプリのインストールを許可」が要る（App Center の設定）。
2. 入ると自動で起きる。App Center の「開く」か `http://<NAS の IP>:8788/`。
3. **最初の管理者を作る番号**: 初めて開くと「一回限りの番号」を求められる。番号は QTS の **通知センター → システムのログ** に「[QnapNewsHub] 最初の管理者を作る一回限りの番号: XXXX-XXXX-XXXX」と出る（QTS の管理者だけが見られる）。データの置き場の `setup-token.txt`（0600）にもある。管理者を作ると番号は消える。
   - 理由: QPKG は LAN（0.0.0.0:8788）に待ち受けるので、番号が無いと LAN の誰でも先に管理者を作れてしまう。
4. 設定 → LLM で OpenRouter の鍵を入れる（または、v0.3 以降は ControlDeck から封じて渡す）。

## データの置き場
- 既定は `<QPKG の置き場の隣>/QnapNewsHub-data`（例: `/share/CACHEDEV1_DATA/.qpkg/QnapNewsHub-data`、権限 700）。`/etc/config/qpkg.conf` の `[QnapNewsHub] Data_Dir` で変えられる（止めてから変え、中身を移す）。
- **QPKG を更新しても、消しても、データは残る**（QDK は QPKG の置き場だけを消す）。データも消したいときは、QPKG を消したあとに SSH でこの置き場を消す。
- 更新のときは、古い版のプログラム（python・site・app・web）を消してから新しい版を入れる（`package_routines`）。

## メモリ上の実行（tmpfs）と読み書きの最小化（2026-11-30 利用者）
利用者の決まり: **QNAP では読み書きを最小にする。Python など実行の環境はメモリ（tmpfs）に作る。書き込みはまとめ書き**（間隔は選べる。既定 1 時間）。QNAP の RAM は 16GB で、計画的に使う。

### 起動の台本（`QnapNewsHub.sh start` → `ram-stage.sh` の `ram_stage`）
1. **展開するか決める**: `QNH_RAM=0` なら展開しない（ディスクのまま動く）。置き場は `QNH_RAM_DIR`（既定 `/dev/shm/qnapnewshub`。QTS の root の起動では `QNH_RAM_MOUNT=1` で専用の tmpfs を `mount -t tmpfs -o size=768m,mode=0700` する）。
2. **同じ版が展開済みならそれを使う**（アプリだけの再起動はコピーし直さない。印は `run-<版>/.complete`。tmpfs は電源を切ると消えるので、起動のたびに最初から作られる）。版が変わったら古い `run-*` と途中の `stage.*` を先に消す。
3. **空きを確かめる**: 要る量 ＝ `python`・`site`・`app`・`web` の合計（`du -sk`）＋ 1 割強 ＋ 32MB。足りなければ展開せずディスクのまま動く（アプリは止めない）。
4. **コピーする**: `stage.<pid>` に `cp -a`（権限・リンクを保つ）→ ファイルとリンクの数が元と同じか確かめる → **メモリの上の Python で `import qnapnewshub` ができるか確かめる**（失敗したらディスクのまま）→ `.complete` を置いて `run-<版>` へ rename（途中で止まった半端な展開を使わない）。
5. **メモリの上で起動する**: `PY`・`PYTHONPATH`・`NEWSHUB_WEB`・`SSL_CERT_FILE` は `RUN_ROOT`（`run-<版>`）の中を指す。`TMPDIR`・`SQLITE_TMPDIR` はメモリの `tmp/`（SQLite の並べ替え・一時の作業がディスクへ出ない）。`NEWSHUB_QPKG_ROOT` は**ディスクの置き場のまま**（アプリの更新の入れ替えはディスクに対して行い、再起動で新しい版が展開し直される）。
6. **停止**（SIGTERM）: Noesis がメモリのまとめ書きを書き切る（最大 100 秒）。展開は残す（すぐ起動し直せる）。**アンインストール**（`remove`）で展開を消し、mount していれば外す（`ram_clean`）。
- **番号の取り合いと起動の失敗**（2026-12-01 の実機: QNAP の別のアプリ〔node〕が 127.0.0.1:8788 を使っていて、サーバーが起きてすぐ終わり、原因がどこにも残らなかった）: 起動の前に、サーバーと同じ形で試しに bind し、取れなければ起動せず QTS のシステムのログに「ポート … を別のプログラムが使っている」と出す（`port_busy`。番号は qpkg.conf の `Web_Port`・`Service_Port` で変える）。サーバーの出力は、終わったときの最後の 32KB だけを `<データ>/last-start.log` に書く（`tail -c` が終わるまで溜めるので、動いている間はディスクへ書かない）。起動の 15 秒後に止まっていたら、システムのログでそのファイルを指す。模擬の試験は `qts-sim.sh` の段 5。
- ディスクを読むのは、起動の 1 回（コピー）と、データ（SQLite）・設定だけ。動いている間の import・拡張モジュール（.so）の読み込みでディスク（HDD の休止）を起こさない。`.pyc` は build で作ってあり、動いている間は書かない（`PYTHONDONTWRITEBYTECODE`）。
- 試験: `backend/tests/test_qpkg_ram_stage.py`（本物の sh で、展開・使い回し・版の入れ替え・領域不足・Python の起動失敗・切・片付けと、起動台本が展開先を指すこと）。**確かめていない**: QTS の実機（`/dev/shm` の大きさ・mount できるか・busybox の `cp -a`・`df -Pk`）・実際の依存の大きさでの展開の時間。

### 16GB の予算（計画値。QNAP 実機で測って直す）
| 項目 | 目安 | 根拠・守り方 |
|---|---|---|
| QTS・他の QNAP のサービス | 3.0GB | 実機で `free` を測る。ここは増やせない前提 |
| tmpfs: 実行の環境（python・site・app・web） | 約 0.35GB（上限 0.75GB） | 手元の依存の合計で python 約 70MB・site 約 220MB・app／web 約 15MB の見積り。mount の size で上限 |
| tmpfs: 一時ファイル（tmp） | 0.15GB | `TMPDIR`。大きな一時ファイル（取り込み・書き出し）は置き場のディスクへ（migration の work） |
| Noesis（Python の常駐） | 約 1.5GB | 待機の RSS ＋ 検索のキャッシュ・地図・まとめ書きの溜まり（設定の上限。既定 128MB・休止中の保持は最大 2 倍）＋ 翻訳モデル（QuickMT）を読んだとき |
| LLM: llama-server の Gemma 4 E2B | 約 3.0GB | 量子化の重み＋ KV。常時読み込み |
| LLM: PLaMo 0.8B | 約 0.7GB | 翻訳・短い処理用 |
| 将来の枠（埋め込み・ベンチマーク・ControlDeck の連携の一時） | 1.5GB | 足すときは先にこの表を直す |
| ページキャッシュ（SQLite・検索の索引）と余裕 | 約 5.8GB | **空き（`MemAvailable`）を 3GB 以上に保つ**。割ったら LLM を降ろす・まとめ書きの上限を下げる |
| 合計 | 16GB | |
- 負荷の記録（loadlog）が 1 分ごとに `mem_total`・`mem_avail`・RSS を残す。診断の「この Noesis の負荷の記録」で、実機の空きの最小が 3GB を下回っていないかを見る（予算の検証）。
- まとめ書きの溜まりの上限（設定の「溜まった件数・量の上限」）は、この表の Noesis の枠の一部。上限を上げるときは、この表の Noesis と余裕の行を一緒に直す。

### まとめ書きの間隔と量の上限（設定 → 保存）
- 間隔は選ぶ: 5 分・15 分・30 分・**1 時間（既定）**・3 時間・6 時間・12 時間・24 時間（`storage.flush_minutes`。古い設定の中途半端な値は近い選択肢へ寄る）。長いほど書き込みが減り、強制終了・停電で戻る分（その間隔のぶん）が増える。
- 加えて **溜まった量の上限**（`storage.max_items` 件・`storage.max_mb` MB）を超えたら、間隔を待たずに書く。
- 停止（SIGTERM）と更新の前には必ず書き出す（`writer.shutdown`。負荷の記録の点も積んでから）。「いますぐ保存」（診断）でも書ける。
- 未書き出しの量（件数・見積りのバイト・いちばん古い物の経過）と最後に書いた時刻・次の予定は、`GET /api/v1/diagnostics/write-status`（管理者）と、診断の「保存と I/O」に出る。
- 小さな設定ファイル（settings・channels・sources・hub）は、ファイルの状態（inode・更新時刻・大きさ）が変わるまでメモリから返す（`filecache.py`。毎回の読み込みと JSON の検査をなくす）。書くのは今までどおり書き手（`writer.write_file`）だけで、書いた直後に覚えを捨てる。
- 測る道具: 負荷の記録（loadlog）に、**1 時間あたりの書き込み・読み込みのバイト数と回数**（プロセス `/proc/self/io` と機械全体 `/proc/diskstats`）・まとめ書きの回数を足した（`loadlog.io_hourly`。`GET /api/v1/load/summary` の `io`。診断の負荷の詳細に表）。QNAP の記録を推論 PC の Noesis が写すので、PC の画面から QNAP の 1 時間あたりの書き込みが見える。

## 更新（アプリの中から）
0.1.1 から、設定の「アプリの更新」で、GitHub の Release の署名つきの .qpkg を確かめて入れられる（docs/UPDATE.md）。起動台本は `NEWSHUB_INSTALL=qpkg`（QPKG で動いている印）と `NEWSHUB_QPKG_ROOT`（QPKG の置き場）を渡す。取得物はデータの置き場の `updates/`（QPKG の更新でも消えない）。模擬: `packaging/qpkg/test/run-sim.sh update`。

## QNAP を primary にして、推論 PC を follower にする（2026-11-30・Noesis 同士のデータリンク）
QNAP で運用を始めたあとも、推論 PC の開発用 Noesis で QNAP の記事・知識・**負荷**を見て改善できる（一方向。PC から QNAP へ書き戻さない。設計は ARCHITECTURE 14.7）。
1. **QNAP（primary）**: 普段どおり QPKG を入れて運用する。負荷の計測は自動で始まる（1 分ごと・30 日・上限 64MB。設定の `load`）。PC から見えるよう、設定の「待ち受け」で LAN に出す（QPKG は既定で 0.0.0.0:8788）。金庫の分野（案件・アイデア・規格）まで PC へ写したいときだけ、**つなぐ前に** 設定の `link.allow_vault` を true にする（既定は公開だけ。機密の物・辺も `link.allow_confidential` が要る）。
2. **QNAP の画面**: 設定 → 「ControlDeck とつなぐ」→「つなぐ番号を出す」（6 桁・10 分・1 回だけ）。
3. **PC（follower）の画面**: 設定 → 「別の Noesis を追う」→ 相手の URL（例 `http://<NAS の IP>:8788`）と番号を入れて「つなぐ」。最初の同期が始まる。PC の Noesis は **自分の取得を止める**（既定。同じ記事を 2 回取りに行かない。エキスパートで切れる）。
4. 写す知識の分野は、エキスパートの「写す知識の分野」で選ぶ（金庫の分野は、つなぐ前に QNAP が許していないと 403 で来ない）。
5. **負荷を見る**: PC の診断 → 「相手の負荷（QNAP の記録）」。詳細はエキスパート。「JSON で書き出す」で改善の材料にできる。
6. 止める: PC の画面の「止める」（自分の取得が戻る）・「つなぎを解く」。QNAP 側のトークンの取り消しは、QNAP の「ControlDeck とつなぐ」の一覧で（取り消すと PC は読めなくなる）。
- QNAP のデータを作り直した（バックアップを戻した等）ときは、PC の「全部取り直す」。
- 確かめていない: QNAP 実機（TS-253Be）での計測の重さ・30 日ぶんの大きさ。

## 止める・更新
- 停止は SIGTERM。Write Coordinator がメモリに溜めた記事・負荷の点を書き切るまで最大 100 秒待ち、それでも止まらなければ強制終了（`qpkg.cfg` の QPKG_TIMEOUT は停止 120 秒）。
- 待ち受けのポートは `qpkg.cfg` の 8788（`qpkg.conf` の `Web_Port` を変えると起動台本が従う）。待ち受けのアドレスは起動台本が 0.0.0.0 を渡す（設定の画面の「待ち受け」より環境変数が勝つ）。
- **更新しても待ち受けの番号を変えない**: QDK の `register_qpkg` は、入れるたび（更新を含む）に `qpkg.conf` の `Web_Port`・`Service_Port` を `qpkg.cfg` の既定（8788）で上書きする。`package_routines` の `pkg_pre_install` がいまの番号を覚え、`pkg_post_install` で戻す（同じ shell で呼ばれ、起動はその後）。新しく入れたときだけ 8788。0.1.x（8787）の利用者も 8787 のまま（2026-12-01 の実機: 0.2.1 では 8787 を 8788 に移し、その QNAP では別のアプリ〔node〕が 8788 を使っていて起動しなかった）。模擬の試験は `qts-sim.sh` の段 6。LAN の発見の UDP 8788 とは TCP と UDP で別なのでぶつからない。

## 確かめ方（実機が無いとき）
```
./hub.sh qpkg && packaging/qpkg/test/run-sim.sh
```
CentOS 7（glibc 2.17 = 同梱の Python と wheel が求める最も古い glibc）のコンテナの中で QTS を模して（`getcfg`・`setcfg`・`log_tool` の模擬、`/etc/config`、`/share/CACHEDEV1_DATA/Public`、`/mnt/HDA_ROOT`）、次を確かめる:
入れる（QDK の成功の終了コードは **10**）→ 起きる（health・画面・manifest）→ 番号がシステムのログに出る・ファイルは 0600 → 番号なしの setup は 403・番号ありは 200・番号のファイルが消える → 動いている間に QPKG の置き場に .pyc を書かない → 同梱の Python で HTTPS が通る（証明書は certifi）→ 止まる → 入れ直してもデータ（管理者）が残る。

模擬と QTS の違い（模擬の側で合わせたもの）:
- QTS の busybox sh は `. qpkg.cfg` を今の場所から読むが、CentOS の bash は PATH から探す → 模擬で PATH に `.` を足す。
- インストーラは塊を 1KB 単位で切り出すので data.tar.gz の末尾に余りが付く。QTS では `/usr/local/bin/python` で切り詰めるか busybox の gzip が無視する。CentOS 7 の GNU gzip は警告（終了コード 2）にする → 模擬で 2 を成功として扱う。

### 2026-11-24 の結果（模擬・開発の PC）
すべて合格: 入れる・起きる（glibc 2.17）・画面 200・番号がログに出る・0600・番号なし 403／あり 200・番号のファイルが消える・.pyc の書き込み 0 件・HTTPS 200・SIGTERM で止まる・入れ直しで管理者が残る。

### 更新の模擬（`run-sim.sh update`）
0.1.0 相当の古い QPKG を入れる → 署名の違う Release は入れない（取得物も残らない）→ 正しい Release から API 経由で 0.1.1 へ更新 → サーバーが新しい版で起き直す・qpkg.conf の版が変わる・データ（管理者・ファイル）が残る・結果が `last.json` に出る。

## 確かめていないこと
- **QNAP の実機**（QTS の版・App Center の手動インストールの画面・署名の無いアプリの扱い・通知センターでの番号の見え方・電源を入れ直したあとの自動起動）。
- 実機の CPU（Celeron）での起動の時間・常駐のメモリ・待機の CPU。
- QuTS hero・ARM の機種（ARM 向けの QPKG は作っていない）。
