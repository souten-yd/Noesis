# 測定の記録（Cond 2.0・Measurement）の計画と詳細設計（2026-11-26）

利用者「抽出機能の超強化とブラッシュアップ」。提示された改善案（Cond 2.0・Measurement Intelligence）を、main の実装と照らして確かめ、計画と詳細設計にまとめた。
目的は **数値・測定の対象・指標・条件・測り方・原文の根拠を、正しく結び付けたまま持つ** こと。条件を「たくさん付ける」ことではなく、**数値と条件の対応を正しく保つ** ことを成功の基準にする。
条件が記事に書かれていなければ「不明」が正解。付与率は目標にしない。

関連: ARCHITECTURE 12.1（条件つきの数値）・DESIGN 26（ウォッチと比較）・DESIGN 26.3（数値パス）・PLAN の v0.9 の行。

---

## 0. 今の実装の確かめ（main・2026-11-26。**2026-12-13 の現況は表の下**）

**2026-12-13 の現況（feat/measure-connect）**: P1・P2 は main で既に直っている（`apply_numeric` の重複の鍵に条件が入っている・`_field_match` は正規化後の完全一致）。P3 は「最初の 1 つ」から「候補が 1 つに決まる欄だけ」に変わっている（bench の条件の力は評価 `2026-12-13-測定の取り出しの比較.md` の C 行: 条件 R 0.005〜0.031・安全側）。P4・P5・P6・P7・P9 は流れの出力（numeric＋bench）に残る（評価の B 行: R 0.13〜0.18・指標の語彙は tok/s だけ・7 欄）。**measure_extract（規則）は同じ正解で P・R・条件・指標のどれも numeric＋bench に勝ち（最終用 P 0.821・R 0.939・条件 P 0.941）、流れへつないだ（§6.2）。** 下の表は 2026-11-26 時点の記述（歴史）。


| # | 問題 | 場所 | 確かめた内容 | 起きる誤り |
|---|---|---|---|---|
| P1 | 数値だけの一致で統合 | `numeric.py::apply_numeric` | 同じ記事の既存の主張と `numbers_in(value)` が同じなら、その主張に条件を足す | 同じ記事の「RTX 4090 で 60 tok/s」と「R9700 で 60 tok/s」が 1 つの主張になり、条件が混ざる |
| P2 | 条件の比較が部分一致 | `bench.py::_field_match` | `w == h or w in h or h in w` | 「RTX 4070」と「RTX 4070 Ti」、「Q4」と「Q4_K_M」が一致扱い |
| P3 | 規則は最初の 1 つだけ | `bench.py::parse_cond` | 欄ごとに `pat.search` の最初の一致 | 複数の GPU・量子化を並べた記事で、全部の数値に最初の GPU が付く |
| P4 | 条件の検査が候補の文全体 | `numeric.py::check_item` → `bench.clean_cond(…, source)` | 条件の値が「渡した文のどこか」にあれば通る | 別の行・別の測定の条件が、この数値の条件として確定する |
| P5 | 指標の区別が無い | `bench.COND_KEYS`（6 欄） | prefill・decode・並列の合計・単一ユーザーの区別が無い | 420 tok/s（prefill）と 60 tok/s（decode）が同じ組に並ぶ |
| P6 | 欄が少ない | 同上 | model・quant・hw・engine・ctx・version だけ | backend（ROCm/CUDA/Vulkan）・並列数・バッチ・オフロード・MTP などが落ちる |
| P7 | 候補の上限が固定 | `numeric.py` `MAX_WINDOWS=5`・`MAX_CHARS=1800` | 表の多いベンチマーク記事は途中で切れる | 取りこぼし |
| P8 | 表の行と列を持たない | `numeric.py::split_units` | 表の行を 1 文として扱う。列の見出しと結ばない | 「列の見出し＝条件」の表で条件が付かない |
| P9 | 条件の衝突を黙って上書き | `numeric.merge_cond` | 規則が先・LLM は検査が通れば優先 | 食い違いが記録に残らない |

既存の実測（PR #38・#39）: 条件つき比較の問い（12 問）の R@10 は 0.316 → 0.437。値のある主張のうち規則で条件が拾えたのは 4.3%（評価 DB 3,315 記事）。**問いが 12 問と少なく、正解も道具と同じ主張から作ったので、これ以上の判断には使えない**（C6 で作り直す）。

---

## 1. 参考にするリポジトリと採否

採否は「コードを取り込むか（依存）」と「設計を取り入れるか」を分けて決める。QNAP（TS-253be 級の CPU・RAM 少）で動くことが前提なので、**依存は原則足さない**。ライセンスは採用の前に原典で確かめ直す（下の表は公開資料からの確認）。

| リポジトリ | ライセンス | 取り入れる設計 | 依存として入れるか | 理由 |
|---|---|---|---|---|
| google/langextract | Apache-2.0 | **取り出した値ごとに原文の文字位置（span）を持ち、原文に揃える（完全一致 → 近い一致）**。長文の分割・複数回の取り出し | 入れない（設計だけ） | LLM の呼び出し口が別に要り、ハブの割り当て（quota）・ゲートウェイの仕組みと二重になる。揃え（alignment）は自前で小さく書ける |
| harperco/MeasEval | データは要確認 | **数量（Quantity）・測る物（MeasuredEntity）・測る性質（MeasuredProperty）・修飾（Qualifier）を別の注釈にして関係で結ぶ**データモデルと評価の仕方 | 入れない | 科学論文の英語のデータ。設計と評価の考え方を使う |
| ggml-org/llama.cpp（llama-bench） | MIT | **LLM 性能の条件の標準の欄**（model・size・params・backend・ngl・threads・n_batch・n_ubatch・type_k/v・fa・pp/tg の別・n_prompt/n_gen・avg/stddev） | 入れない | JSON・CSV・Markdown の出力の形を読む専用の取り込み（C4）を書く |
| vllm-project/vllm（benchmarks） | Apache-2.0 | **TTFT・TPOT・ITL・同時実行数・全体のスループットと 1 本の速さの区別** | 入れない | 指標の定義（metric_id）に使う |
| docling-project/docling | MIT | PDF・HTML・Office の構造（見出し・読む順・表のセル） | 今は入れない（ControlDeck 側の候補） | 重い（モデルを使う）。QNAP では動かさない。ControlDeck の W4 で評価 |
| hgrecco/pint | BSD-3 | **次元つきの単位の変換**（ms↔s・W↔kW・MHz↔GHz）と、次元の違う量を比べない | 今は入れない（評価して決める） | 純 Python だが辞書が大きい。必要な単位は限られるので、まず自前の小さな単位表（次元と倍率）。不足が見えたら入れる |
| microsoft/table-transformer | MIT | 画像・PDF の表のセル・行・列・見出しの認識 | 入れない（ControlDeck 側の候補） | GPU 向けのモデル。画像の表が必要になったときだけ |
| paperswithcode/axcell | Apache-2.0 | 論文の表から「モデル・データセット・指標・値」を結ぶ設計 | 入れない | 設計の参考（AxCell 自体の F1 は高くない） |
| mlcommons/inference | Apache-2.0 | **試験の場面（single stream・server・offline）・機材の構成・再現性の持ち方** | 入れない | 「測り方（scenario）」の欄の定義に使う |

---

## 2. データモデル（Measurement）

### 2.1 考え方
- **数値を中心にした 1 件の測定の記録** を独立した表に持つ。主張（claims）は「記事が述べた文」、測定（measurements）は「その中の 1 つの数値と、その条件と根拠」。
- 条件は **疎**（書かれている欄だけ）。書かれていない欄は行を作らない＝不明。推測で埋めない。
- **共通の測定の形** と **分野ごとの条件の定義**（LLM 性能・価格・電子部品の仕様・論文の測定値・株価や暗号資産など）を分ける。分野は定義の表を足すだけで増やせる。
- 既存の `claims.cond` と `/metrics/compare` は残す（互換）。測定の記録から `claims.cond` を作り直せる形にし、古い API の答えの形は変えない。

### 2.2 表（加算だけの移行。既存の表は消さない・書き換えない）

```
measurements
  id                 主キー
  doc_id             根拠の文書（news_items / documents）
  doc_hash           取り出したときの本文の hash（本文が変われば span は無効）
  claim_id           結び付く主張（あれば。互換のため）
  entity_id          測る物（Things。名寄せ済み）
  subject_text       原文の表記
  metric_id          指標の定義の id（2.4）
  metric_text        原文の表記（「生成速度」「tg128」など）
  value              数値（REAL）。範囲なら value_min・value_max も
  value_min, value_max
  value_text         原文の表記（「約 60」「60〜65」）
  unit               正規化した単位（2.5）
  unit_text          原文の表記
  stat               single・mean・median・max・min・p50・p95・p99・stddev・approx（約・about の付いた値）・unknown
  method             measured（実測）・estimated（推定）・claimed（公称・メーカーの値）・unknown
  scenario           single_user・concurrent・offline・server・unknown（LLM 性能など。分野により null）
  measured_at        測った時期（書かれていれば）。無ければ null（記事の日付で代用しない）
  stated_at          記事の公開日
  sensitivity        区分（既存の scopes と同じ）
  span_start, span_end   本文の中の数値の位置（文字）
  block_id           表のセル・段落の識別（2.6）
  extractor          rule・table・json・llm と版（例 "llm:num2"・"table:t1"）
  confidence         exact（原文と完全に揃う）・aligned（近い一致）・none
  status             active・superseded（取り出し直しで置き換わった）・conflict
  fingerprint        重複の判定の鍵（2.7）
  created_at

measurement_conds          条件（疎）。1 測定に 0〜多
  measurement_id
  key                条件の欄（2.3。分野の定義にある key だけ）
  value_text         原文の表記
  value_norm         正規化した値（2.5 の名寄せ・数値の正規化）
  scope              explicit（同じ文・同じ表の行）・table_header（列や行の見出し）・shared（節・表題・脚注の共通の設定）・inferred（LLM が結んだ。原文の位置は必須）・legacy（下の移行分だけ）
  span_start, span_end   条件の原文の位置（必須。位置の無い条件は保存しない）
  extractor, confidence
  索引: (key, value_norm)・(measurement_id)

  **移行した古い条件の例外（C2・2026-11-28）**: `./hub.sh measure-migrate` が `claims.cond` から
  写した行は `scope=legacy`・`confidence=none`・`span_start=span_end=null`（`claims.cond` に原文の
  位置が無いため。位置の無い条件を新規の規則で作ることはしない）。測定本体も
  `extractor=legacy:claims`・`confidence=none`・`span=null`・`doc_hash=""`。
  これらの条件は**比較の確定には使わず**、C3 の揃え・C6b の取り出し直しで原文に揃えるまで
  「不明」として扱う（C2 では `/metrics/compare` は `claims` を読むまま）。

measurement_conflicts      黙って上書きしないための記録
  measurement_id, key, value_a, value_b, extractor_a, extractor_b, created_at

measure_domains            分野の定義（コードの中の辞書でもよい。表にするのは利用者が足すとき）
  domain（llm_perf・price・hw_spec・paper・finance …）, keys（欄と型）, metrics（指標の一覧）
```

### 2.3 分野ごとの条件（最初は llm_perf と price）

**llm_perf**（llama-bench・vLLM・MLPerf の欄に合わせる）

| key | 型 | 例 | 正規化 |
|---|---|---|---|
| model | 名前 | Qwen3.6-35B-A3B | Things の名寄せ（entity_id）＋表記 |
| model_params | 数＋単位 | 35B・A3B | 総パラメータ・有効パラメータを分ける |
| quant | 語 | Q4_K_M・IQ4_XS・FP8・AWQ・GPTQ-int4 | **語の辞書で完全一致**（Q4_K_M と Q4_K_S は別）。Unsloth の UD- は接頭辞として別の欄 `quant_variant` |
| hw | 名前 | R9700・RTX 4070 Ti Super | **機材の辞書で完全一致**（RTX 4070・4070 Ti・4070 Ti Super・4070 Super は別。別名は明示の辞書だけ） |
| hw_count | 整数 | 2 | |
| vram | 数＋単位 | 32GB | GB に揃える |
| cpu, cpu_threads | 名前・整数 | | |
| ram, mem_bw | 数＋単位 | | |
| engine | 語 | llama.cpp・vLLM・SGLang・Ollama・LM Studio・Strata・Radiance | 辞書 |
| backend | 語 | ROCm・CUDA・Vulkan・Metal・SYCL・CPU | 辞書 |
| engine_version | 語 | b12720・0.8.3 | |
| prompt_tokens, gen_tokens, ctx | 整数 | pp512・tg128・128K | K=1024 ではなく 1000 か原文に合わせる（原文の表記を value_text に残す） |
| concurrency, batch, ubatch | 整数 | 4 並列 | |
| offload | 語・整数 | ngl 99・CPU オフロード・SSD | |
| speculative | 語 | MTP・draft・EAGLE | |
| flash_attn, kv_type | 真偽・語 | fa=1・q8_0 | |
| power, power_limit | 数＋単位 | 300W | |

**price**: currency・region・edition（容量・色）・channel（店・セール）・tax（税込・税抜）・period（セール期間）。
価格の数値に「その製品の仕様」（チップ名など）は **条件として付けない**（仕様は物の属性。2026-11-26 の数値パスの実測で「iPad の価格に hw: A16」が付いた誤り）。

### 2.4 指標の定義（metric_id）

| metric_id | 意味 | 原文の手がかり（規則） |
|---|---|---|
| llm.decode_tps | 1 本の生成の速さ | tg128・generation・decode・生成速度・eval rate |
| llm.prefill_tps | 入力の読み込みの速さ | pp512・prompt processing・prefill・前処理 |
| llm.throughput_total_tps | 並列の合計の速さ | aggregate・total throughput・合計・N 並列で |
| llm.ttft_ms | 最初のトークンまで | TTFT・time to first token・初回応答 |
| llm.tpot_ms, llm.itl_ms | 1 トークンの間隔 | TPOT・ITL |
| llm.tps_unspecified | 上のどれか分からない tok/s | tok/s だけ |
| llm.score | ベンチマークの点 | MMLU・SWE-bench … （ベンチ名は条件 `benchmark` に） |
| price.amount | 値段 | $・円・USD |
| hw.memory_size など | 仕様 | GB・MB など（単位の次元が `bytes` で指標の語が無いとき） |
| time・power・frequency・percent | 単位の次元だけが分かった測定（細目は不明） | 秒・W・GHz・% など（指標の語が無いとき） |

`llm.tps_unspecified` は比較で「指標が不明」として分ける（decode とも prefill とも一致させない）。

**単位から指標を決める（コードの動き。2026-11-29）**: 指標の語で一意に決まらない数は、単位の次元から既定の指標を決める。`speed` → `llm.tps_unspecified`・`money:*` → `price.amount`・`bytes` → `hw.memory_size`・`time`／`power`／`frequency`／`percent` → 同じ名前の `time`・`power`・`frequency`・`percent`。**決めた理由**: §2.5・§4 の「次元の違う量を比べない」を守ったまま、次元の分かる数（1.2 秒・300 W）を捨てずに済む（§5.2 の取り出しの Recall を下げない）。細目が分からない時間は `time` として、`llm.ttft_ms` などの細目の指標とは別の組にする（速度の `llm.tps_unspecified` と同じ扱い）。

**単位から指標が決まらないとき（2026-11-29 の決定）**: 指標の語で決まらず、単位が無い、または次元が上のどれでもない（未知の単位だけの `unit:flops` など）ときは `metric_id` を **空** にし、その数は測定にしない（kind をそのまま入れない）。空のまま保存すると比較の組を作れないため、表に入れない。**例外は移行分（`legacy:claims`）だけ**で、既存の比較の答えを変えないため `claims.kind` をそのまま `metric_id` にする（C2 の互換）。

**単位の次元と既定の指標（C3 の直し・2026-11-29。物差し C6a で確かめた）**: 物差しで取りこぼしの多かった単位を足した。次元・基準の単位・既定の指標は `measure_vocab`（`UNIT_DIM`・`DIM_DEFAULT_METRIC`・`UNIT_METRIC`）に表で持つ。

| 次元（基準の単位） | 単位 | 既定の指標 |
|---|---|---|
| ratio（x） | x・×・倍 | `ratio` |
| rate（/s） | calls/s・cps・fps・/s・req/s（`calls/s/vCPU` のように分母の付く形は別の次元 `rate:vcpu`） | `rate` |
| pixels（px） | px・pixels・画素・MP（×1e6）・メガピクセル | `hw.resolution`（MP・メガピクセルは `hw.camera_resolution`） |
| datarate（bit/s） | bps・Kbps・Mbps・Gbps・Tbps・GB/s・TB/s（バイトは ×8） | `hw.data_rate` |
| length（mm） | mm・cm・inch・インチ・型 | `hw.dimensions`（inch・インチ・型は `hw.display_size`） |
| mass（g） | g（小文字だけ。5G や Gbps の G は別）・kg・lb・pounds | `hw.weight` |
| charge（mAh）・energy（Wh） | mAh・Ah・Wh・kWh | `hw.battery_capacity` |
| efficiency | tok/W（tokens per watt） | `efficiency` |
| luminance（nit） | nits | `hw.brightness` |
| temperature（°C） | °C | `temperature` |

`pounds` は通貨でなく重さに寄せた（通貨は £・GBP・ポンドと書かれる）。仕様の指標（`hw.display_size`・`hw.dimensions`・`hw.weight`・`hw.battery_capacity`・`hw.camera_resolution`・`hw.resolution`・`hw.data_rate`・`hw.brightness`・`temperature`）は製品が主語なので、価格（§2.3）と同じく測定の条件（エンジン・量子化・機材）を付けない。「240 x 240」のように数が続く x は倍率にしない。箇条書きの「13-inch MacBook Air」のようなハイフンつきの単位は製品の名前として値にしない。取り出しが出し得る指標の全部は `measure_vocab.METRIC_VOCAB`（評価の物差しはこの外の gold の指標を問わない）。

**測定にしない数（C3 の直し・2026-11-29。物差し C6a で確かめた）**:
- コードの中の数。Markdown のフェンス・行内のコード（`...`）・フェンスの無いプレーンテキストのコードの行（`measure_blocks` が `kind=code` にする。行末の `{ } ; \`・`$変数`・`=>`・`//` コメント・罫線の図など、文には普通出ない記号で判定。句点で終わる文と箇条書きはコードにしない）。
- 単位の無い数は、同じ節（読点まで）に指標の語があるか、表のセル（列の見出しが指標）のときだけ測定にする。節の見出しの語は付けない（旧: 見出しの「スコア」が設定値・版・上限の 44 件に付いた）。単位つきの数は見出しの指標を使う。
- 単位の無い、製品名の直後の版（Speedometer 3.1・Python 3.15）と代入の右辺（`FOO=1`）。直前の語が指標の語（MMLU 75.3）なら値。
- 年代（the 30s・'90s・1990s）。
- 設定値の時間。指標の語の無い既定の `time` の数で、同じ節に再試行・間隔・待機・タイムアウト・しきい値・debounce・backoff・おき・interval・retry などの語があるもの。時間の次元だけで、同じ節の仕様（128GB）は消さない。

### 2.5 正規化
- **単位**: 自前の単位表（次元と倍率）。時間（ns・µs・ms・s・min・h）・速さ（tok/s・tok/min）・大きさ（B・KB・MB・GB・TB、KiB 系は別）・電力（mW・W・kW）・周波数（MHz・GHz）・割合（%）・通貨（換算しない。通貨ごとに分ける）。次元の違う量は比べない。
  **表記の正規化（2026-11-29）**: NFKC・大文字小文字・空白/下線を寄せ、複数形（tokens → tok）・/sec（second）・通貨の語（dollar/yen）を規則で揃える。通貨は記号・語を ISO（USD・JPY・EUR・GBP）に、速さは tok/s にする。**値の倍率は変えない**（GB を B に直すと値も直さなければならないため。換算は `normalize_unit` が次元ごとに行う）。
- **名前の辞書**: 機材（GPU・CPU）・量子化・エンジン・backend の辞書を `measure_vocab.py` に持つ。比較は **正規化した値の完全一致**。別名は辞書に明示したものだけ（例 「Radeon AI PRO R9700」＝「R9700」）。辞書に無い値は、表記の正規化（大文字小文字・空白・ハイフン）だけして完全一致。部分一致は使わない。
- 辞書は利用者・LLM の提案で足せるが、足すのは明示の操作（自動で寄せない）。

### 2.6 文書の構造（ブロック）
本文を「見出しの階層・段落・リスト・表（行・列・見出し・結合セル）・キャプション・脚注」のブロックに分けて持つ（`doc_blocks`。文書の hash ごと）。
表は `table_id`・`row`・`col`・`header_row`・`header_col` を持つ。結合セル（rowspan・colspan）は展開して持つ。
本文の取り出しで表を落としている（trafilatura の `include_tables=False`）ので、表を残す取り出しに変える（ControlDeck の W4 と同じ部品を使い、二重に作らない）。

### 2.7 重複と統合の決まり（P1 の直し）
- `fingerprint = hash(doc_id, entity_id or subject_text, metric_id, repr(float(value)), unit, sorted((key, value_norm)), block_id or span_start, [範囲なら value_min, value_max], [移行分なら claim_id])`。
- 値は **`repr(float(value))`**（6 桁で丸めない。7 桁以上でも別の値を同じ指紋にしない）。**移行分（`legacy:claims`）は claim_id も入れる**ので、同じ値・同じ条件の別の主張を 1 件にまとめない（主張と 1:1）。範囲は下限（value）と上限（value_max）を入れるので、下限が同じでも上限の違う範囲・点を別の測定にする。
- **同じ fingerprint だけを同じ測定とする**。数値が同じでも、対象・指標・単位・条件・位置のどれかが違えば別の測定。
- 取り出し直し（版が上がった）では、新しい記録を足し、古い記録を `superseded` にする（消さない）。新しい本文で以前と同じ指紋（同じ測定）が再び出たときは、その行を最新の本文の取り出しとして `active` に戻し、今回の取り出しに無い `active` の行を `superseded` にする（値が前の版に戻ったときに status が逆転しない）。古い本文の保存し直しでは戻さない。**古い本文を保存し直しても、別の本文（最新の取り出し）の `active` は失効させない**（失効は保存した本文の行だけ）。戻す行は区分・位置・表示・条件の位置も今回の下書きに合わせる。`active` が複数の本文にまたがるときは本文の新旧を順序づけられないので、新しい行を足さない保存では失効させない（新しい版の測定を失わない）。
- 規則・表・LLM で同じ欄の値が食い違ったら、`measurement_conflicts` に残し、その欄は **確定させない**（比較では「不明」に入れる）。

---

## 3. 取り出しの流れ（詳細）

| 段 | やること | どこで | LLM |
|---|---|---|---|
| S1 構造を保った本文 | HTML → ブロック（見出し・段落・表・キャプション・脚注）。表を残す。JSON・CSV・Markdown の表はそのまま | QNAP | 不要 |
| S2 候補 | 数字＋単位・指標の語・物の名前・条件の語の位置を全部拾う（最初の 1 つではない）。適応の予算（3.3） | QNAP | 不要 |
| S3 構造の取り込み | llama-bench（JSON・CSV・Markdown）・vLLM の benchmark の出力・HTML や Markdown の表（列の見出しと行の見出しを条件に）。**ここで確定したものは LLM を通さない** | QNAP | 不要 |
| S4 結び付け（規則） | 3.2 の順で条件を測定に結ぶ。一意に決まらないものは「曖昧」 | QNAP | 不要 |
| S5 結び付け（LLM） | 曖昧なものだけ、測定ごとに「候補の条件（位置つき）から選ぶ」形で聞く（自由に書かせない）。選べなければ null | ControlDeck のゲートウェイか、既存の割り当ての中の LLM | 曖昧なときだけ |
| S6 原文の揃え | 数値・条件の各々の span を原文に揃える（完全一致 → 空白・全角半角を寄せた一致）。揃わないものは捨てる | QNAP | 不要 |
| S7 正規化と保存 | 単位・名前の辞書・fingerprint・衝突の記録 | QNAP | 不要 |

### 3.1 LLM に聞く形（S5）
- 1 回に数件の測定。各測定に「数値の位置と周りの文」と「その記事の中の条件の候補（key・値・位置の番号）」を渡し、**候補の番号を選ばせる**（値を書かせない）。選べないときは null。
- これで「原文に無い条件の生成」は形の上で起きない（番号に無い値は返せない）。
- 構造化出力（json_schema）を使う。断られたら普通の JSON（数値パスと同じ）。
- 利用枠: 既存の用途（prep・backfill）の割り当ての中。**新しい割り当てや夜の枠は足さない**。

### 3.2 規則による結び付けの順（S4）
1. 同じ表の行（行の見出し・同じ行のセル）と、その列の見出し → `explicit` / `table_header`
2. 同じ文の中で、数値と同じ節（読点・「、」・「with」「on」「using」で区切った範囲）にある条件 → `explicit`。**指標の語は、数値ごとに最も近い語だけを結ぶ**（「参加者は 3 人でデコードは 60 tok/s」の 3 に decode を付けない）。1 つの語が並んだ複数の値を修飾するときは両方に付き（「デコードは 60 tok/s と 75 tok/s」）、語と値がそれぞれ並ぶときは順番で 1 対 1 に結ぶ（「TTFT と TPOT はそれぞれ 500 ms と 20 ms」）。助数詞・日付（人・件・年・月・日…）・章番号・見出し（Markdown とプレーンテキスト）の行頭の**節番号**（単位の無い数。「2.1 Decode performance」の 2.1）は、測定の値の候補から外す（見出しの中の値「MMLU スコア 75.3」と単位つきの仕様値は残す）。「from 2,397 ms to 725 ms」は変化（2 つの値）として両方を読み、「1,234万円」の位取りの前の桁区切りも 1 つの係数として読む。「日本円」の「日」は助数詞にしない。
3. 同じ文に同じ key の値が 1 つだけ → `explicit`
4. 節・表の題・キャプション・脚注の「共通の設定」（「すべて R9700・ROCm 7 で測定」など） → `shared`（記事全体でその key の値が 1 つだけのとき）
5. それ以外（同じ key の値が近くに複数・離れた場所にだけある）→ **曖昧**。S5 へ、または不明のまま

### 3.3 候補の予算（P7 の直し）
固定の 5 か所・1,800 文字をやめ、記事ごとに「数値の密度」で予算を決める（例: 規則・表で確定しなかった測定の数 × 周りの文、上限 4,000 文字・LLM 1 回分）。
表と JSON は S3 で LLM なしに処理するので、予算は自然文の曖昧な所だけに使う。取りこぼしと LLM の量を C6 の物差しで比べて上限を決める。

---

## 4. 検索と比較（C5）

- `/metrics/compare` の答えに、条件の欄ごとの一致の状態を足す: **exact（一致）・unknown（記事に書かれていない）・mismatch（違う）**。測定ごとの状態は「全部 exact → matching、mismatch が 1 つでも → other、それ以外 → unspecified」（今の 3 区分を保つ）。
- 指標（metric_id）と単位の次元が違うものは同じ組にしない。`llm.tps_unspecified` は decode・prefill のどちらとも別の組。
- 平均・合算は出さない（今のまま）。
- 問いから条件を読む: 「R9700 の Q4_K_M で単独の生成速度」→ hw=R9700・quant=Q4_K_M・metric=llm.decode_tps・concurrency=1。読み取りは規則（辞書）→ 足りなければ呼ぶ側の LLM が `cond=` で渡す（ハブ側で LLM を呼ばない）。
- LLM 用の context: 測定ごとに「値・単位・指標・条件（欄ごとに exact/不明/違う）・原文の引用・出典・日付」を短く。
- 索引: `measurement_conds(key, value_norm)` と `measurements(entity_id, metric_id)`。外部のベクトル DB・グラフ DB は使わない。

---

## 5. 評価（C6）

### 5.1 独立した物差し
- **抽出の正解データ**: 評価 DB の記事から、ベンチマーク・価格・仕様の記事を層別に選び、測定ごとに「対象・指標・値・単位・条件（位置つき）」を付ける。LLM で下書きし、**司令塔（人の代わりに Opus）が原文と照らして全件を確かめる**。抽出器の出力から作らない（道具に有利な測り方を避ける）。目標 300 測定以上。
- **検索の問い**: 200〜300 問。正解は上の正解データから作る。種類を必ず含める: GPU 名の類似（4070 と 4070 Ti）・量子化の違い（Q4_K_M と Q4_K_S）・同じ値の別測定・複数 GPU・prefill と decode・並列・表・脚注の共通の設定・単位の違い・価格・推定値と実測値・複数モデル・**条件が書かれていない（不明が正解）**。
- 置き場は評価の置き場（リポジトリに入れない）。作り方の道具（`tools/eval_measure`）はリポジトリに入れる。

**道具の使い方（`./hub.sh eval-measure <sub>`。出力は評価の置き場へ。リポジトリに入れない）**

| 段 | コマンド | 内容 |
|---|---|---|
| 1 | `sample --out sample.jsonl [--data <置き場>] [--n 120] [--ratio bench=3,price=1,spec=1] [--seed 1]` | 常駐の DB（`NOESIS_DATA`）を**読み取り専用**で開き、本文のある記事から速度・価格・仕様の記事を層別に選ぶ。記事 id・題・本文の全文・本文の hash を書く。同じ種で同じ選び方 |
| 2 | `draft --sample sample.jsonl --out draft.jsonl [--limit N]` | OpenAI 互換の LLM に、記事ごとに §2 の形で測定を全部書かせる。接続は環境変数 `EVAL_MEASURE_LLM_URL`（`…/v1`）・`EVAL_MEASURE_LLM_MODEL`・`EVAL_MEASURE_LLM_KEY`（任意。出力に出さない）。LLM には原文の引用を書かせ、位置は道具が原文で照合する。合わない項目・条件は `span_ok: false`。取り出し（`measure_extract`）の出力は使わない。途中から再開できる |
| 3 | `verify-sheet --sample … --draft … --out <dir>` | `sheet.md`（項目ごとに原文の前後・下書きの各欄・位置が合わない印・取りこぼしの手がかりの数）と `gold.todo.jsonl`（gold の形の雛形。review は `unchecked`）を作る |
| 3' | `check-gold --sample … --gold gold.jsonl` | 形・必須の欄・条件の key が語彙にあること・span が原文と合うこと・全記事が確認済み（`reviewed: true`・各項目の `review` が `ok`/`fixed`/`added`）を検査。合格で終了コード 0 |
| 4 | `score --sample … --gold … --out <接頭辞>` | gold と今の `measure_extract.analyze` を同じ本文に流して §5.2 の指標を出す（`<接頭辞>.json`・`.md`）。合わせ方は `tools/eval_measure/score.py` の docstring |

gold.jsonl の形（1 行 = 1 記事）: `article_id`・`body_hash`・`reviewed`（true）・`removed`（消した数）・`measurements`（`id`・`metric_id`・`value`・`value_text`・`unit`・`span_start`・`span_end`・`stat`・`method`・`scenario`・`conds`〔`key`・`value_text`・`span_start`・`span_end`〕・`review`）。測定が無い記事は `measurements` を空にして `reviewed` を true にする（「何も無い」も正解）。形の詳細は `tools/eval_measure/sheet.py` の docstring。

### 5.2 指標と目標（暫定。達成済みではない）

| 項目 | 目標 |
|---|---|
| 数値の取り出し Precision / Recall | 0.95 / 0.90 |
| 条件の取り出し Precision | 0.95 |
| 数値と条件の結び付けの正確さ | 0.95 |
| 別の測定の誤った統合 | 0（重大なもの） |
| 原文に無い条件の生成 | 0 |
| 条件つきの検索 R@10 | まず 0.70、のち 0.85 |
| 通常の検索の R@10・nDCG | 下げない（前後で比べる） |
| 費用 | LLM の呼び出し数・時間・RAM を記録。既存の割り当てを超えない |

今の版と新しい版を、同じ DB のコピー・同じモデル・同じ設定で比べる。

---

### 5.3 物・関係・主張の物差し（`./hub.sh eval-extract`・2026-11-30）

測定値（§5.1）とは別に、**物（entities）・関係（relations）・主張（claims）の抽出の質**を測る物差し。2026-11-30 の評価（物の誤り 38%・関係の誤り 38%・確かさが全部 0.7）で「直した前後を測る手段が無い」ことが最大の欠けだったため。検索の物差し（`eval-retrieval`）は正解を DB 自身の物・関係から作るので、物の取りこぼしや誤りは点数に出ない。ここでは**正解を原文から別に付ける**。

- **正解データ（リポジトリの外。公開しない）**: 評価の置き場の `noesis-gold/`（記事 1 件 = 1 つの JSON と、注釈の規則 README.md）。本番の公開のニュース（本文のある記事）から、取得先・分野が偏らないよう英語 40・日本語 20 の 60 記事を選び、**DB の抽出結果を見ずに**原文を読んで物（名前・種類・正式名・別名）・関係（主語・述語・目的語・根拠の引用）・主張（0〜3 件）を付けた。怪しい記事は `status: "hold"` にして数から外す。形は `tools/eval_extract/gold.py` の docstring（種類・述語は `extract.ENTITY_TYPES`・`REL_TYPES` の語彙。関係の引用は原文に出ることを作成時に検査した）。
- **使い方**: `./hub.sh eval-extract --data <DB の置き場か news.sqlite3> --gold <正解の置き場> --out <結果の md> [--json <json>] [--check-gold]`。DB は `mode=ro` で開く（本番の DB を指してよい。書かない・止めない）。`--check-gold` は形と本文の hash（本文が変わった記事）だけ検査する。LLM は呼ばない・外へ通信しない。
- **保存した返事の採点（`--replies <raw の json>...`・2026-11-30）**: DB の抽出の代わりに、保存した LLM の返事（1 ファイル＝1 モデル。`mode:"full"` なら全部入りの指示）を `llm.reply_text` → `prep.parse`（本番の検査）→ #87 の後処理（記憶の中で。`tools/eval_extract/replies.py`）→ 同じ物差しで採点する。「前」（検査まで）と「後」（後処理後）・全部/開発用/確認用の表。LLM は呼ばない・鍵を読まない・通信しない。DB から読むのは題・取得元・媒体名・実在する組織の名前だけ（mode=ro）。名寄せなど記事をまたぐ処理は未適用（出力に書く）。試験: `tests/test_eval_replies.py`。
- **出す物**: 物の P・R・F1（全体・言語別・「題＋抜粋に出る正解の物だけ」の再現率）・種類の正しさと取り違えの内訳・物の誤りの分類（媒体名・断片・複合・一般語の疑い・重複〔名寄せ漏れ〕・正解に無い・原文に出ない）・記事数別（DB の物の article_count）・正解の種類別の再現率／関係の P・R（厳密・両端が正解の物のとき・述語と向きを問わない 2 物の組・両端を拾えた関係だけの R）・誤りの分類（向き違い・述語違い・正解に無い関係・端が正解の物でない・重複）・述語ごと・確かさ（confidence）の閾値ごとの表・記事ごとの根拠の段階（tier）の表／主張の再現率（数字のある正解の主張）。
- **一致の判定の規則（唯一の定義は `tools/eval_extract/names.py`。`tests/test_eval_extract.py` が固定）**: 名前は取り込みと同じ `extract.normalize_key`（NFKC・小文字・文字と数字だけ）。括弧の中を除いた形・括弧の中・先頭の冠詞も同じ物の表記。2 文字未満は使わない。物の一致＝正解の表記（名前・別名）と DB の表記（名前・別名・名寄せで消えた物の名前・Wikidata の名前と別名）が 1 つでも同じキー。部分文字列は一致にしない。関係の一致＝両端が一致した物で、述語・向きが同じ（competes・contradicts は向きなし）。
- **開発用と確認用（過学習を防ぐ・2026-11-30）**: `--split dev|confirm|all`。status が ok の記事の id を**昇順に並べ（0 始まり）、偶数番目を開発用（dev）・奇数番目を確認用（confirm）**に分ける（hold は除く。58 記事なら 29 ずつ）。**規則は dev だけを見て作り、confirm は最後に 1 回だけ測る**。記事や名前を名指しする規則（個別の辞書）は作らない（品詞・形・種類・述語の型・根拠の文の形・出現の数だけ）。`--min-conf <0〜1>` は確かさがこの値以上の関係だけを数える（文脈に出す閾値 `kg.REL_SHOW_MIN`＝0.45 で測るとき）。
- **後処理（2026-11-30「物と関係の改善 1」）**: 物差しで測った誤りの型を規則で直す（LLM なし）。`rel_quality.py`（関係の確かさの付け直し・述語の選び直し・人の所属の part_of）・`thing_name.py`（名前の整え・複合名の分割・括弧の別名の名寄せ）・`thing_filter.shape_reason`（名前の形の除外）・取得元の規則の拡張。新しく取り出した記事には登録のとき（`entities.apply_extractions`・`kg.apply_article_relations`）、既存には夜の仕事（`kg_job.aggregate`）か `./hub.sh post-extract`（冪等・カーソルで再開）。結果は評価の置き場の 2026-11-30-物と関係の改善 1.md。
- **限界**: 正解は 1 人（Claude）の注釈で小標本。**正解は記事の主題に関わる物だけを拾うので、DB の物の適合率は下限**。一般語の分類はヒューリスティック。抽出器の入力は題＋抜粋だけなので、再現率は入力に出る物だけの値も併記する。結果は評価の置き場へ（リポジトリに入れない）。

## 6. 段階（PR の単位）

| 段 | 中身 | 合格の条件 |
|---|---|---|
| **C1 直し** | P1（数値だけの統合をやめる）・P2（部分一致をやめ、型ごとの正規化と明示の別名の辞書で完全一致）・P3（全部の一致を拾い、複数あれば確定しない）・P4（条件は数値と同じ文・同じ行のものだけ確定）・P5 の最小（prefill/decode/合計の語を指標として取る）・P9（衝突を上書きしない）。価格に仕様を条件として付けない | 各々の不具合を再現する試験が先に落ち、直して通る。既存の試験・物差しが下がらない |
| **C6a 物差し** | 5.1 の正解データと問い（C1 と並べて作る） | 正解の全件を原文と照らし済み |
| **C2 形** ☑ 2026-11-28 | 2.2 の表・2.3〜2.5 の定義・`measure_vocab.py`・既存の claims.cond からの移行（加算・やり直し可能・戻せる） | 移行の前後で `/metrics/compare` の答えが壊れない |
| **C3 結び付け** ☑ 実装のみ 2026-11-29（物差し C6a 未） | S1〜S2・S4・S6（構造のブロック・全部の候補・規則の結び付け・原文の揃え）。適応の予算。助数詞・日付・見出しの除外、位取り・範囲・約、通貨・税の条件 | 結び付けの正確さ・原文に無い条件 0 を C6a で測る（**物差しは未**。下記のとおり合成の試験だけ） |
| **C4 表と構造** | S3（llama-bench・vLLM・HTML/Markdown の表・結合セル・列の見出し）。本文の取り出しで表を残す（ControlDeck W4 と部品を共有） | 表の記事で LLM を通さずに確定する割合 |
| **C5 検索** | 4 の比較・問いの条件の読み取り・context | 条件つきの R@10 0.70 以上・通常の検索を下げない |
| **C3b LLM の結び付け** | S5（候補の番号を選ばせる） | 曖昧なものの正解率・呼び出しの数 |
| **C6b 取り出し直し** | 版を上げた古い記事の取り出し直しを、夜の既存の枠の中で段階的に | 誤統合 0・既存のデータを消さない |

### 6.2 C7 流れへの接続（2026-12-13・feat/measure-connect）

評価（`~/ControlDeck-評価/2026-12-13-測定の取り出しの比較.md`）で measure_extract が流れの出力（numeric＋bench）に大差で勝ったので、取り出しを規則（LLM なし）の 1 本にする。**読む側の既定は claims のまま**（利用者が写しで確かめてから `measure.read_compare`・`read_entity` を切り替える）。

- **つなぐ前の直し（`measure_extract.py`）**: ①別の測定の条件を借りない: 英文の文末（ピリオド＋空白＋大文字）で文を切る・条件が**別の数値を含む節**（読点・コンマ・セミコロンで切る。with/on/using では切らない）にあるときは、同じ文に値が 1 つだけでも他の節の数値へ借りない・コマンドの引数（コードのブロック）の `all` を「共通」の句にしない。②機材の台数（`8× RTX PRO 5000`・`4× H200`）を倍率の測定にしない。結果（誤統合・条件 P）は評価の置き場の `2026-12-13-測定の取り出しの比較.md` の「直しの前後」。 **3 段目（2026-12-13）で測定でない数を落とす**（形で決める。語の表では決めない）: 順位（`No 1s`・`No. 1`・`#1`〔`## 32 GB` の見出しの # は除く〕・`1st`）と量のたとえ（時間の単位の直後の「分」＝「テレビ約15秒分」「3日分」。値そのものでなく、その量に相当する言い方）は `counter` にして測定にしない（`_non_measure`）。表の**文章のセル**（数のほかに英字・かな・漢字が 7 文字以上ある。「画像30+動画10参照」）の単位の無い数に、列・行の指標（価格）を付けない（`_free_text_cell`。数だけのセルは今までどおり）。 **4 段目（2026-12-14・fix/measure-binding-4）で測定でない数・尺度を直す**（形で決める）: ①設定値・状態の符号・選択肢の値を落とす（`_setting_or_status`）＝大文字の識別子（各区間が英大文字 2 字以上の `SSE_TOKEN_TTL`。量子化名 `Q4_K_M` は除く）が同じ文の直前にある数・「既定・デフォルト・初期値・default」の直後の数・「HTTP 500」「status 500」「500s:」・引用符の中の選択肢（`"1hour"`・`'5m'`）。②尺度の語を数に掛ける: `billion`・`million`・`trillion`・`thousand`・`bn`・`mn`・`tn`（9.16 billion → 9.16e9）と `兆`（既存の 万・億・千 と同じ表。M・B・K はモデルの大きさ・文脈長と紛れるので掛けない）。value_text は尺度の語までを含む（「9.16 billion」）。③関数名・識別子（`sqlite_put_sky_patch`）の中の既知の物の名前は言及にしない（`_inside_word` と、近さで結ぶ側の `measure_store._mentions` が下線を語の文字に数える）。
- **物への結び付け**（`measure_store.bind_entities`・2026-12-13 に 2 回厳しくした）: 結ばない測定は**測定だけ持つ**（`entity_id` なし）。**subject が物の名前の形のときは subject だけで決める**（当たらなければ結ばない。近さで別の物に結ばない＝一覧の記事で別の商品の値が 1 つの物に並ぶ誤りの元だった）。①subject が物の名前の形でないとき（コード〔`--`・バッククォート・`=`・snake_case・パス〕・小文字だけの一般名詞・数字の無い 2〜5 文字の大文字の略語〔VRAM・RAM・CPU〕）と**空のとき だけ**、同じ文の製品を近さで選ぶ（②）。物の名前の形の subject の結び方は: キーが完全に同じ物 → 無ければ subject に含まれる一番長い名前（4 文字以上。`_mention_ok`: ハイフン・斜線でつながる派生〔-Lite・-uncensored・org/model〕は結ばない）。③結ぶのは物の種類が model・software・product・game のときだけ（会社 org・規格や言語 tech・人・場所・方針には結ばない。`BIND_ORG=False`）。**数値の持ち主でない形は結ばない**（`_not_the_owner`）: ①on／at／from／via に導かれる名前は売り場・機材・出どころ（「$19.50 (-30%) on Steam」の Steam。前の値の売り場を次の値の持ち主にしない）。②表の行でないとき、言及が数値の**後ろ**にあるものは持ち主にしない（「17万9800円、…「OPPO Find X10 Pro Max」が22万4800円」で前の値を後ろの機種へ結ばない）。③言及の直後に型番・版がつながる名前（「Seedance 2.5 Flash」「OPPO Find X10 Pro Max」「S2725DSM-A」の前半）は派生の別の物。**3 段目（2026-12-13・fix/measure-binding-3）**: ⑤**数値の持ち主として別の固有名が間に入る型は結ばない**（「Opus は約 −5%、Sonnet は約 −51%」の −51% を Opus に結ばない）。`measure_extract._foreign_name` が、subject と数値の間（同じ文・表の行とコードは除く）に、記事の物の表に無いものも含む**固有名**（大文字で始まる語・英字の後に数字がつく型番・小文字の後に大文字がある語〔CreepJS〕）が挟まるかを形で決め、あれば下書きに `foreign_owner`（保存しない）を立てる。2〜5 文字の大文字だけの略語・単位・指標・条件・物の名前・同じ語が小文字でも本文に出る語（Input・Price）・-based のような形容の語・名前の直後の括弧（型番・別名）・前置詞や助詞（on・for・の）に導かれる語は固有名にしない。`bind_entities` は `foreign_owner` の測定を近さでも結ばない。⑥**小文字の一般名詞の subject（table）は近さで同じ文の物に結ばない**（記事の物そのもので製品の種類〔imatrix・tractor〕ならその物に結ぶ。コード・部品の総称の略語〔VRAM〕は今までどおり同じ文の製品へ）。`BIND_GENERIC_SENTENCE=False`。④subject が空・物の名前でないときの近さ: 同じ文の製品のうち数値に一番近い 1 つ（90 文字以内・同じ距離で並べば結ばない）。**表の行では数値のセルと行頭のセルの言及だけ**（「炊飯器 | ChatGPT | … | 約23,800円」の価格を別の列の ChatGPT に結ばない。subject の選び方〔`measure_extract._subject_hit`〕も同じ）。別の語の一部（macOS の mac）は言及でない。結果（2026-12-13 の本番の写し）: 結んだ測定の subject が物の名前に合う率 87.6%→98%以上。`save_drafts` が `entity_id` を入れる。 **4 段目（2026-12-14・fix/measure-binding-4）**: ⑦**数の持ち主が subject の部品・修飾・比べる相手になる形は結ばない**（`measure_extract._attribute_phrase`。`foreign_owner` を立てる。形だけで決め、語の表では発動させない）: 「S 風の・搭載の・向けの・用の・入りの NP」（S は NP の修飾）・「S と比べ・に対し・より・vs・compared to …」（比べる相手）・「S の X の Y が・も・を・に… 数」（の が入れ子になった NP が自分の格助詞＝別の主語・目的語。「S の NP は 数」「S の NP 数」「S の 2TBモデルが 数」は S の属性・版なので結ぶ）・小文字の型番の識別子（`deepseek-r1-distill-qwen-14b`）が subject と数の間に挟まる。⑧**数値より後ろの言及は持ち主にしない**: 近さで結ぶとき（subject が空・物の名前でない）、数値の後ろにある製品は、数値（と単位）から言及までが読点・文を切る記号・格助詞・前置詞をはさまない短い名詞句（「15.6 型ゲーミングノートPC『X』」「55-inch F8D Fire TV」「$20 for Claude」）のときだけ持ち主にする（`_mentions`・`_AFTER_OWNER`）。subject が小文字の記事の物そのもの（llama.cpp）で数値の後ろにあるときも同じ（`_after_the_number`。表の行は除く）。⑨**subject（物の名前の形）から数値までが `NAMED_MAX_GAP`（200 文字）を超えるときは結ばない**（`_too_far`。長い列挙・機器の一覧で別の項目の数が結ばれる。評価: 100 文字以上離れた結び付けは約半数・200 文字以上はほぼ全部が誤り）。⑩**長すぎる表の行（`TABLE_ROW_MAX_CHARS`＝600 文字超）は表として扱わない**（セルに貼られた inxi などの出力。行・セルで持ち主を決めず、文章と同じに③⑧⑨を当てる）。識別子の中の大きさ（`qwen3.5:9b`・`granite-docling-v2-2b`）は取り出しで落とす（`_ID_SIZE_*`）。印を 15・16 に上げた（旧い 1・2・11〜14 は夜の仕事が流し直す）。
- **取り出しの仕事**: `measure_job.py`。取り込みの後（`service._after_save`）に、取り出し（extract）が済んだ記事を `MAX_PER_RUN`（300）件まで、50 件ずつ **1 回の書き込み**で保存する。LLM を呼ばない・割り当てを使わない。済みの印は `news_items.meas_v`（**11＝題・抜粋・12＝本文**＝結び付けの版 2。版 1 の印 1・2 の記事は未済として**もう一度流し**、結び付けを直す〔指紋が違う行は superseded になる〕。numeric の `num_v` とは別）。本文の hash（`doc_hash`）が変わった記事だけ取り直し（`save_drafts` が supersede）。設定 `measure.extract_enabled`（既定 入）。既存の全記事は `./hub.sh measure-extract --all [--limit N] [--data-dir]`（止めても続きから。ハブを止めて流す）。
- **保存の読み書き（2026-12-14）**: `save_drafts` は全指紋（約 8.5 万件）を毎記事読まず、下書きの指紋だけを一意の索引で引く（`_existing_fingerprints`・500 件ずつ。結果は同じ）。`measure_job.pick` は済みの記事（900 件まで）を SQL で除く。写しでの 300 記事の 1 回の流し: 85 秒・指紋 1,800 万行 → 11 秒・520 行（この PC・nice・負荷 9。保存された測定・条件・印は完全に同じ）。ほかに 1 記事ごとに全件を読む所は、この道（取り込み後の取り出し）には無い（文書の同期・物の名前・測定の既存行はどれも索引で引く）。 **4 段目の評価（2026-12-14）**: 全記事の取り出し直しで結んだ測定 6,536→6,232・確認表の × は 30%→約 20%（100 件で 13〜29%）で、`read_entity` の目安（1 割以下）には届かない。「claims と measurements で同じ（物・次元・値）が一致したものだけを物のカードに出す」案は × 11.5%（52 件・5〜23%・区間が重なる）・値は 24%（1,288 件）に減り、numeric（claims）を止められない。評価は `~/ControlDeck-評価/2026-12-13-測定の読み先の切り替えの比較.md` の「追記（4 段目）」。 **読む側**: 設定は読む側ごとに 2 つ: `measure.read_compare`（`/metrics/compare`＝条件つきの比較）と `measure.read_entity`（物のカード・`kg.history`＝変化・矛盾・条件違い）。どちらも `claims`＝既定 | `measurements`。**結び付けが基準（結んだものの 85% 以上が正しい）を満たすまで `read_entity` は claims のまま**にし、`read_compare` だけ先に切り替えられる。`measurements` のとき `bench.compare` と `kg.history` は、測定の表（active・sensitivity で絞る）を読み、**測定が取り出し済みの文書の claims は読まない**（二重に並べない）。claims しかない記事は今のまま。条件の欄は標準の 7 欄に加えて測定の表だけが持つ欄（currency・vram・prompt_tokens など）も組の分け・表示に使う。**読むときの整理**（2026-12-13）: ①同じ文書・指標・値・単位・条件の測定（表の繰り返し）は 1 つにまとめる（`entity_measurements`。保存は消さない）。②claims の行の単位も `canonical_unit` で寄せる（usd・ドル・$ を同じ組に）。③`kg.mark_series` は**同じ記事の中の別の値を「変化」にしない**（印 `list`＝同じ記事の別の値。変化は別の記事のときだけ）。戻すのは設定を `claims` に戻すだけ（claims は消さず・書き換えない）。**切り替えは設定の画面（エキスパート）の「ためる」の「測定値」で行う**（取り出しの入切・2 つの読む元。機械ごとの設定で同期では写らない＝PC の写しと QNAP は別々に切り替える。管理者だけ保存できる。API は `PUT /news/settings` の `measure`）。
- **numeric（LLM の数値パス）**: `measure.read_entity=measurements` のとき `numeric._enabled` が偽になり止まる（claims を読む側が残る間は続く。`read_compare` だけの切り替えでは止まらない）。コードの削除は読む元を切り替えて 1 リリース様子を見てから（§6.3）。

### 6.3 numeric を消してよい時期

次が全部そろったあと: ①写しで `measure-extract --all` → `read_compare`（のち `read_entity`）を `measurements` にして `/metrics/compare`・`/watch/*` の答えを確かめた（結び付けの確認表を利用者が見た）②本番で `measure.read_compare` と `read_entity` を両方 `measurements` に切り替えて 1 リリース（週単位）問題が出ていない③`claims` の value のある fact を読む側（ウォッチ・カード・`watch.conflicts`）が measurements へ移った、または claims を書く extract.py の道を残すと決めた。そのとき消すもの: `numeric.py` の LLM 部（`SYSTEM`・`build_prompt`・`ask`・`parse`・`check_item`・`ground_cond`・`_pass`・`run`・`run_backfill`・`apply_numeric`・`pick`）・`numeric_try.py`・`./hub.sh numeric-try`・service.py の 2 呼び出し・設定 `llm.numeric_enabled`・`news_items.num_v`（列は残してよい）。残すもの: `measure_job.full_bodies` など本文を取る関数（移し済み）・`bench` の読む側。

ControlDeck 側（ResearchDataHub・特許・論文の測定値）は、同じ形（measurements・measurement_conds・分野の定義）を使う。ハブを正本にし、ControlDeck は複製で分析する（統合の案 C）。

### 6.1 C2・C3 で確かめたこと／確かめていないこと

**実装したもの（C2/C3 は 2026-11-28。再レビューの直しは 2026-11-29）**
- C2: `measure_vocab.py`（分野の条件・指標・単位・名寄せ。標準ライブラリだけ）と `bench` の委譲、`measure_store.py`（measurements／measurement_conds／measurement_conflicts の加算だけの表・`claims.cond` からの移行・fingerprint による冪等・`--dry-run`・`--undo`・`./hub.sh measure-migrate`）。
- C3: `measure_blocks.py`（S1 構造のブロック）・`measure_extract.py`（S2 の全部の位置つき候補・3.3 の適応の予算・S4 の規則の結び付け・S6 の原文の揃え）・`measure_store.save_drafts`（保存・fingerprint 冪等・衝突の記録）・`./hub.sh measure-extract`。
- 再レビュー #9（2026-11-29）: 助数詞・日付・Markdown 見出しの数を候補から外す／指標の語を数値ごとに最も近い語へ結ぶ／位取り（万・億・千）を 1 つの数として読む／単位の表記を通貨 ISO・tok/s に正規化する／範囲を 1 件（`value_min`・`value_max`）にする／「約」を `stat=approx` で残す／価格に通貨・税の条件を付ける／最新の本文で値が戻ったら status を逆転させない／claims.cond が変わったら移行分の条件を入れ替える（claims は触らない）。CLI の `--limit` の既定は 0（記事の全件）にした。理由: 20 件で黙って切ると後ろの測定が表示・保存から落ち、`--save` では部分保存として失効の判定も止まる。記事の測定は現実には数百件までなので全件を既定にする。
- 再レビュー #9 の 2 回目（2026-11-29）: `from … to …` の両端を 2 つの値として残す／`1,234万円` の桁区切りを係数として読む／移行済み DB の単位の表記（`gb`・`usd`）を正規化して照合し、同じ測定を 2 件にしない／古い本文の保存し直しで最新の本文の `active` を失効させない（行が新しい本文へ移った後の再保存も含む）／戻す行の区分・位置・表示・条件の位置を最新の取り出しに合わせる／指標の語を数ごとに最も近い語へ結び、語と値が並ぶときは順番で 1 対 1 に結ぶ（並んだ値の 2 つ目を落とさない）／「日本円」の「日」・`tokens/second(s)`・全角通貨の confidence。
- 最終確認（2026-11-29）: プレーンテキストの節の見出しの番号（「2.1 Decode performance」の 2.1）を値にしない。Markdown の `#` だけでなく行頭の節番号（「2.1.」も）を一様に外し、見出しの中の値（「MMLU スコア 75.3」）と単位つきの値は残す。英文の文末のピリオドで終わる行は見出しでなく文として扱う（本文の指標の語を節見出しから引き継ぐため）。段落の文頭の値の直後が読点だと、節がその値だけになり指標の語を結ばない（C-1 の保守側。実データでの頻度は未測定）。
- 最終レビュー M-1（2026-11-29）: C3 の単位の走査を `measure_vocab` の正規化と一本化した。数の直後の「単位らしい並び」（英字・`%`・`/`・`per`・日本語の単位）を一般に拾い、次元の判定は `measure_vocab.unit_dim`、表示は `canonical_unit` に揃える（`_UNIT_DISPLAY` の二重の表は無くした）。`120 tokens/second`・`30 tokens per second`・`5 t/s`・`30 msec`・`2 sec` も `tok/s`・`ms`・`s` で測れる。知らない単位（`12 flops`）は候補として捨てず `unit:flops` の次元で残し、既知の単位と混ぜない（指標の語が決まらないので §2.4 により測定にはしない）。知らない英字の語は、直後が日本語のときだけ単位として採る（日本語の「12 flops だった」は残し、英語の `overall`・`total`・`vs` は単位にしない。単位にすると指標の語を落として測定ごと消えるため）。範囲の両端の単位も同じ判定を通す。単位から指標が決まらない数は今までどおり測定にしない（§2.4）。同じ節・文に価格が複数あるとき、税の語（税込）は最も近い価格 1 つにだけ付ける（助数詞・日付・節番号は価格にしない）。単位の表示は 2 回通しても変わらない（`us` は `μs` に寄せる）。`tokens/minute` も `tok/min` に寄せる。

**確かめたこと（合成の試験だけ。2026-11-29 に手元で backend 全体 774 件合格）**
- 移行の前後で `/metrics/compare` の答えが変わらないこと、同じ主張を 2 回流すと 2 回目は `added 0` になること、`--undo` が `legacy:claims` の測定と条件だけを消して `claims` を残すこと、移行分が `scope=legacy`・`confidence=none`・`span=null` であること。条件だけが変わった主張を流し直すと、その測定の条件だけが入れ替わり、2 回目以降は `added 0` になること。
- 構造のブロックと候補の位置が原文と一致すること、全部の候補を拾うこと、同じ行・同じ文・共通の設定だけを条件として確定し、食い違いは確定せず衝突として残すこと、揃わない条件は捨てること、予算が曖昧な分だけ数えて上限を守ること。新規の保存は 2 回目に足さず、版が上がった分は `superseded` にして古い行を消さないこと。最新の本文で値が戻ったら、その取り出しを `active`、前の本文の値を `superseded` にすること。
- **処理時間（開発の PC・2026-11-29・`measure_extract.analyze` の中央値）**: 3,000〜3,560 文字・120 測定で **約 12〜14ms/記事**（3,000 文字・40 測定で 4.3ms、660 文字・30 測定で 2.2ms）。LLM は呼ばない。**QNAP 実機の時間は未測定**。
- **処理時間（M-1 の前後・同じ合成の入力・2026-11-29・`analyze` の中央値・各 200 記事を温めたあと 3 回ずつ）**: 希薄な入力（約 1,700 文字・44 測定/記事）で **4.93ms → 4.96ms/記事（+0.6%・誤差の範囲）**・P95 5.27 → 5.29ms。測定の多い入力（約 2,800 文字・132 測定/記事）で **14.82ms → 15.15ms/記事（+2.2%）**・P95 15.03 → 15.25ms。拾う測定の数は前後で同じ。増えたのは単位らしい並びを measure_vocab の正規化で照合する分で、よくある表記（UNIT_DIM の鍵そのもの）は規則を省く早見で相殺した（同じ入力を直す前の版と直した版に通した）。

- **Claude の取り込み前の確認（2026-11-29）**: この PC の常駐の DB の**写し**で、移行（2 回目は追加 0・戻すと 0 件・前後と戻した後で `/metrics/compare` の答えが同じ）と、本文のある記事からの取り出しを見た。取り出しで、節の見出しの「メモリ」「価格」が、その節の単位の無い数（引用番号・製品名の版・層の数・設定値）に付く誤りが多かったので、**単位の要る指標（速さ・時間・金額・大きさ）は、単位の無い数には付けない**ことにした（表のセルは列の見出しが単位を持つので除く。`MMLU スコア` のような単位の要らない指標は見出しからも付ける）。通貨の印の無い数は価格にしない。直した後に抜き出して原文と照らした測定は、値と単位が原文どおりだった。数値の結果は評価の記録（リポジトリの外）にある。

**確かめていないこと**
- 既存の値の読み取り（`bench.parse_value`）は「7万8800円」「30 hours」「165Hz」を読めない。移行はこれに合わせる（比較の答えを変えないため）ので、これらの主張は移行で除かれる。C3 の取り出しは読める。C5 で比較を測定の表へ移すときに埋める。
- `hw.memory_size` に、メモリでない大きさ（携帯のデータ容量・ストレージ）も入る（次元はどちらもバイト）。指標を分けるかは物差し（C6a）で決める。
- 単位の走査は、知らない英字の語を「直後が日本語」のときだけ単位にする。そのため、日本語の文で値の直後に英語の語が来る（「スコアは 75〜80 overall だった」）と、その語を単位に採って測定が消える（英語の `overall`・`total` は単位にしない）。実データでの頻度は未測定。
- **実データの物差し（C6a）で確かめた直し（2026-11-29）**: 45 記事の物差しで見つかった余計な取り出し（コードの中の数・見出しの指標が単位の無い数に付く・版・年代・設定値の時間）と取りこぼし（単位の語彙）を §2.4 のとおり直した。点数の前後は PR に書く（評価の結果と正解データは公開のリポジトリに入れない）。評価の道具（`tools/eval_measure/score.py`）は、gold の指標が取り出しの語彙（`METRIC_VOCAB`）に無い測定の指標の一致を問わない。
- （旧）**実データの物差し（C6a）は未**。したがって「結び付けの正確さ・原文に無い条件 0」の数値は未測定で、§5.2 の目標は目標のまま。試験は合成の本文だけ。
- `/metrics/compare` はまだ `claims`（と `metric_points`）を読む。measurements の表は比較に使っていない（C5 で移す）。
- 夜の仕事・既存の数値パスには繋いでいない。呼び出しは `./hub.sh measure-migrate` と `./hub.sh measure-extract` の一度きりだけ。
- `measure_domains` は表でなく `measure_vocab.DOMAINS` の辞書。価格の `region`・`edition`・`channel`・`period` は定義だけで規則は未実装（**通貨・税は 2026-11-29 に実装済み**。付けられない欄は「定義だけ」のまま残す）。
- S5（曖昧な条件を LLM に選ばせる）・C4（表の構造の取り込み）・C6b（古い記事の取り出し直し）は未実装。§6 の表の「C3b」は S5 の段を指す（位置つきの候補・S4・S6 を含む C3 の統合とは別）。

---

## 7. Codex の PR（#42〜#61・2026-11-26）の評価と採否

実データ（評価のハブの DB のコピー）と同じ LLM の返事で比べた結果は DESIGN 28。要点: Codex の先端は誤った結び付けを防ぐ代わりに測定をほぼ全部捨てていた（ベンチマーク 7 記事で 33 個 → 0 個）。
そこで、実際の取り出しの流れ（数値パス・比較）に効く直しだけを採って作り直し（fix/cond-c1-balanced）、**どこからも呼ばれない部品は入れない**と決めた。

| PR | 中身 | 採否 | 理由 |
|---|---|---|---|
| #42 C1 | 数値だけの統合をやめる・完全一致の比較・全部の候補 | **採る**（作り直しに含めた） | P1〜P3・P9 の直し |
| #51 | 数値の字句・範囲・backend・指標の分け方 | **採る**（`measure_quantity.py`・bench） | 比較の誤りを減らす。実データで落とす数値は増えない |
| #52 C3c | 対象の字句・否定や比較の語で測定を捨てる・条件は引用の中だけ | **採らない**（考えは ground_cond に） | 実データで通る数値が 33 → 0。共通の設定が全部落ちる |
| #43・#50 | 評価の道具の枠・合成 18 件 | 見送り | 正解データが無い枠だけ。独立の正解データ（§5）と一緒に作る |
| #44 C2・#45 C3・#47 C5・#53 C5b・#55 C6c・#61 | measurements の表・原文の位置・検索・正本の確認・失効・書き手への接続 | 見送り | **画面・API・夜の仕事のどこからも呼ばれない**（`measure_service` を呼ぶ所が無い）。入れるのは、取り出しの流れに繋ぎ、物差しで効くと分かってから（C2 からやり直すとき、設計の参考にする） |
| #46 C4・#54・#56・#60 | llama-bench の JSON/CSV・Markdown/HTML の表・実ベンチマークの形 | 見送り | LLM なしで確定できる良い考えだが、本文の取り出しが表を落とす（323 本文のうち表は 4 件）。先に本文の取り出しで表を残す（ControlDeck W4 と部品を共有）→ その後に入れる |
| #48 C3b | LLM に候補の番号を選ばせる | 見送り | 今の LLM（数値パス）の条件は ground_cond の範囲の検査で十分に絞れた。曖昧なものが残る量を測ってから |
| #49 C6b | 古い記事の取り出し直しのプレビュー | 見送り | 書き手に繋がっていない |
| #57・#58 | MeasEval の科学論文での診断（.mjs） | 採らない | ニュースのハブの目的から外れる・Node のスクリプトを Python のリポジトリに足す |
| #59 | 文書のブロックの差分の計画 | 採らない | 取り出し直しの省略の最適化で、今の量では不要（過剰） |

Codex の PR のブランチは消さずに残す（見送りの物を後で使うときの参考）。

### 7.1 つながっていない部品を「つないだら役に立つか」で評価し直した（2026-11-26）

利用者「つながってないから捨てたデータは、つなげたら有用なのか。計画と実装を確認して評価してから判断。取り込むなら処理の遅れ・劣化・実装の重さを評価し、有用性が認められれば取り込む。実装した分量に対しての改善効果も指標に」。

**入力の量（評価のハブの DB・2026-11-26）**: 記事 3,791・本文 323。llama-bench の出力（pp512・tg128）は本文・抜粋とも 0 件、Markdown の表は本文 2 件、tok/s は本文 4 件。元のページを 20 件取り直すと、数値の表があるのは 2 件（本文の取り出しが表を捨てていた）。

| 部品（行数） | つないだ場合の効果 | 遅れ・重さ | 実装量あたりの改善 | 判断 |
|---|---|---|---|---|
| 表・llama-bench の形式・つなぎ（#46・#56・#60・#61 約 360 行＋保存へのつなぎ） | llama-bench は入力 0 件で効果なし。表は本文の 1 割にあるが、**同じ効果は本文の取り出しで表を残す 1 行で得られた**（NVIDIA の記事で、取れる数値が仕様の断片 5 個 → ベンチマークの結果 8 個。LLM が表を読む） | 規則だけなので軽いが、保存・検索の部品が前提 | 1 行で同じ効果 ≫ 360 行以上 | **1 行の方を採る**（feat/body-tables）。部品は入れない |
| 表の見出しの行を候補に添える（私の試し・十数行） | 同じ記事で効果なし（行の名前で意味が通じる表だった） | 軽い | 効果ゼロ | 入れない |
| HTML の表の座標（#54 約 180 行） | ハブは HTML を保存しない。保存すると容量が増える | 保存の容量 | 低い | 入れない |
| 原文の位置・測定の表・正本の確認・検索（#44・#45・#47・#53 約 550 行＋DB 80 行） | 結び付けの誤りを減らす働きは、#62・#63 の根拠の範囲の判定（numeric.ground_cond・約 30 行）が位置を保存せずに行っている。根拠の引用は主張（claims）に既にある | 新しい表・移行・サービス | 低い（30 行で主な効果を得ている） | 入れない（位置を画面で見せる必要が出たら再評価） |
| 曖昧な条件だけ LLM に候補の番号を選ばせる（#48 約 80 行） | 調査の案 3（cascade）。効果は「根拠の範囲で落ちた条件の数」と正解データしだい | 呼び出しが落ちた分だけ増える | 未測定 | 保留（正解データができたら、落ちる割合と正解率を測って判断） |
| 取り出し直しの省略・失効・ブロックの差分・候補の契約（#49・#55・#59・#60 約 400 行） | 取り出し直しの最適化。今の量（1 日数十〜数百記事）では不要 | 重い | 低い | 入れない |
| MeasEval の科学論文の診断（#57・#58 .mjs） | ニュースのハブの目的外 | — | なし | 入れない |


## 8. 守ること
- QNAP は軽い CPU の処理だけ。重い解析（PDF・画像の表・LLM）は ControlDeck のゲートウェイ。
- 機密は外へ送らない。区分（scopes）を守る（測定・条件の表にも sensitivity）。
- LLM の割り当て・夜の枠を増やさない。重いモデル・ライブラリを起動のときに自動で入れない。
- 画面の既定・権限・運用の決まりを変えない。
- 既存のデータを消さない・無条件に上書きしない。取り出し直しは版で管理し、段階的に。
- 既存の試験を先に広げる。新しい試験は目的と根拠を docstring に書く。
