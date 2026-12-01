"""知識の正本の土台（計画 N2）: 分野ごとの DB・公開と金庫の分離・入口（intake）・スコープつきの読み出し。

- registry … 分野の一覧と状態（常駐・索引のみ・休止）。設定は data/knowledge/shards.json
- shardstore … 分野 1 つの DB（索引 index.sqlite3 と本体 body.sqlite3）の形と、読み書きの SQL（書き込みは intake だけが呼ぶ）
- pool … 開いている DB の持ち主（本体は要るときだけ開き、LRU で閉じる）
- intake … 知識への書き込みの唯一の入口（policy をここで一度だけ決める）
- guard … 金庫の資料を Noesis の LLM（外部）へ送らないための検査
- access … スコープ（公開だけ／金庫も）つきの検索・読み出し・配り（/changes）
ニュースの表（news_items など）と Things・辺は今の DB のまま。ここはニュース以外の資料の器。
"""
