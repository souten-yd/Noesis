# Knowledge Atlas（図書の体系）— Noesis 側（波 1）

計画の正本は ControlDeck 側の `docs/PLAN-knowledge-atlas.md`（§1.3・§3.3・§4・§10）。ここには Noesis が持つ部分の実装と使い方だけを書く。

## 何があるか
- **分野 `books`**（knowledge shard。公開・index_only が既定）。容量の上限 `limits`（db_mb・artifacts_mb）と最後に測った大きさ `usage` を `shards.json` に持つ（`knowledge/quota.py`・`GET /knowledge/shards?detail=true` の quota）。
- **connector `ndl_catalog`（P0・月 1 回）**: NDL オープンデータセットの書誌 TSV（`dataset_YYYYMM_t_internet_NN.zip`）から、対象の NDC（既定 4・5 類）・権利区分・公開範囲の図書を、`ndl:<PID>` の「書誌だけ」の文書で入れる。保護期間満了は全文を持てる（store_fulltext）、許諾・裁定は書誌だけ。取り込み済み（P1 以上）の文書は書誌で上書きしない。
  ファイル名は設定の月（例 202602）と NN を 01 から 404 まで進める。取り終えたら次の月の 01 を 1 回だけ探す（Range の GET）。
- **connector `ndl_text`（P1・毎晩）**: 優先度（`atlas_priority`）の高い本から、`layouttext/{PID}`（無ければ `fulltext/{PID}`）を取り、生の ZIP を `data_dir/artifacts/ndl/<PID>/` へ保存、コマごとの本文・目次・OCR の質（CONF の平均・〓 の率）を文書へ入れて stage を P1 にする。403 は「全文なし」と記録して再試行しない。
  礼儀: 直列・3 秒以上・1 日 300 冊（`daily_items`）。429/5xx は指数で待ち（次の実行へ回す）、3 回続いたらその日は止める。User-Agent は `Noesis-fetcher/<版>`（連絡先なし）。
- **汎用の続き（cursor）**: `connectors.Ctx.cursor()`・`save_cursor(**kv)`・`more`・`wait_s`。位置は `state[cid]["cursor"]` に持ち、`more` のとき `resume_minutes`（と待ち）のあとに続きを走らせる（interval を待たない）。既存の connector の自前の持ち方（arxiv_api の last_* など）には触れない。
- **体系の表**（news DB・repl_log の対象）: `taxonomy`（分野 12・NDC の記号の範囲で定義）・`doc_classes`・`knowledge_mentions`。計画の 3 表に、需要の置き場として `knowledge_demand` を足した。`jobs.target` 列（atlas の仕事の対象）も足した（古い DB へは起動時に足す）。
- **仕事 `atlas.p2`〜`atlas.p5`**: 対象は `doc:books:<ident>`。段の条件（P1→p2・P2→p3・P3→p4〔〓 の率が高い本〕・P3/P4→p5〔概念に結ばれた本〕）に合う本へ、優先度の高い順に claim のときに作る。kinds を指定しない claim には出さない。段を進めるのは結果を書き戻した PC（文書の meta.stage を POST /knowledge/documents で更新）。
- **API（連携の鍵だけ）**: 上の `atlas_router.py` の docstring を参照。
- **優先度** `score = w.field × 分野の重み + w.demand × 需要 + w.links × つながり + w.quality × 質`。重みは `ndl_text` の設定（`weights`・`field_weights`）。pin は需要に 1000 を足す。

## 運用の注意
- 試験はネットへ出ない（fixtures と模擬）。NDL へ実際に出すのは動作確認の最小限だけ。
- 継続利用の連絡（NDL の案内）は利用者が出し、設定 contact_registered を入れる。
- 原本の置き場は取り直せるキャッシュ。上限を超えると LRU（ページの画像が先・ZIP は後）で消える。
- 分野 `books` の DB が上限に達すると、両 connector は取らずに止まり、理由を connector の最後の結果に出す。

## 追加（司令塔の指示 2026-12-11）
- **読む順**: layouttext の ORDER は信じない（実データのコマ 20 で ORDER 0 が下の式・ORDER 5 が上の行だった）。`conn_ndl.reading_order(lines, W, H)` の 1 つで決める: 見開き（W > H）は中心の X で左右に分け、縦書き（行の高さ > 幅×2 が過半）は右のページから X の大きい順、横書きは左のページから Y → X の順。本文・目次・チャンク・ページの原文の API は全部これを通る。ORDER は行の `order`（チャンクの locator.orders・原文の API）に残すだけ。
- **本の meta**: `text_status`（queued・fetching・ok・no_fulltext・rights_biblio_only・failed。none は使わない）・`error`（{code, reason, at, tries}）・`koma_count`・`priority`（P1 の取得時の点。列の位置は API が live で計算）。fetching は書き込まない（取得中は connector の state）。
- **API**: `GET /atlas/status`・`/atlas/suggest`・`/atlas/concepts/{id}/books`・`/atlas/books/{pid}/concepts`、`POST`/`DELETE /atlas/books/{pid}/priority`、`GET /knowledge/books/{pid}/page/{koma}/text`、ページの画像に `?w=`（64〜2400。幅ごとに別の物）・`?cached_only=1`（無ければ 204）・取得中 202（Retry-After）。エキスパート用（jobs・quality・rebuild・review）は波 3。
- **分野は 2 段**: 12 分野 → 小分野 80（`taxonomy.parent_id`。コードは `親.小分野`）。books・分野の概念・taxonomy が小分野を受ける。
- **設定**（`ndl_text`）: `fields[]`（小分野も可）・`depth`（P1・P3・P4）・`field_weights`・`daily_books`・`delay_sec`（3 秒以上）・`image_cache_gb`（原本の置き場の上限の正）・`contact_registered`（NDL へ継続利用の連絡〔利用者登録〕を済ませた。**既定は偽**・利用者ごとの connectors.json に入る）。`ndl_catalog` にも `fields[]`。**偽のうちは全文の取得が累計 1,000 冊で自動で止まる**（状態 need_contact・理由 contact_not_registered。800 冊からは知らせだけ）。真なら止めない。礼儀（直列・3 秒・1 日の予算・429/5xx の待ち）は常に同じ。connector の一覧の応答に `progress`（段の冊数と残りの見込みの日数）。
- **正規化**: `ja_normalize.normalize()`（NFKC・`data/kyuji_shinji.json` の新旧字体の表・CJK の間の空白の除去）を、FTS の索引・問い合わせ・ページの原文の `text_norm` が通る。JSON は見本の小さな表で、後で ControlDeck と同じ表に差し替える。FTS の版を bi2 に上げた（開くとき 1 回だけ索引を作り直す）。

## 選別（P1.5）・鍵の範囲（計画 §11・2026-12-11）
- **選別**: jobs の種類 `atlas.triage`（P1 で判定の無い本にだけ出る。入力に書誌・目次・冒頭 6,000 字）。結果は `POST /atlas/books/{pid}/triage`（verdict = include・hold・exclude・reason・summary・kinds・fields・model・version）で `meta.triage` に保存し、`text_status` を ok・hold・excluded にする（本文・チャンクはそのまま）。**`atlas.p2` は判定が include の本（と pin した本）にだけ出る**（p3 以降は P2 以上＝通った本）。
- **規則の前段**: `atlas.TRIAGE_RULES`（種類の表: 写真帖・沿革・名簿・記念・5xx.9 の事業誌）に当たる本は、P1 の書き込みのとき `basis="rule"`・hold にする（LLM の判定を省くのは include と決まる明らかなものだけ。いまは規則で include にはしない）。
- **上書き**: `POST /atlas/books/{pid}/include`（取り込むに変える。basis=manual）。`priority` の pin は hold・exclude を越えて include に戻す（basis=pin）。manual・pin の判定は LLM の書き戻しで上書きしない。選別・上書きは P1 の本だけ（埋め込みのある本は 409）。
- **鍵の範囲**: `knowledge_mentions` に `sensitivity`・`ai_use`（書き戻しのとき元の文書から引き継ぐ。新しく作る概念の物も同じ区分）・`quote_modern`（任意）。読み出しの API（体系・分野の概念・概念の札・概念の本・本の概念・提案）は、既定は公開だけ。金庫の文書から来た根拠は件数にも入れず、金庫の物は 404。`include_vault=true` は vault を許した連携の鍵だけ（無ければ 403）。`knowledge_mentions` は同期の区分つきの表に入れた。
- `/atlas/status`・`progress` に `triage`（include・hold・exclude・undecided）。

## 知識の項目の状態と根拠（計画 §12）— 新しい表は作らず claims・evidences を広げた
- **claims** に status（confirmed・unverified・outdated・disputed・wrong）・rank・as_of・valid_from・valid_to・superseded_by・reason・confidence・evidence_count・independent_book_count・checks を足した（古い DB へは起動時に足し、既存の行は unverified・normal）。区分（sensitivity・ai_use）は元から持つ列を使い、元の文書から引き継ぐ。
- **evidences** に kind（quote・other_book・wiki・standard）・stance（support・contradict）・ref・quote_modern。tier は A（引用の照合）の結果として従来どおり。
- `POST /atlas/claims`（冪等・版つき。quote が原文に無い行は断る。新しい項目は unverified。本は news DB の documents に ident `ndl:<PID>` で 1 行作って結ぶ）。`POST /atlas/claims/{id}/status`（reason の符号と decided_by＝rule・verify・human は必須。履歴は checks に消さずに足す。human の判断は規則・検証で上書きしない）。
- **運用の口（2026-12-12）**: `POST /atlas/claims/status-bulk`（1 冊の項目を、今の状態 from_status・今の理由 from_reason で選んでまとめて変える。本は pid か ident。claims.document_id → documents.ident の表で結ぶので概念ごとの上限に左右されない。履歴は 1 件ずつ・human は上書きせず skipped_human に数える・dry_run は書かない・1 回 5,000 件まで、超えたら has_more で続けて呼ぶ）。`POST /atlas/books/{pid}/redo`（from=p2。分割の版が上がった本を作り直す: 段を P1 へ・選別 meta.triage と分類・需要・概念・本文は残す／機械の項目とその根拠・pending の言及・古いチャンクの埋め込みは消す／人の判断が付いた項目（状態の履歴に by=human）・確認済み・却下済みの言及は残す／atlas.p2 の仕事を作る。同じ入力の版の仕事が既にあれば作らない）。`jobs.claim` は atlas の仕事を後の段から（p5 > p4 > p3 > p2 > triage、同じ段は id 順）貸す。atlas 以外は id 順のまま。
  - 落とし穴: redo で残した人の言及は chunk_ord が古い分割の番号のまま（新しい分割で別の箇所を指しうる。quote は原文なので照合し直せる）。分割の版を上げた本は、redo のあと P2 を返すまで埋め込みが無い（検索は語で引ける）。
- 確かさ（confidence）は規則で合成（引用の一致 0.5・独立の本ごとに +0.15〔最大 +0.3〕・反対の根拠ごとに −0.25・〓 の率で減点）。独立の本は、同じ著者・出版社を 1 つに数える。
- 概念の札は `claims`（状態 → as_of の新しい順 → 根拠の数）・`hidden_claims`（隠した件数）を返す。**wrong は既定で返さず**、`include_hidden=1` のときだけ理由・決めた者つきで返す。定義は項目（kind=definition）から出し、無いあいだは mentions の引用。区分は鍵の範囲で絞る。

## 重点の分野（計画 §15・工学系を厚くする）
- 小分野に重点の 9 つ（`atlas.FOCUS_FIELDS`）: ソフトウェア（007・548）・数学（41）・電気電子（54）・電磁気（427・541）・熱（426・533）・流体（423.8・534）・空力（538）・力学（423・501.3・531。機械力学・材料力学を含む）・構造（501.34・511・524）。小分野は計 84。
- **1 つの記号が複数の小分野・親にまたがってよい**（`fields_of` が小分野ごとに前方一致を独立に見て、本の分類（doc_classes）に複数の行が付く作りのため。例: 541 は電磁気・電気電子・電気回路、423 は物理の力学と機械の力学）。親をまたぐ重点の小分野（電磁気 541・熱 533・流体 423.8・構造 501.34）に当たる本は、両方の親にも入る。
- `ndl_text` の既定: `field_weights` は重点の 9 つが 3.0（指定の無い分野は 1.0）、`fields` は重点の 9 つとその親。**親と小分野を一緒に選んだら選んだ小分野だけを見る**（`atlas.matches_fields`）。重点の外の本は P0（書誌）にとどまり、利用者が `fields` に足したときだけ P1 へ進む（重点より後）。書誌（`ndl_catalog`）の `fields` は既定で空（重点の外も書誌は取る）。

## 概念の辞書（計画 §14・Wikipedia のダンプ由来・2026-12-11）
- 入口は連携の鍵だけの `POST /atlas/concepts/bulk`（500 件まで・冪等）と `GET /atlas/concepts/lookup?name=`。概念は既存の entities（type=concept）・別名は entity_aliases に入れ、新しい表は `concept_dict`（QID・英語版の題・冒頭の定義・出典の URL・as_of・ライセンス・分野の候補。entities と 1 対 1）だけ。
- 結び方は QID → 正規化した題（entities.key）→ 名寄せの記録の順。既存の物があれば結ぶ（other は concept にする）。同じ題で QID が違う行は結ばず理由つきで飛ばす。新しい概念は公開・AI 可、既存の機密は緩めない。CC BY-SA 4.0 の行だけ受ける。
- 引きは旧字体を `ja_normalize` で新字体へ寄せて、題の鍵と別名（そのまま・寄せた形）に当てる。概念の札（`/atlas/concepts/{id}`）に `wiki`（出典つき）が付く。公開の概念だけ。
- 作る側は ControlDeck の `./deck.sh wiki-concepts build|stats|push`（`backend/app/knowledge/wiki_dump.py`）。

## 国会図書館のデータの取り除き（2026-12-12・`source_purge.py`）
利用者の決定: 国会図書館の本は古すぎるので、知識の構築と取得をやめ、データは消してよい。1 件ずつの削除（`DELETE /knowledge/documents/…`）を約 2.9 万冊に繰り返すと QNAP に書き込みが集中するため、**小分け・冪等・書き手経由**のまとめ削除を足した。
- **口**: `POST /connectors/ndl/purge`（`{dry_run}`。dry_run=true は数えるだけ・false は `confirm:"ndl"` が要り、裏のスレッドで実行して状態を返す）・`GET /connectors/ndl/purge`（進み具合・完了の印・役割）。管理者だけ（連携の鍵は 403）。写しでは 409。
- **画面**: 取得先の管理 → 国会図書館の 2 枚のカードの詳細「この取得先のデータを消す」。見積り → 名前（国会図書館）の入力 → 消す → 段ごとの進み具合。
- **消すもの**: 分野 books の `ndl:` の文書（索引・本文・チャンク・埋め込み・墓標）・原本の置き場・news DB の documents（`ndl:`）と claims・evidences・NDL だけを根拠にする relationships・knowledge_mentions・doc_classes・knowledge_demand（pin）・jobs（target `doc:books:ndl:`）・NDL だけに結ばれた概念。connector `ndl_catalog`・`ndl_text` は切にし、設定・state（cursor・使用量・履歴・予算の止め）を既定へ。
- **残すもの**: books の `ndl:` 以外の文書・taxonomy（分野の定義）・concept_dict の概念・ニュース／NDL 以外の claims・言及・関係・ウォッチ・メモと結ぶ概念（type=concept 以外は消さない）・connector のコード。
- **概念の判定**: NDL の行を無いものとして数え、なお concept_dict・article_entities・NDL 以外の claims／言及／関係（NDL だけを根拠にする関係は数えない）・watch_items・entity_notes・mention_candidates のどれにも結ばれない type=concept だけ消す。DB の中身だけで決まるので、止まって再開しても dry_run と一致する。
- **小分け・冪等**: news DB・jobs・原本は 500、分野の文書は 200 ずつ、1 回ごとに `writer.run` を通し、間に 0.2 秒空ける（他の書き込みが入る）。news DB の小分けごとに WAL が大きければ checkpoint。消す対象はいつも「いま残っている物」の問い合わせで選ぶので、止まっても同じ呼び方で続きから消せる。状態は `news/purge-state.json`（実行中のまま止まっていれば interrupted）。
- **写しへの反映**: news DB の削除は repl_log の墓標、分野 books は change_log の墓標で届く。加えて完了の印（news_meta の `purge:ndl`）が同期で届き、写しは peer の同期の最後（step `purge`）で**手元だけ**（分野の文書・原本・jobs・docmap）を 1 度だけ消す。写しは news DB の表を自分では消さない（遅れていると正本の更新が戻して食い違うため）。写しの手元の削除は正本へ戻らない。
- **しないこと**: VACUUM・FTS の最適化は自動でしない（消した空きはファイル内に残る）。縮めたいときは止めた状態で別に行う。取り除いた後も、ControlDeck 側から古い atlas の結果が書き戻されれば `ndl:` の文書が再び入りうる（入口では止めていない）。
