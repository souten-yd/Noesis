# 更新（署名つきの Release・確認・入れ替え・戻し）

2026-11-24（版 0.1.1 で入った）。実装は `backend/noesis/updater.py`・`update_router.py`・`release_key.py`、署名は `packaging/release/sign.py`、画面は設定の「アプリの更新」。

## 仕組み
1. **Release**（GitHub）に、`Noesis_<版>_x86_64.qpkg` と、署名の 2 ファイル `….qpkg.manifest.json`・`….qpkg.manifest.sig` を添付する（`./hub.sh release` が作る）。
2. **確認**: GitHub の API（`/repos/souten-yd/Noesis/releases`）で、今の版より新しい Release を探す。**1 時間に 1 回**（起動の 2 分あとから。2026-12-01 に 1 日 1 回から変更）と、画面の「今すぐ確認」。ETag を付けて GitHub の制限を節約する（304 なら前の結果のまま）。結果は**メモリだけ**（ディスクへ書かない）。お休みモードの間は自動の確認をしない。
   - 版の比較は SemVer（0.1.0 < 0.1.1 < 0.2.0-rc1 < 0.2.0）。試験版（prerelease）は設定で含めたときだけ対象（既定は含めない。`<データの置き場>/update-settings.json`）。
3. **更新**（QPKG で動いているときだけ。管理者の操作・確認の画面つき）:
   1. manifest と署名を取り、**署名を確かめてから**大きい .qpkg を取る（https だけ・`github.com`・`objects.githubusercontent.com`・`release-assets.githubusercontent.com` だけ・リダイレクトは各段を検査・300MB まで・manifest の大きさを超えたら止める）。
   2. **検査**: Ed25519 の署名（manifest のバイト列そのもの）・名前（`Noesis`）・版（Release の版と同じ）・大きさ・sha256。1 つでも合わなければ取得物を消して入れない。
   3. メモリの記事を書き切る（`writer.flush`）。
   4. 取得物をデータの置き場の `updates/` に置き（置いたものを確かめ直す）、**新しいセッションの子**（`start_new_session` = setsid。サーバーが止まっても道連れにならない）で `sh <qpkg>` を流す。QDK のインストーラーがサーバーを止めて、プログラムを入れ替え、起こし直す。QDK の成功の終了コードは **10**（0 も成功と見る）。
   5. 子が結果を `updates/last.json`（`{kind,from,to,rc,at}`）に、インストーラーの出力を `updates/install.log` に書く。画面は、サーバーが新しい版で起きると自動で読み込み直し、「更新しました／失敗しました（ログ）」を出す。成功は「終了コードが 10 か 0」かつ「今の版が目標の版」。
4. **戻す**: `updates/` に前の版（今より古い版）の取得物が残っていれば、「前の版に戻す」で、署名などを**もう一度検査して**入れる。取得物は「今入れる版＋それ以外で最も新しい 1 つ前の版」だけ残す。初めて更新するとき（手で入れた版しか無いとき）は戻せない。
5. **Linux（QPKG でない）**: 新しい版があることと手順を出す。git の checkout なら自動更新も使える（下の「自動更新」）。
6. お休みモードの間は更新しない（明けてから）。書き込みはすべて Write Coordinator（`writer.run`）を通す。

## 自動更新（2026-12-01・既定 入）

利用者「ControlDeck のように自動更新するようにして」「ユーザの負担を最小限にしつつ、堅牢性を保って」。実装は `backend/noesis/autoupdate.py`。設定 → 更新の「自動で更新する」で切れる（`update-settings.json` の `auto_update`・`idle_minutes`）。

- **入れる条件**: 確認ずみの新しい**正式版**（試験版は手動だけ）があり、署名などの検証が通り、**暇**のとき。暇の判定は `autoupdate.blockers()` の 1 か所で、5 分ごとに（新しい版があるときだけ）見る。
  1. 画面の操作（人の API の要求。機械どうしの鍵つきの通信・health・更新の画面の読み取りは数えない）が N 分（既定 10・エキスパートで 1〜240）無い
  2. お休みモードでない・夜の重い仕事の時間帯（設定の `night_from` 時〜6 時）でない
  3. 記事の取得・分析（取り出し）・同期の取り込み・ControlDeck が借りた仕事（lease）・まとめ書きの途中でない
  4. 同期の切り替え・取り直しの最中でない（`sync_blocker()`）
- **更新の窓（2026-12-14・利用者「QNAP の Noesis が毎回自動でアップデートされない」）**: 原因は、暇の判定が 5 分ごとの瞬間の値で、全条件が同時に空かないと入れないこと。QNAP（正本）は 1 日中記事を取得し・ControlDeck が仕事を借り続け・講座の文書でまとめ書きが続くので、ほぼ空かない（PC の写しは自分では取得しないので入る）。理由ごとの見送りの回数は**メモリだけ**で数える（`autoupdate._win["skips"]`・版が変わると数え直す。ディスクに書かない）。
  対策: 新しい正式版を見つけて（Release の公開時刻・無ければ最初に見た時刻）`quiet_after_minutes`（既定 60 分・10〜4320・エキスパート。旧 `quiet_after_hours` は 60 倍して読み替える）たっても入れられないときは、Noesis が**窓**を作る。
  - 窓の間（`rest.set_update_window`）: 新しい取得の回を始めない（`service.refresh` は `reason: update_window`）・分析・下ごしらえ（`rest.blocks_analysis`）を始めない・ControlDeck へ新しい仕事を貸さない（`jobs.claim` は空と `reason: update_window`）。借りている仕事は返却か期限の失効を待つ（延長はさせない）。**送り込み（書き込み）の受け付けは止めない**（止めるとデータが落ちるため）。窓の入りでまとめ書きを flush する。
  - 途中の処理が終わるのを最大 **15 分**待つ。入れたら（または 15 分で入れられなければ）窓を閉じて元に戻す。窓は**版ごとに 1 回**（15 分で入れられずに閉じた版は、次の窓を同じ版では開けない）・かつ前の窓から `window_gap_minutes`（既定 60 分・10〜4320）以上あける（`auto-update-state.json` の `window_at`・`window_versions`。窓を開けたときだけ書く）。開発中は 1 日に何度も Release するための形。
  - 窓のときの条件: **夜の時間帯は守らない**（窓を開けてよい）。**お休みモード中は窓を開けない**・**画面の操作中は待つ**・同期の都合（写しが先）も守る。
  - 見える化: 設定 → 更新（エキスパート）と診断に「新しい版 X が N 時間入っていません。主な理由（回数）。次の窓の予定」を 1 行（`public()["stalled"]`）。診断の要対応は 48 時間入らないときだけ。
- **同じ版の自動の試みは 1 回まで**（試みる前に `updates/auto-update-state.json` の `attempted` へ記録）。手動の「更新する」はいつでも通る。
- **QPKG**: 手動と同じ取得・検査・入れ替え。違うのは、入れたあとの確かめ（`proc.INSTALLER_SCRIPT`）。子が新しい版が health に出るのを最大 150 秒待ち、出なければ**手元に残っている前の版の .qpkg（確かめ直したもの）を入れ直し**、`last.json` へ `rc=90` を書く。前の版が無いとき（手で入れた版からの最初の更新）は戻せないまま入れる。
- **Linux（`install_mode()=="linux"`・git の checkout）**: 今の版より新しい Release のタグだけ（開発で main がすでに新しければ何もしない＝後戻りしない）。手順: `git fetch --tags --quiet origin` → `git checkout --detach v<版>` → `python -m pip install -e backend --no-deps --no-build-isolation --no-index` → `npm run build`（オフライン）→ メモリを書き切る → **切り離した `systemd-run --user`** の見張り（`proc.LINUX_WATCH_SCRIPT`）が `systemctl --user restart noesis.service` → health で版を確かめる → だめなら前の commit へ `git checkout --detach`・pip・build・再起動して `updates/linux-last.json` へ `rc=90`。外への取得は git fetch（origin）だけ。命令は `proc.run_allowed` の決まった形だけ（shell=True なし）。
  - 何もしない（要対応にしない。診断・画面のエキスパートに理由を出す）: `git status --porcelain` が空でない（手元に変更）・作業ブランチにいる（detach でない）・push していないコミットがある。**常駐の PC は、一度 `git checkout --detach v<今の版>` にすると自動更新の対象になる**。
  - 手では要る（保留にして要対応へ「手で …が要ります」）: `frontend/package-lock.json` が変わった（npm の取得が要る）・`backend/pyproject.toml` の dependencies が変わった。
  - npm・git は PATH から探す（systemd のサービスの PATH に無いと「npm が見つかりません」）。
- **失敗・戻し・保留**: 取得・署名の検査の失敗、入れたあとの起動を確かめられず戻したとき、インストーラーの失敗、見張りが戻したときは、その版を**保留**にする（`held`）。自動では入れ直さない。診断の要対応に 1 行（何が起きたか・前の版で動いていること）。もっと新しい版が出れば、それは新しい試み。手動で追いつけば保留は済んだものになる。
- **Linux の「更新する」（2026-12-24・0.2.36）**: 利用者「ボタンあるけど更新出来ない」。前は Linux ではボタンを出さず、手順だけを出していた。いまは自動更新と同じ `linux_update` を通す（暇・夜・試みた回数は見ない。お休みモード・同期の切り替え中・自動更新の途中は断る）。手順は、ボタンで入れられないとき（手元に変更・部品が変わった・失敗）だけ理由と一緒に出す。
- **同期との関係**: 相手から 3 時間（`PEER_STALE_HOURS`）届いていなければ、覚えている相手の版を当てにせず入れる（2 台とも正本になると同期が切れ、更新済みの相手を古い版だと思って待ち続けた・2026-12-24）。2 台が同時に入れ替わらないよう、写し（replica）が先・正本はあと。いまの `peer` は一方向（追う側＝写し）で、追う側は取り込み中なら待つ。正本が写しの版を知る道（同期の通信の版の番号）は R1（replication）側の仕事で、`sync_blocker()` が「写しが先に新しい版になるまで待つ・1 時間届かなければ入れる」を判定する形だけ用意した（版が分からない間は待たない）。
- **QNAP の読み書き**: 確認はメモリだけ・ETag で 304 なら軽い。状態ファイルは「試みた・保留・結果」の事が起きたときだけ書く。

## 署名
- 公開鍵（Ed25519・raw の base64）は `backend/noesis/release_key.py`。秘密鍵はリポジトリに入れない（Release を作る人の手元）。
- 署名の対象は manifest.json のバイト列。manifest は `{"name":"Noesis","version":"…","sha256":"…","size":…}`（キーを並べ替えた 1 行）。署名は raw 64 バイトの base64。
- 鍵を替えるとき: 新しい公開鍵を入れた版を**古い鍵で署名して**出し、次の版から新しい鍵で署名する（古い版は新しい鍵を知らないと検査できないため）。

## Release の作り方
```
# 1. 版を上げてコミット（backend/noesis/__init__.py・backend/pyproject.toml・frontend/package.json〔と package-lock.json〕・packaging/qpkg/qpkg.cfg）
# 2. ノート（日本語。更新の方法・前の版への戻し方・確かめていないこと）を ~/ に書く
./hub.sh release 0.1.2 --notes ~/notes-0.1.2.md              # 試験版は --prerelease、台本の確認だけは --dry-run
```
`./hub.sh release <版>` は、版の書き換えの確認（3 か所が指定の版と同じ・作業ツリーがきれい）→ `./hub.sh test` → build → qpkg → 署名 → `gh release create` を順に行う（途中で不合格なら止まる）。秘密鍵は環境変数 `NOESIS_SIGNING_KEY`（既定 `~/.keys/qnapnewshub-release.pem`）から**読むだけ**で、中身は出力しない。署名のあと、リポジトリの公開鍵で検証し、対でなければ失敗にする。`--target` は付けないので、Release の元になるコミットは push・マージ済みの既定ブランチ。

## 試験
- `backend/tests/test_autoupdate.py`: 暇の判定・保留・同じ版 1 回・Linux の手順（一時の git リポジトリ。pip・npm・systemd-run は偽物）・手元に変更・後戻りしない・インストーラー台本と見張り台本の戻し・同期の順番。
- `./hub.sh test`: `backend/tests/test_updater.py`（版の比較・試験版・署名の正誤・manifest の改ざん・sha256／大きさ／名前／版の不一致・https とホストの制限・リダイレクトの各段・大きさの上限・ETag・お休み中・Linux・管理者だけ・last.json・切り離した子の台本）。
- `./hub.sh e2e`: `frontend/e2e/update.spec.ts`（設定の更新の節・確認の画面・結果・ホームの知らせ・☰ の印・診断）。
- QTS の模擬: `./hub.sh qpkg && packaging/qpkg/test/run-sim.sh update`。0.1.0 相当の古い QPKG（`NOESIS_QPKG_VERSION=0.1.0` で版だけ書き換えて作る。`dist/sim-old/`）を入れ、試験用の一時の鍵で署名した模擬の Release から API 経由で更新する。署名の違う Release は入れないこと・新しい版で起き直すこと・データが残ることを確かめる。
  - 試験用の差し替え: `NOESIS_UPDATE_TEST_FEED`（Release の一覧 `releases.json` と取得物のディレクトリ）・`NOESIS_UPDATE_TEST_PUBKEY`（試験用の公開鍵）。**`NOESIS_INSTALL=qpkg-sim` のときだけ効き**、本番の `qpkg` では無視する。起動台本は `QNH_INSTALL`・`QNH_UPDATE_TEST_FEED`・`QNH_UPDATE_TEST_PUBKEY` で渡す。検査の中身（署名・sha256 など）は本番と同じ。

## 確かめていないこと
- 自動更新の実機（QNAP の実際の入れ替え中の health の待ち・常駐の PC の `systemd-run --user` からの再起動）。台本の確かめは模擬と一時のリポジトリまで。
- 同期の相手の版を見て正本が待つ道（R1 の replication が入ってから）。
- 本物の GitHub の Release からの取得（まだ Release が無い。確認は API の読み取りだけ試した）・QNAP 実機での入れ替え（QTS の App Center と同じ経路か）・実機での更新中の時間。
- `setsid` 相当は `start_new_session`（Python）で行う。QTS の busybox の挙動は模擬でしか見ていない。

- **新しい版を確かめる間隔（2026-12-14・利用者「今は開発だから 10 分ごと。時間はあとで変えれるように」）**: 設定 `check_minutes`（既定 **10 分**・5〜1440・設定 → 更新（エキスパート））。ループは毎回この値を読み直す（変えたら次の回から効く）。落ち着いたら 1440（1 日 1 回）でもよい。お休みモードの間は通信しない。
  GitHub の認証なし API は 1 時間 60 回まで（IP ごと）。10 分ごと × 2 台（QNAP と PC の写し）= 1 時間 12 回で収まる。ETag の 304 は枠を使わないので使い続ける。間隔を 5 分にしても 2 台で 24 回。
