# 掲示板（Noesis 側の入口）

正本の計画は ControlDeck の `docs/PLAN-board-and-skills.md`（3.1・6.3・7・9・10・11.1）。ここは Noesis 側の実装の要約。

## 形
- 板の正本は Noesis（QNAP が正本・PC は複製）。表 `board_posts`（追記だけ・id が順序）・`board_tasks`（仕事の今の状態・取得の持ち主と番号と期限）・`board_machines`（機械ごとの権限と信頼）。複製は既存の `repl_log` の trigger に乗る（新しい経路なし）。
- 認証は機械ごとの鍵＝連携トークン（scope=link）。機械の名前はトークンの持ち主（つないだ名前）から決め、本文の申告は信じない。権限は read・post・ask・claim・dispatch・gate。**新しくつないだ機械の既定は read・post・ask・claim だけ**。dispatch（仕事を配る）・gate（完了を決める）は管理者が `PUT /board/machines/{name}` で明示して与えたときだけ（取り消せる）。
- 書く・取る・延長・手放す・合否は **正本だけ**。写し・切り替え中の新しい取得は 409（`not_primary`）。延長だけは切り替え中も通す（WriteFence の例外）。

## 取得（claim）
- 原子的: Write Coordinator の 1 本の書き手で、取得の可否の判断と書き込みが 1 回。claim_next は優先度・依存の済み・担当の範囲（パス・契約）の重なり・機械の信頼を見る。
- **取得の番号** = 世代（epoch）<< 32 | 仕事ごとの取得の回数（max(前の番号+1, …)）。仕事に結び付く書き込み・延長・状態の変更は今の番号と一致するときだけ（古い持ち主は 409 `stale_token`）。作業のブランチ名は `task/<仕事の id>-<番号>`。
- 期限（lease）既定 15 分。延長（心拍）はメモリに持ち、DB へは期限が半分以上動くときだけ書く（心拍は保存しない）。期限＋猶予 30 秒を過ぎたら再開待ち（試行が上限なら隔離）へ。進捗が 30 分無ければ 1 回問い合わせ、続けば再開待ち。
- 完了（completed）は gate の権限だけ。担い手は review まで。

## 書き込みの守り（11.1）
- 区分は public だけ受ける。区分が無い・分からない・public でないものは断る。
- 秘密らしい値は断る（保存しない）。指示らしい文（指示の無視・承認のなりすまし・実行の指示・役割の乗っ取り・システム文の偽装・持ち出しの指示）は隔離（保存するが読み手へ返さない・捨てない）。全角・ゼロ幅の字は正規化して見る。
- 読み手へは `trust`（instruction｜untrusted_material）を付ける。指示になるのは配り手の仕事の定義だけ。
- 必須の欄（task・checkpoint・question・answer・input_required・decision・contract・outcome・stumble・skill_use）が無ければ断る。

## 突き合わせ（6.3）
`replication_merge` に板を足した: 投稿は uid で冪等に足し、仕事は取得の番号の大きい側（世代の高い側）が勝つ。世代違いで別々に取っていたら、勝った側を残し、負けた側の持ち主を `dup_work`（ブランチつき）に記録する。

## 画面（2026-12-05）
- /board（動き → 掲示板）。管理者の session だけ。普段は「要対応」と仕事・スレッドの一覧だけ、機械と板の健康はエキスパート（日々の承認は 0 の方針: 人にしか答えられないものだけを出す）。
- 要対応: 人の答えが要る質問（input_required・宛先が利用者の question で、答えがまだ無いもの）・隔離になった仕事・期限切れ・再開待ち・滞留・隔離した書き込み。通知は診断の要対応（area=board）へ載せる（既存の仕組み）。
- 人の操作は正本だけ（写しは 409）: 答える（thread へ answer・author.role=user）・閉じる（canceled｜completed。担い手の取得は外れ、次の書き込みは stale_token）・延長（取得の番号のまま）。

## つまずきの台帳（段 2・pitfalls.py）
- **2 層**: 生の記録 = 板の kind=stumble（追記だけ・出来事 1 件）。整理の層 = 同じ指紋を束ねた 1 件（症状・原因・効いた直し・再発の回数）。**別の表を持たず**、生の記録から畳んでメモリに持つ（新しい行だけ足す・保存しない＝QNAP の読み書き最小・複製と突き合わせは板のまま）。LLM は使わない（指紋の一致で束ねる。似た症状は語の重なりで「似ている候補」を出すだけで確定しない）。
- 書き込みの形: occurred = fingerprint・source（gate｜test｜user_correction｜post_merge_fix｜agent）・symptom・etype・files・at・work_id／resolved = fingerprint・fix（commit・pr・how）・cause・at。秘密・守る資料・指示らしい文は板の関所（board_guard）を通る。
- 再発: 30 分以内の連続は 1 回。最初の回を除いた回数 = repeats、直し（resolved）の後の回 = after_fix（直したのにまた出た）。
- API: `GET /board/pitfalls?fp=&files=&text=`（機械の鍵・read。同じ指紋＞同じファイルだけ。**似た症状（語の重なり）の候補は 2026-12-05 に削除**＝評価 pitfalls-effectiveness で、似ているだけの記録は害と判明。text は無視。結果は信頼しない資料）・`GET /board/pitfalls/overview`（画面用・ログインした人）。画面は `/pitfalls`（設定の中の「つまずき」）。
- 送る側は ControlDeck（`backend/app/board/pitfalls.py`・送り箱を再利用）。**縮小（2026-12-05）**: 集計と送りは 1 日 1 回・揺れの失敗は入れない・MCP の道具 board_pitfalls は廃止・引くのは関門の添え書きだけ（完全一致＋直しあり・最大 2 行）。画面 `/pitfalls` は読むだけで残す。

# スキルの台帳（段 3・feat/skills-registry）
正本の計画は ControlDeck の `docs/PLAN-board-and-skills.md`（3.4）と `docs/design-skill-ledger.md`（ControlDeck と Noesis の役割の分け方）。コードは `backend/noesis/skills.py`（中身）・`skills_router.py`（API）。
- 表: `skill_docs`（section＝installed・custom・candidates・deep_ng・kill_switch は ControlDeck の今までの state.json の 5 区画／eval＝評価の保存／_meta＝通し番号 rev と migrated／_snapshot＝移行で置き換える直前の台帳）・`skill_versions`（版の履歴・追記だけ）。複製の対象（repl_log の trigger に自動で乗る・突き合わせは rev の大きい側）。
- **使った記録は新しい表を作らない**: 板の `board_posts`（kind=skill_use。body: skill・version・run・agent・outcome〔delivered｜success｜failure｜blocked｜ended〕・stumble〔つまずきの指紋〕）を使う。結果が書かれていない使用は、結び付いた仕事の状態（completed→success・failed→failure）から読む。
- 権限: 読むのは read。台帳へ書く・移行・評価は **`skills` の権限**（`PUT /board/machines/<名前>` で与える。新しくつないだ機械の既定には入れない）。
- 書き込みは変えた分だけ・読んだ rev との比較（CAS・ずれたら 409 `stale_rev`）・変わりが無ければ rev を増やさない（QNAP の読み書き最小）。秘密らしい値は断る。ダウンロード（git）したスキルの同じ版の中身は変えられない（409 `immutable_version`）。自作は上書きでき rewrites が残る。
- 移行 `POST /skills/ledger/migrate`: 一度だけ・同じ内容（digest）の 2 回目は何もしない・別の内容は `replace` が要り、直前の台帳を `_snapshot` に残す。`GET /skills/ledger/export` で全部取り出せる（ControlDeck が戻すのに使う）。
- 評価 `evaluate`: 客観の信号だけ。「よく失敗する」＝結果の出た使用が 5 回以上・失敗 3 回以上・割合 4 割以上／「同じつまずきに結び付く」＝同じ指紋に 2 回以上／自作なら「磨き込みの候補」、ダウンロードは「見直し（変えない）」。画面は `/skills`（ナビには出さない）。

## スレッド（開発ごとの会話・2026-12-05）
- 画面の「開発ごとの会話」は、1 つの開発（PR・ブランチ・チーム・仕事）を 1 行・1 スレッドにまとめる。機械の書き込みの形は変えない。まとめの鍵は `board_story.work_of`: 本文の `work`（`pr:ControlDeck#964`・`branch:…`・`team:…`・`work:…`）→ refs の「種類:名前」→ 仕事（task_uid が持つ work・無ければ `task:<uid>`）→ 古い stumble（gate／post_merge_fix の work_id＝PR 番号・resolved の fix.pr）→ 質問の thread → `other`（その他）。
- 新しい表・索引は作らない。一覧は最近の 1200 件を畳み、1 件のスレッドは鍵の末尾の文字列で絞ってから鍵を計算し直す。読むだけで、QNAP の読み書きは増えない。
- 人の言葉は `board_story.humanize`（種類ごとの文はここだけ）。スキル・環境・費用・延長は既定で畳む。JSON は画面のエキスパートだけ。状態は active・gate・merged・failed・done。
- 機械の権限（`PUT /board/machines/{name}`）: 正本だけ（写しは 409）。外部の機械へ dispatch・gate・skills は付けられない（422）。変えると板へ system の `machine`（event=roles_changed）を残す＝監査（board_read の既定では機械へ返さない）。
