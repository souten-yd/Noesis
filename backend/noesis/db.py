"""ニュースの専用 DB（data_dir/news/news.sqlite3）。本体の DB・知識基盤の DB とは別のファイル。

- 記事・操作・全文検索（FTS5）・まとめを持つ。ニュースの量（最大 5 万件）と作り直しやすさのため、本体の移行（Alembic）に載せない。
- 知識基盤（app/knowledge/store.py）に倣い、開くとき表・索引を作り（冪等）、後から足した列はそのファイルを最初に開いたとき 1 回足す。
- user_id は整数のまま持つ（本体の users への外部キーは張らない。ファイルをまたぐ制約は作らない）。
  利用者は削除されない（無効にするだけ）ので、行の掃除は要らない。存在しない利用者の行は、その人の id で引かない限り誰にも見えない。
- 同期の SQLAlchemy。async から呼ぶときは asyncio.to_thread を使う（AGENTS.md 絶対ルール 9）。
"""
from __future__ import annotations

import json

import logging
import os
import threading
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint, create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from noesis import timeutil
from noesis.config import data_dir

logger = logging.getLogger("noesis.db")


class Base(DeclarativeBase):
    pass


utcnow = timeutil.utcnow


class NewsItem(Base):
    """ニュースの専門ページの記事（アーカイブ。ふだんは消さない）。同じ url は 1 行（更新だけ）。
    kind は release・news・model・event・forum・reddit（後から social などを足せる）。
    user_id は event のときだけ宛先（他は NULL＝全員）。全文検索の仮想表 news_items_fts は app/news/fts.py。"""

    __tablename__ = "news_items"
    # user_id・dup_of は 99% 以上が NULL。全行の索引だと「IS NULL」の条件にも SQLite が索引を選び、published_at の新しい順の LIMIT が全表走査になる
    # （一覧・ホームが 100 ms 超。2026-12-02 実測）。NULL でない行だけの部分索引にして、NULL の条件では選ばれないようにする
    __table_args__ = (Index("ix_news_items_user_id", "user_id", sqlite_where=text("user_id IS NOT NULL")),
                      Index("ix_news_items_dup_of", "dup_of", sqlite_where=text("dup_of IS NOT NULL")),
                      # kind 単独の索引は、記事の過半が同じ kind（news）で、kind = 'news' の一覧が全件を拾って並べ直した（60 ms）。新しい順を同じ索引で引ける形にする
                      Index("ix_news_items_kind_pub", "kind", "published_at"),
                      # 保持の段下げ（retention.py）が「分野・段・古さ」で対象を引く。既にあるファイルには _LATE_INDEX_SQL が足す
                      Index("ix_news_items_retain", "store_focus", "store_level", "published_at"))

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(120))
    source_key: Mapped[str] = mapped_column(String(200), index=True)
    title: Mapped[str] = mapped_column(String(400))
    url: Mapped[str] = mapped_column(String(1000), unique=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    image_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # 話題の語の JSON 配列（日本語をそのまま持つので LIKE で絞れる。ensure_ascii=False で書く）
    topics: Mapped[str] = mapped_column(Text, default="[]")
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 一言要約（LLM。任意）。空なら使わない
    gist: Mapped[str] = mapped_column(Text, default="")
    # 記事のページから画像を取ろうとした印（取れなくても True。再試行しない）。app/news/images.py
    image_tried: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # 英語の抜粋の日本語訳（LLM。2026-11-23 利用者「英語のニュースは日本語に訳して概要を記載」）。空なら訳していない。題は訳さない
    summary_ja: Mapped[str] = mapped_column(Text, default="")
    # 下ごしらえ（app/news/prep.py）が付けた、画像生成のための英語の短い描写。空なら無い
    img_prompt: Mapped[str] = mapped_column(Text, default="", server_default="")
    # 下ごしらえの試行の回数（失敗のたびに +1。PREP_DONE なら済み。3 回で諦めて次の取得でも送らない）
    prep_tries: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 重複の除去（app dedup.py）: 正規化した URL・取得元の GUID・題＋抜粋の SimHash（符号つき 64bit）・代表の記事の id（NULL なら自分が代表）
    canon_url: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    guid: Mapped[str] = mapped_column(String(500), default="", server_default="")
    simhash: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    dup_of: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 要素の取り出し（entities.py）の版。0 なら未（夜の後回しの仕事が拾う）。下ごしらえと同じ 1 回の呼び出しで取り出したら EXTRACT_VERSION が入る
    extract_v: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 数値パス（numeric.py）の済みの印: 1＝題・抜粋で済み／2＝本文で済み
    num_v: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 測定の取り出し（measure_job.py・規則）の済みの印: 1＝題・抜粋で済み／2＝本文で済み。numeric（LLM）の num_v とは別（二重に印を使わない）
    meas_v: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 画像が ControlDeck の生成物（artifacts.py）に差し替えられた印。画面に「AI 生成のイメージ」を出す
    image_ai: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # 本文の取り出し（bodies.py）: 0 未・1 取れた（news_body に圧縮した本文）・2 取れない（理由は news_body.reason。二度と試さない）
    body_state: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 1 年より古い記事の抜粋を圧縮して news_cold へ移した印（summary は空。索引からは抜粋を外す）
    cold: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 保持の段（retention.py。古くなった記事を消さずに縮める）: 0 全部／1 本文の訳と画像の描写を手放す／2 本文も手放す（題・要約・要素は残る）／3 題・URL・日付だけ。上げ戻さない
    store_level: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # 保持の分野: 0 未判定（新しい記事。古くなる前に判定する）／1 一般／2 重点分野（情報源の分類・チャンネルで判定。段下げが遅い）
    store_focus: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class NewsBody(Base):
    """記事の本文（Trafilatura で取り出したもの）を Zstandard で圧縮した BLOB。細かいファイルを作らず DB の中に持つ。
    state=1 なら body に圧縮した本文（raw_len は圧縮前のバイト数）。state=2 なら取れなかった理由（reason）だけで、二度と試さない。"""

    __tablename__ = "news_body"
    __table_args__ = {"sqlite_with_rowid": False}
    item_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    state: Mapped[int] = mapped_column(Integer, default=1)
    body: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    raw_len: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(String(40), default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class NewsCold(Base):
    """古い記事の抜粋（summary）を Zstandard で圧縮したもの。raw_len は圧縮前のバイト数（診断の「圧縮の効果」用）。"""

    __tablename__ = "news_cold"
    __table_args__ = {"sqlite_with_rowid": False}
    item_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    z: Mapped[bytes] = mapped_column(LargeBinary)
    raw_len: Mapped[int] = mapped_column(Integer, default=0)


class NewsTr(Base):
    """記事の機械翻訳（translate.py。原文の列は触らず、別の表に持つ。エンジン・版・時刻つき＝良いエンジンで訳し直せる）。1 記事 1 行。
    kind: mt（軽いエンジン＝QuickMT）・hq（ControlDeck の高品質の訳。軽いエンジンで上書きしない）・ja（日本語の記事。訳さない印だけ）。
    summary_state: ''（概要は訳さない・不要）・wait（LLM の下ごしらえを待っている）・done。body_ja は検査に落ちた文が原文のまま入る（先頭に「〔未訳〕」）。
    全文検索の索引（searchindex）は、この表の題・概要・本文を日本語の問いで引くために入れる（トリガーで追う）。"""

    __tablename__ = "news_translation"
    item_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(4), default="mt")
    engine: Mapped[str] = mapped_column(String(80), default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    title_ja: Mapped[str] = mapped_column(Text, default="")
    summary_ja: Mapped[str] = mapped_column(Text, default="")
    summary_src: Mapped[str] = mapped_column(String(8), default="")
    summary_state: Mapped[str] = mapped_column(String(6), default="")
    body_ja: Mapped[str] = mapped_column(Text, default="")
    n_units: Mapped[int] = mapped_column(Integer, default=0)
    n_fail: Mapped[int] = mapped_column(Integer, default=0)


class NewsTrCache(Base):
    """訳した文の覚え（文ごとのキャッシュ）。h = エンジンの版＋印に置き換えた原文の hash。ja は印のまま（戻す前）の訳。同じ文（配信記事・重複）は訳さない。"""

    __tablename__ = "news_tr_cache"
    __table_args__ = {"sqlite_with_rowid": False}
    h: Mapped[str] = mapped_column(String(24), primary_key=True)
    ja: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class NewsMeta(Base):
    """検索の索引の状態などの小さな値（search_v・search_cursor・search_hi）。"""

    __tablename__ = "news_meta"
    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class NewsAction(Base):
    """利用者が記事にした操作（open・like・dislike・hide・star）。好みの計算の元。1 人・1 記事・1 種類で 1 行（時刻だけ更新）。"""

    __tablename__ = "news_actions"
    __table_args__ = (UniqueConstraint("user_id", "item_id", "action", name="uq_news_action"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(ForeignKey("news_items.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(16))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class NewsDigest(Base):
    """日刊・週刊のまとめ。period=daily/weekly、day はその日（週刊は週の初めの月曜）の YYYY-MM-DD。同じ（period, day）は 1 行（作り直しで置き換え）。
    fallback=True は LLM を使えず作った「見出しの一覧」。error はそのときの理由（LLM で作れたときは空）。"""

    __tablename__ = "news_digests"
    __table_args__ = (UniqueConstraint("period", "day", name="uq_news_digest"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    period: Mapped[str] = mapped_column(String(8))
    day: Mapped[str] = mapped_column(String(10), index=True)
    body: Mapped[str] = mapped_column(Text, default="")
    item_ids: Mapped[str] = mapped_column(Text, default="[]")
    model: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    error: Mapped[str] = mapped_column(Text, default="")
    fallback: Mapped[bool] = mapped_column(Boolean, default=False)


class Entity(Base):
    """物（モデル・ソフトウェア・組織・人・技術・製品・ゲーム・制度・場所）。key は表記ゆれを寄せた正規化のキー（entities.normalize_key）で、1 つの key は 1 行。
    name は最初に見えた表示名、type は最初の種類（other だった物は、より具体的な種類が出たら更新）。article_count は article_entities の数（保存のたびに数え直す）。"""

    __tablename__ = "entities"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(200), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(16), index=True, default="other")
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    article_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", index=True)
    # 機密の区分（kg.py）: 公開の文書に出たことがある物は public。機密の文書だけから作られた物は confidential（AI_USE は local_only 以上）
    sensitivity: Mapped[str] = mapped_column(String(12), default="public", server_default="public")
    ai_use: Mapped[str] = mapped_column(String(12), default="allowed", server_default="allowed")


class EntityAlias(Base):
    """物の別名（正規化のキーは同じだが、表記が違うもの。例: "GPT-4o" と "GPT 4o"）。"""

    __tablename__ = "entity_aliases"
    __table_args__ = (UniqueConstraint("entity_id", "alias", name="uq_entity_alias"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"))
    alias: Mapped[str] = mapped_column(String(200))


class ArticleEntity(Base):
    """記事 × 物。記事が消えれば一緒に消える。"""

    __tablename__ = "article_entities"

    article_id: Mapped[int] = mapped_column(ForeignKey("news_items.id", ondelete="CASCADE"), primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True, index=True)


class Claim(Base):
    """記事が述べる個々の事実（facts）。ai_extracted=True は LLM が取り出したもの（確かめた事実ではない。画面に「AI の取り出し」の印を出す）。
    source_article_id は出どころの記事（いまは取り出した記事と同じ。重複の代表へ寄せるのは後の段）。"""

    __tablename__ = "claims"

    id: Mapped[int] = mapped_column(primary_key=True)
    # ニュース以外の文書（v0.5 の documents）から作った主張は article_id が NULL で document_id だけ（既存の DB は _rebuild_claims で NULL を許す形へ 1 回だけ作り直す）
    article_id: Mapped[int | None] = mapped_column(ForeignKey("news_items.id", ondelete="CASCADE"), nullable=True, index=True)
    entity_id: Mapped[int | None] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(16), default="other")
    text: Mapped[str] = mapped_column(Text, default="")
    value: Mapped[str] = mapped_column(String(120), default="")
    source_article_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model: Mapped[str] = mapped_column(String(200), default="")
    prompt_version: Mapped[str] = mapped_column(String(16), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ai_extracted: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # 主張が述べる日付の既定は記事の公開日（取り出しのとき入れる。古い行は NULL＝出どころの文書の日付を使う）
    stated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 数値の測定の条件（JSON: model・quant・hw・engine・ctx・version。bench.py）。空は条件の記載なし（古い行）
    cond: Mapped[str] = mapped_column(Text, default="", server_default="")
    # 出どころの文書（documents）と、そこから引き継いだ機密の区分（kg.inherit）。根拠は evidences を複数持てる
    document_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    sensitivity: Mapped[str] = mapped_column(String(12), default="public", server_default="public")
    ai_use: Mapped[str] = mapped_column(String(12), default="allowed", server_default="allowed")
    # 知識の項目の状態と鮮度（計画 §12。Atlas の本の項目。ニュースの主張は既定のまま）: status＝confirmed・unverified・outdated・disputed・wrong（wrong だけ既定で隠す）
    # rank＝preferred・normal・deprecated（Wikidata と同じ意味）。as_of＝本の刊行年。reason＝理由の符号。checks＝確かめの記録と状態の変更の履歴（JSON の配列。消さずに足す）
    status: Mapped[str] = mapped_column(String(12), default="unverified", server_default="unverified")
    rank: Mapped[str] = mapped_column(String(12), default="normal", server_default="normal")
    as_of: Mapped[int | None] = mapped_column(Integer, nullable=True)
    valid_from: Mapped[str] = mapped_column(String(10), default="", server_default="")
    valid_to: Mapped[str] = mapped_column(String(10), default="", server_default="")
    superseded_by: Mapped[str] = mapped_column(String(120), default="", server_default="")
    reason: Mapped[str] = mapped_column(String(24), default="", server_default="")
    confidence: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    evidence_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    independent_book_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    checks: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")


class Measurement(Base):
    """1 つの数値の測定（MEASUREMENT 2.2）。既存の claims は変更しない加算の表。
    条件は measurement_conds に疎に持つ。claims は作り直されることがあるので claim_id は外部キーにしない。"""

    __tablename__ = "measurements"
    __table_args__ = (Index("ix_measure_entity_metric", "entity_id", "metric_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    doc_hash: Mapped[str] = mapped_column(String(64), default="", server_default="")
    claim_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    entity_id: Mapped[int | None] = mapped_column(ForeignKey("entities.id", ondelete="SET NULL"), nullable=True)
    subject_text: Mapped[str] = mapped_column(Text, default="")
    metric_id: Mapped[str] = mapped_column(String(80), default="")
    metric_text: Mapped[str] = mapped_column(Text, default="")
    value: Mapped[float] = mapped_column(Float)
    value_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_text: Mapped[str] = mapped_column(Text, default="")
    unit: Mapped[str] = mapped_column(String(40), default="")
    unit_text: Mapped[str] = mapped_column(String(80), default="")
    stat: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown")
    method: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown")
    scenario: Mapped[str] = mapped_column(String(20), default="unknown", server_default="unknown")
    measured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sensitivity: Mapped[str] = mapped_column(String(12), default="public", server_default="public")
    ai_use: Mapped[str] = mapped_column(String(12), default="allowed", server_default="allowed")
    span_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    span_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    block_id: Mapped[str] = mapped_column(String(80), default="", server_default="")
    extractor: Mapped[str] = mapped_column(String(40), default="")
    confidence: Mapped[str] = mapped_column(String(12), default="none", server_default="none")
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active")
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MeasurementCond(Base):
    """測定の条件（MEASUREMENT 2.2）。書かれている欄だけ行を持つ（疎）。位置の無い移行分は「確定」に使わない。"""

    __tablename__ = "measurement_conds"
    __table_args__ = (UniqueConstraint("measurement_id", "key", name="uq_measure_cond_key"),
                      Index("ix_measure_cond_lookup", "key", "value_norm"))

    id: Mapped[int] = mapped_column(primary_key=True)
    measurement_id: Mapped[int] = mapped_column(ForeignKey("measurements.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(40))
    value_text: Mapped[str] = mapped_column(Text, default="")
    value_norm: Mapped[str] = mapped_column(String(200), default="")
    scope: Mapped[str] = mapped_column(String(20), default="explicit", server_default="explicit")
    span_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    span_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extractor: Mapped[str] = mapped_column(String(40), default="")
    confidence: Mapped[str] = mapped_column(String(12), default="none", server_default="none")


class MeasurementConflict(Base):
    """同じ測定の同じ欄に違う値が出た記録（MEASUREMENT 2.7）。黙って上書きせず、その欄は確定させない。"""

    __tablename__ = "measurement_conflicts"

    id: Mapped[int] = mapped_column(primary_key=True)
    measurement_id: Mapped[int] = mapped_column(ForeignKey("measurements.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(40))
    value_a: Mapped[str] = mapped_column(Text, default="")
    value_b: Mapped[str] = mapped_column(Text, default="")
    extractor_a: Mapped[str] = mapped_column(String(40), default="")
    extractor_b: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Document(Base):
    """文書（統合ナレッジ基盤の正本の単位。ARCHITECTURE 3 章・ControlDeck の PLAN-integrated-knowledge 4 章）。種類 kind は kg.DOC_KINDS。
    ident は正規化した識別子（kg.normalize_ident: url:・doi:・arxiv:・repo:（リポジトリ＋SHA）・patent:・standard:）で 1 つだけ。
    sensitivity（public・confidential）と ai_use（allowed・local_only・prohibited）は、この文書から作った主張・関係・カードへ引き継ぐ。ニュースの記事は news_documents で対応づける。"""

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))
    ident: Mapped[str] = mapped_column(String(1100), unique=True)
    title: Mapped[str] = mapped_column(String(400), default="")
    url: Mapped[str] = mapped_column(String(1000), default="")
    source: Mapped[str] = mapped_column(String(120), default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    version: Mapped[str] = mapped_column(String(64), default="")
    sensitivity: Mapped[str] = mapped_column(String(12), default="confidential", server_default="confidential")
    ai_use: Mapped[str] = mapped_column(String(12), default="local_only", server_default="local_only")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # 保存の段（v0.7。docstore.py）: 0 発見（URL・題・日付・ID だけ）・1 概要・書誌・2 本文・3 物・主張・関係・4 詳しい分析。昇格の理由と時刻は最後の 1 回（履歴は document_promotions）
    tier: Mapped[int] = mapped_column(Integer, default=1, server_default="1", index=True)
    tier_reason: Mapped[str] = mapped_column(String(160), default="", server_default="")
    tier_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    abstract: Mapped[str] = mapped_column(Text, default="", server_default="")
    meta: Mapped[str] = mapped_column(Text, default="", server_default="")      # JSON（著者・引用の数・DOI・量子化の種類など。connector ごと）
    connector: Mapped[str] = mapped_column(String(40), default="", server_default="")


class DocumentAlias(Base):
    """文書の別の識別子（論文の DOI・arXiv ID・OpenAlex ID・Semantic Scholar ID は同じ論文を指す）。docstore.upsert が同じ論文を 1 件にまとめるのに使う。"""

    __tablename__ = "document_aliases"

    ident: Mapped[str] = mapped_column(String(1100), primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)


class DocumentPromotion(Base):
    """段の昇格の記録（理由・時刻）。上げるだけで、下げない。"""

    __tablename__ = "document_promotions"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    from_tier: Mapped[int] = mapped_column(Integer)
    to_tier: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(160), default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DocumentLink(Base):
    """文書どうしの辺（論文の引用 cites など）。物どうしの relationships とは別（文書は物ではない）。"""

    __tablename__ = "document_links"
    __table_args__ = (UniqueConstraint("src_id", "dst_id", "type", name="uq_document_links"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    src_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    dst_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(16), default="cites")
    source: Mapped[str] = mapped_column(String(40), default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MetricPoint(Base):
    """数値の時系列（Metric）。物（subject: 例 repo:owner/name）・指標・値・単位・時刻・出どころ・条件。同じ（物・指標・時刻・出どころ・条件）は 1 点。"""

    __tablename__ = "metric_points"
    __table_args__ = (UniqueConstraint("subject", "metric", "at", "source", "cond", name="uq_metric_points"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    subject: Mapped[str] = mapped_column(String(300))
    metric: Mapped[str] = mapped_column(String(60))
    value: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(20), default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(40), default="")
    cond: Mapped[str] = mapped_column(String(200), default="")      # 条件（例 window=1d）
    document_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class NewsDocument(Base):
    """ニュースの記事 → 文書の対応（既存の news_items を壊さずに documents へ結ぶ。重複した記事は同じ文書を指す）。kg.sync_documents が冪等に作る。"""

    __tablename__ = "news_documents"

    news_item_id: Mapped[int] = mapped_column(ForeignKey("news_items.id", ondelete="CASCADE"), primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)


class Evidence(Base):
    """主張・関係の根拠。文書の中の位置（文字の範囲 start〜end・ページ page。分かるときだけ）と、引用の短い原文 quote・その hash。
    claim_id か relationship_id のどちらかに付く（1 つの主張・関係が根拠を複数持てる）。grounded は原文に照合できたか、confidence はその根拠の確かさ。"""

    __tablename__ = "evidences"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    claim_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    relationship_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quote: Mapped[str] = mapped_column(String(300), default="")
    quote_hash: Mapped[str] = mapped_column(String(64), default="")
    grounded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    confidence: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    # 根拠の段階（extract.quote_tier）: exact（原文の引用に一致）・paraphrase（言い換え）・none（無し）。古い行は ""（grounded で読み替える）
    tier: Mapped[str] = mapped_column(String(10), default="", server_default="")
    # Atlas の根拠の形（計画 §12.1）: kind＝quote・other_book・wiki・standard、stance＝support・contradict、ref＝出どころ（他の本の識別子・規格番号・URL）、quote_modern＝現代語の層の同じ範囲
    kind: Mapped[str] = mapped_column(String(12), default="quote", server_default="quote")
    stance: Mapped[str] = mapped_column(String(10), default="support", server_default="support")
    ref: Mapped[str] = mapped_column(String(200), default="", server_default="")
    quote_modern: Mapped[str] = mapped_column(String(300), default="", server_default="")
    # 全文での一括の判定（analysis.py の③）: yes・partial・no。"" は判定していない（①だけ・判定の失敗・判定を切にした取り出し）。確かさへの効かせ方は rel_quality.verdict_conf
    verdict: Mapped[str] = mapped_column(String(8), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Relationship(Base):
    """物どうしの関係。type は kg.REL_TYPES。directed=False（co_occurs・competes・contradicts）は subject_id < object_id にそろえる。同じ（主語・目的語・型）は 1 行。
    status: extracted（原文に引用で照合できた AI の取り出し）・inferred（根拠の照合が無い推測。確かさは低く、確定にしない）・statistical（一緒に出る集計）・confirmed（人が根拠つきで確認）。
    activity_*（W3C PROV の最小）は、最後に生成した活動の model・版・人。stat_ratio は co_occurs の期待値の比。sensitivity・ai_use は根拠の文書から引き継ぐ。"""

    __tablename__ = "relationships"
    __table_args__ = (UniqueConstraint("subject_id", "object_id", "type", name="uq_relationship"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"))
    object_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(12))
    directed: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(12), default="inferred")
    evidence_count: Mapped[int] = mapped_column(Integer, default=0)
    stat_n: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    stat_ratio: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    first_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activity_model: Mapped[str] = mapped_column(String(200), default="")
    activity_version: Mapped[str] = mapped_column(String(16), default="")
    activity_by: Mapped[str] = mapped_column(String(80), default="")
    sensitivity: Mapped[str] = mapped_column(String(12), default="public", server_default="public")
    ai_use: Mapped[str] = mapped_column(String(12), default="allowed", server_default="allowed")


# 地図の段ごとのまとめ取り（neighbors）は、物から出る辺・入る辺を確かさの順に上限つきで読む
Index("ix_rel_subject", Relationship.subject_id, Relationship.confidence)
Index("ix_rel_object", Relationship.object_id, Relationship.confidence)
Index("ix_rel_type", Relationship.type)
# 次数・最後の辺の日時を索引だけで数える（v0.6。点の次数を返す・ハブを見分ける）。既にあるファイルには _LATE_INDEX_SQL が足す
Index("ix_rel_subj_deg", Relationship.subject_id, Relationship.sensitivity, Relationship.last_at)
Index("ix_rel_obj_deg", Relationship.object_id, Relationship.sensitivity, Relationship.last_at)


class ConceptDict(Base):
    """概念の辞書の 1 行（Wikipedia のダンプから作る。計画 §14）。entities（type=concept）に 1 対 1。QID・英語版の題・冒頭の定義・出典の URL・as_of・ライセンス・分野の候補を持つ。
    定義と URL は CC BY-SA 4.0（出典つき・手元での利用）。別名は entity_aliases に入れる。"""

    __tablename__ = "concept_dict"

    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)
    qid: Mapped[str] = mapped_column(String(20), default="", index=True)
    en_title: Mapped[str] = mapped_column(String(255), default="")
    definition: Mapped[str] = mapped_column(Text, default="")
    source_url: Mapped[str] = mapped_column(String(500), default="")
    page_id: Mapped[int] = mapped_column(Integer, default=0)
    as_of: Mapped[str] = mapped_column(String(8), default="")
    license: Mapped[str] = mapped_column(String(24), default="")
    fields: Mapped[str] = mapped_column(Text, default="[]")      # 分野の候補（atlas の分野・小分野の符号の JSON の配列）


class EntityNote(Base):
    """利用者のメモ（物ごと）。AI の部分（entity_cards）とは別の表に持ち、再分析・カードの作り直しでは触れない。保存は即時。"""

    __tablename__ = "entity_notes"

    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)
    body: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[int] = mapped_column(Integer, default=0)


class EntityCard(Base):
    """知識カードの AI の部分（概要）。sig は概要を作ったときの材料の指紋（変化があったときだけ作り直す）。tried_sig・tries は、作れなかった材料の指紋と失敗の回数（同じ材料では 3 回で諦める）。古い概要は、新しいものが作れるまで残す。"""

    __tablename__ = "entity_cards"

    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(200), default="")
    sig: Mapped[str] = mapped_column(String(40), default="")
    tried_sig: Mapped[str] = mapped_column(String(40), default="")
    tries: Mapped[int] = mapped_column(Integer, default=0)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Things の脳（2026-11-25）: 1 行の定義・今の状態（official・experimental・deprecated・unknown）・未解決の問い・反対の見方（JSON の文字列の配列）。材料に無い事実は検査で捨てる
    definition: Mapped[str] = mapped_column(Text, default="", server_default="")
    state: Mapped[str] = mapped_column(String(12), default="", server_default="")
    questions: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    opposing: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")


class Community(Base):
    """主題のまとまり（夜に関係から計算。things_graph.communities）。public の物だけで計算する（機密の物は入れない）。top_ids は代表の物の id（JSON の配列・次数の多い順）。"""

    __tablename__ = "communities"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    rep_id: Mapped[int] = mapped_column(Integer, default=0)
    top_ids: Mapped[str] = mapped_column(Text, default="[]")
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EntityCommunity(Base):
    __tablename__ = "entity_communities"

    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)
    community_id: Mapped[int] = mapped_column(Integer, index=True)


class EntityUsage(Base):
    """点（Things）の使われ方の日ごとの集計（地図の大きさ＝重要度の材料）。kind: search＝検索で当たった回数・card＝カードを開いた回数。メモリで数え、まとめ書きで足す。"""

    __tablename__ = "entity_usage_daily"

    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True, index=True)
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    n: Mapped[int] = mapped_column(Integer, default=0)


class MapLayout(Base):
    """全体の地図の保存した座標（夜に ForceAtlas2 で計算。mapgrav.py）と重要度（0〜1）。public の物だけ。版は news_meta の map_layout_ver。"""

    __tablename__ = "map_layout"

    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)
    x: Mapped[float] = mapped_column(Float, default=0.0)
    y: Mapped[float] = mapped_column(Float, default=0.0)
    importance: Mapped[float] = mapped_column(Float, default=0.0)


class MapLayoutMeteor(Base):
    """全体の地図の「流星」の座標と丸の大きさの元（0〜1。次数が主）。夜に決まった式で計算（mapgrav.meteor_layout）。銀河の map_layout とは別の表（互いの座標を壊さない）。"""

    __tablename__ = "map_layout_meteor"

    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)
    x: Mapped[float] = mapped_column(Float, default=0.0)
    y: Mapped[float] = mapped_column(Float, default=0.0)
    importance: Mapped[float] = mapped_column(Float, default=0.0)


class MentionCandidate(Base):
    """リンクされていない言及: 物の名前・別名が記事の題・抜粋に出ているのに article_entities に無い記事（夜に計算）。status: candidate・confirmed（押して確定）・dismissed（違う）。"""

    __tablename__ = "mention_candidates"
    __table_args__ = (UniqueConstraint("entity_id", "article_id", name="uq_mention"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"))
    article_id: Mapped[int] = mapped_column(ForeignKey("news_items.id", ondelete="CASCADE"), index=True)
    matched: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(10), default="candidate")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EntityMerge(Base):
    """物の名寄せの記録（entity_merge.py）。loser を winner へ寄せた 1 回ぶん。snapshot は元に戻すための JSON（loser の行・別名・記事・主張・関係・根拠・集計の移動）。
    mode: auto（規則だけで確かなもの）・wikidata（同じ QID）・llm（LLM の判断）・confirmed（管理者が確定。古い記録）。undone_at があれば元に戻した後。loser_key は、あとで同じ表記が取り出されたとき winner へ寄せるための鍵。"""

    __tablename__ = "entity_merges"

    id: Mapped[int] = mapped_column(primary_key=True)
    winner_id: Mapped[int] = mapped_column(Integer, index=True)
    loser_id: Mapped[int] = mapped_column(Integer, index=True)
    loser_key: Mapped[str] = mapped_column(String(200), index=True)
    loser_name: Mapped[str] = mapped_column(String(200), default="")
    mode: Mapped[str] = mapped_column(String(10), default="auto")
    reason: Mapped[str] = mapped_column(String(40), default="")
    snapshot: Mapped[str] = mapped_column(Text, default="{}")
    basis: Mapped[str] = mapped_column(Text, default="", server_default="")      # 寄せた根拠（JSON。段ごと: Wikidata の QID・LLM の確かさと理由）。画面の一覧用の短い形
    merged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MergeCandidate(Base):
    """名寄せの候補（迷うもの。管理者が確定する）。lo_id < hi_id で 1 組 1 行。status: candidate・dismissed（違う。作り直しても戻らない）・merged（寄せた）。
    reason: rule_type（規則では同じだが種類が違う）・rule_paren（括弧を除くと同じ）・cross_script（日本語と英語の表記。同じ出来事の記事に別々に出る）。"""

    __tablename__ = "merge_candidates"
    __table_args__ = (UniqueConstraint("lo_id", "hi_id", name="uq_merge_candidate"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    lo_id: Mapped[int] = mapped_column(Integer)
    hi_id: Mapped[int] = mapped_column(Integer, index=True)
    reason: Mapped[str] = mapped_column(String(20), default="")
    score: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(10), default="candidate")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EntityWikidata(Base):
    """物ごとの Wikidata の照合の結果（auto_resolve.py・wikidata.py。夜の仕事）。status: linked（QID を付けた）・none（該当なし）・ambiguous（候補が複数で決まらない）。
    qid・正式名（日本語・英語）・別名（JSON の配列）・短い説明は、同じ QID の物の自動の寄せと、カードの定義の材料に使う。none・ambiguous は一定の日数のあと照合し直す。"""

    __tablename__ = "entity_wikidata"

    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(String(10), default="none", index=True)
    qid: Mapped[str] = mapped_column(String(16), default="", index=True)
    label_ja: Mapped[str] = mapped_column(String(200), default="")
    label_en: Mapped[str] = mapped_column(String(200), default="")
    aliases: Mapped[str] = mapped_column(Text, default="[]")
    description: Mapped[str] = mapped_column(String(300), default="")
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WikidataCache(Base):
    """Wikidata の問い合わせの結果の覚え（同じ問いを 1 秒 1 回の枠で繰り返さない）。key は "s:<言語>:<正規化した名前>"（検索）か "e:<QID>"（実体）。value は JSON。見つからなかった結果も覚える。"""

    __tablename__ = "wikidata_cache"

    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ResolveJudgement(Base):
    """名寄せの LLM の判断の記録（auto_resolve.py）。lo_id < hi_id で 1 組 1 行。verdict: same・different・unsure。same でも確かさが低ければ寄せず、この行だけ残す（同じ組を毎晩聞かない）。"""

    __tablename__ = "resolve_judgements"
    __table_args__ = (UniqueConstraint("lo_id", "hi_id", name="uq_resolve_judgement"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    lo_id: Mapped[int] = mapped_column(Integer)
    hi_id: Mapped[int] = mapped_column(Integer, index=True)
    verdict: Mapped[str] = mapped_column(String(10), default="unsure")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    reason: Mapped[str] = mapped_column(String(300), default="")
    model: Mapped[str] = mapped_column(String(120), default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EntityRetirement(Base):
    """機械の除外（thing_filter）で外した物の記録（名前・種類・理由・記事・主張・関係の数）。外した物は戻さない（規則をゆるめて取り出し直す）。診断で数を見る。"""

    __tablename__ = "entity_retirements"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    key: Mapped[str] = mapped_column(String(200), default="", index=True)
    type: Mapped[str] = mapped_column(String(16), default="other")
    reason: Mapped[str] = mapped_column(String(20), default="")
    article_count: Mapped[int] = mapped_column(Integer, default=0)
    claim_count: Mapped[int] = mapped_column(Integer, default=0)
    relation_count: Mapped[int] = mapped_column(Integer, default=0)
    retired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class NewsFetchLog(Base):
    """取得の履歴（ソースごと・1 回ごと。直近 200 回まで、古いものは消す）。画面「取得先の管理」の実績・成功率・履歴の元（app/news/fetchlog.py）。
    status は HTTP の状態（取れた = 200・失敗は読み取れた値。分からなければ NULL）。count は取れた記事の数、new は新着（初めて保存した記事）の数。"""

    __tablename__ = "news_fetch_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_key: Mapped[str] = mapped_column(String(600), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
    new: Mapped[int] = mapped_column(Integer, default=0)
    ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    skipped: Mapped[str] = mapped_column(Text, default="")


class AnaCount(Base):
    """分析の集計の表（analytics.py）: 記事の数。日ごと（grain=d）・時間ごと（grain=h）に、分け方（dim）ごとの数。
    t は地域の時刻の文字（日は YYYY-MM-DD、時間は YYYY-MM-DD HH）。n は記事の数、indep は近い重複を除いた数、img は画像のある記事の数。"""

    __tablename__ = "ana_count"
    __table_args__ = {"sqlite_with_rowid": False}
    grain: Mapped[str] = mapped_column(String(1), primary_key=True)
    dim: Mapped[str] = mapped_column(String(8), primary_key=True)
    t: Mapped[str] = mapped_column(String(13), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    lang: Mapped[str] = mapped_column(String(2), primary_key=True)
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    n: Mapped[int] = mapped_column(Integer, default=0)
    indep: Mapped[int] = mapped_column(Integer, default=0)
    img: Mapped[int] = mapped_column(Integer, default=0)
    # 発表から取得までの遅れ（秒）。0〜48 時間に収まる記事だけ（lag_n 件）。lag_fast は 1 時間以内の件数（新着の傾向 7.5）
    lag_sum: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    lag_n: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lag_fast: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class AnaTerm(Base):
    """記事に出た語の数（時間ごと × 取得先 × 分け方）。昨日と今日の分だけ。日ごとの数・独立した出どころの数は、読むときにここから数える（analytics.py）。
    主キーは「1 本の記事の語が隣り合う」並び。語を先に置くと、記事 1 本の語が別々のページに散り、保存のたびに語の数だけページを書き直していた。
    label は表示の表記（最後に見た表記）。機械ごとに記事から作る表で、同期しない（名前の fts は、前の版にも同期の対象外と分からせる印。replication.EXCLUDE）。"""

    __tablename__ = "ana_fts_term"
    __table_args__ = {"sqlite_with_rowid": False}
    t: Mapped[str] = mapped_column(String(13), primary_key=True)
    source_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    lang: Mapped[str] = mapped_column(String(2), primary_key=True)
    channel: Mapped[str] = mapped_column(String(30), primary_key=True)
    term: Mapped[str] = mapped_column(String(80), primary_key=True)
    n: Mapped[int] = mapped_column(Integer, default=0)
    indep: Mapped[int] = mapped_column(Integer, default=0)
    label: Mapped[str] = mapped_column(String(80), default="")


class AnaTopic(Base):
    """話題の語の数の、おとといより前の分（日ごと。grain は d だけ）。日が変わったあとに AnaTerm から 1 日ぶんをまとめて移す。機械ごとに作り、同期しない。"""

    __tablename__ = "ana_topic"
    __table_args__ = {"sqlite_with_rowid": False}
    grain: Mapped[str] = mapped_column(String(1), primary_key=True)
    t: Mapped[str] = mapped_column(String(13), primary_key=True)
    term: Mapped[str] = mapped_column(String(80), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    lang: Mapped[str] = mapped_column(String(2), primary_key=True)
    channel: Mapped[str] = mapped_column(String(30), primary_key=True)
    n: Mapped[int] = mapped_column(Integer, default=0)
    indep: Mapped[int] = mapped_column(Integer, default=0)
    label: Mapped[str] = mapped_column(String(80), default="")


class AnaFetch(Base):
    """取得先ごと・日ごとの取得の成否。runs は取得した回数（見送りは含めない）、ok は成功、s304 は 304（変更なし）、new は新着の記事の数。"""

    __tablename__ = "ana_fetch"
    __table_args__ = {"sqlite_with_rowid": False}
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    source_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    runs: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[int] = mapped_column(Integer, default=0)
    s304: Mapped[int] = mapped_column(Integer, default=0)
    new: Mapped[int] = mapped_column(Integer, default=0)


class AnaEntity(Base):
    """物の日ごと（d）・時間ごと（h）の記事の数（物のホットトピック・新着の傾向）。n は記事、indep は近い重複を除いた数。取り出しが保存されるたびに増減を足す。"""

    __tablename__ = "ana_entity"
    __table_args__ = {"sqlite_with_rowid": False}
    grain: Mapped[str] = mapped_column(String(1), primary_key=True)
    t: Mapped[str] = mapped_column(String(13), primary_key=True)
    entity_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    n: Mapped[int] = mapped_column(Integer, default=0)
    indep: Mapped[int] = mapped_column(Integer, default=0)


class Event(Base):
    """イベント＝同じ出来事を報じる 2 件以上の記事のまとまり（events.py。ARCHITECTURE 4 章）。1 件だけの記事は行にしない。
    rep_id は代表の記事（一次情報があればその最初、無ければ最初の記事）で、title はその題の控え。summary は LLM の要約（記事 3 件以上・出どころ 2 以上のとき 1 回）。
    entities は物の上位（JSON の配列 [{id, name, type, n}]）。"""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    rep_id: Mapped[int] = mapped_column(Integer, index=True)
    title: Mapped[str] = mapped_column(String(400), default="")
    n_articles: Mapped[int] = mapped_column(Integer, default=0)
    n_sources: Mapped[int] = mapped_column(Integer, default=0)
    has_primary: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    entities: Mapped[str] = mapped_column(Text, default="[]")
    summary: Mapped[str] = mapped_column(Text, default="")
    summary_model: Mapped[str] = mapped_column(String(200), default="")
    summary_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary_tries: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class EventArticle(Base):
    """イベント × 記事（1 つの記事は 1 つのイベントだけ）。記事・イベントが消えれば一緒に消える。"""

    __tablename__ = "event_articles"

    article_id: Mapped[int] = mapped_column(ForeignKey("news_items.id", ondelete="CASCADE"), primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)


class TrendNote(Base):
    """「今日の傾向」の解説（LLM。trend.py）。day は地域の日付、slot は 1 日の何回目か（0・1）。lines は検査を通った行（JSON: text・refs）、stats は材料にした数字の控え。"""

    __tablename__ = "trend_notes"
    __table_args__ = (UniqueConstraint("day", "slot", name="uq_trend_note"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[str] = mapped_column(String(10))
    slot: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    model: Mapped[str] = mapped_column(String(200), default="")
    lines: Mapped[str] = mapped_column(Text, default="[]")
    stats: Mapped[str] = mapped_column(Text, default="{}")


class StationWeek(Base):
    """ニュースステーションの週ごと・分野ごとのまとめ（station.py）。week は窓の終わりの日が属する週の月曜（地域の日付）、day はそれを最後に作った日。
    flow は「今週の流れ」、cards はトップニュースカード（JSON）、article_ids は根拠にした記事の id（JSON）、sig は材料の署名（同じなら次の日は LLM を呼ばない）。
    fallback=True は LLM を使えず記事の文だけで作ったもの（LLM で作れた行は、fallback で置き換えない）。同じ（week, field_id）は 1 行。"""

    __tablename__ = "station_weeks"
    __table_args__ = (UniqueConstraint("week", "field_id", name="uq_station_week"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    week: Mapped[str] = mapped_column(String(10))
    field_id: Mapped[str] = mapped_column(String(30))
    field_name: Mapped[str] = mapped_column(String(60), default="")
    day: Mapped[str] = mapped_column(String(10), default="")
    window_from: Mapped[str] = mapped_column(String(10), default="")
    window_to: Mapped[str] = mapped_column(String(10), default="")
    flow: Mapped[str] = mapped_column(Text, default="")
    cards: Mapped[str] = mapped_column(Text, default="[]")
    article_ids: Mapped[str] = mapped_column(Text, default="[]")
    sig: Mapped[str] = mapped_column(String(40), default="")
    model: Mapped[str] = mapped_column(String(200), default="")
    fallback: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WatchItem(Base):
    """ウォッチリスト（watch.py）。監視する Things（entity_id）。既定は空。seen_at は「前回見た」時刻（変化の要約の起点。利用者が「見た」を押すと進む）。"""

    __tablename__ = "watch_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChangeLog(Base):
    """差分の同期（changes.py）の変更番号。記事・物・イベントの追加・更新・削除を、DB の trigger が 1 つの物につき 1 行（最新の変更）に記録する。
    seq は AUTOINCREMENT（単調。消えた番号を再利用しない）。同じ（kind, ref_id）が変わると古い行を消して新しい seq で入れ直す（表は物の数を超えない）。
    op は upsert か delete（削除の印は tombstone として一定期間だけ残す）。at は変更の時刻（UTC・文字）。"""

    __tablename__ = "change_log"
    __table_args__ = (UniqueConstraint("kind", "ref_id", name="uq_change_log"), {"sqlite_autoincrement": True})

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(8))
    ref_id: Mapped[int] = mapped_column(Integer)
    op: Mapped[str] = mapped_column(String(8), default="upsert")
    at: Mapped[str] = mapped_column(String(20), default="")


class Job(Base):
    """仕事の列（jobs.py。ARCHITECTURE 5 章）。dedup_key（種類・対象・入力の版）は 1 つだけ＝同じ仕事を二重に作らない。
    status: queued（借りられる）・leased（lease_until まで借りている）・done・dead（max_tries 回やって終わらなかった）。tries は借りた回数。"""

    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("dedup_key", name="uq_job_dedup"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    ref_id: Mapped[int] = mapped_column(Integer, default=0)
    input_v: Mapped[str] = mapped_column(String(32), default="")
    dedup_key: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(8), default="queued")
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_by: Mapped[int] = mapped_column(Integer, default=0)
    tries: Mapped[int] = mapped_column(Integer, default=0)
    max_tries: Mapped[int] = mapped_column(Integer, default=3)
    model: Mapped[str] = mapped_column(String(200), default="")
    result: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(String(300), default="")
    target: Mapped[str] = mapped_column(String(200), default="", server_default="")      # 対象が記事・イベントでない仕事（atlas.p2〜p5 の doc:<分野>:<識別子>）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Taxonomy(Base):
    """分類の木（計画 §3.3）。scheme=field は自分たちで書く分野（NDC の記号の範囲 meta.ndc で定義。名前と説明は自分たちの文）。ndc・ndlc などの記号の行はラベルを持たない
    （NDC の表の文言は写さない）。同じ（scheme, code）は 1 行。同期する（repl_log）。"""

    __tablename__ = "taxonomy"
    __table_args__ = (UniqueConstraint("scheme", "code", name="uq_taxonomy"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    scheme: Mapped[str] = mapped_column(String(12))
    code: Mapped[str] = mapped_column(String(80))
    label: Mapped[str] = mapped_column(String(120), default="")
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    meta: Mapped[str] = mapped_column(Text, default="{}")


class DocClass(Base):
    """文書 ⇄ 分類（計画 §3.3）。shard・doc_ident は知識の分野の文書。basis は catalog（書誌の記号）か inferred（推定）。書き手は 2026-12-13 に無くなった（読み取りだけ）。"""

    __tablename__ = "doc_classes"

    shard: Mapped[str] = mapped_column(String(32), primary_key=True)
    doc_ident: Mapped[str] = mapped_column(String(300), primary_key=True)
    scheme: Mapped[str] = mapped_column(String(12), primary_key=True)
    code: Mapped[str] = mapped_column(String(80), primary_key=True)
    basis: Mapped[str] = mapped_column(String(12), default="catalog")


Index("ix_doc_classes_code", DocClass.scheme, DocClass.code)


class KnowledgeMention(Base):
    """文書の断片 ⇄ 概念（計画 §3.3）。quote は原文の一字一句（essence と同じ照合）。review_status は pending（未確認）・confirmed・rejected。
    同じ（shard, doc_ident, chunk_ord, entity_id, role）は 1 行（PC の書き戻しは冪等）。"""

    __tablename__ = "knowledge_mentions"
    __table_args__ = (UniqueConstraint("shard", "doc_ident", "chunk_ord", "entity_id", "role", name="uq_knowledge_mention"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    shard: Mapped[str] = mapped_column(String(32))
    doc_ident: Mapped[str] = mapped_column(String(300))
    chunk_ord: Mapped[int] = mapped_column(Integer, default=0)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16), default="mention")
    quote: Mapped[str] = mapped_column(String(600), default="")
    quote_modern: Mapped[str] = mapped_column(String(600), default="", server_default="")      # 現代語の層の同じ範囲（任意。照合は quote と原文で行う）
    sensitivity: Mapped[str] = mapped_column(String(12), default="public", server_default="public")      # 元の文書の方針（書き戻しのとき入れる）。atlas の読み出しは鍵の範囲で絞る
    ai_use: Mapped[str] = mapped_column(String(12), default="allowed", server_default="allowed")
    basis: Mapped[str] = mapped_column(String(16), default="extracted")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    review_status: Mapped[str] = mapped_column(String(10), default="pending")
    version: Mapped[str] = mapped_column(String(16), default="")
    created: Mapped[str] = mapped_column(String(20), default="")




class BoardPost(Base):
    """掲示板の書き込み（追記だけ。board.py・docs/PLAN-board.md）。id は Noesis が振る順序の番号（各機械の時計は参考だけ）。uid は送り手が付ける冪等の鍵（同じ uid は 2 回入れない）。
    quarantined=1 は指示らしい文を含むため隔離したもの（読み手へは返さない・捨てない）。心拍は保存しない（メモリだけ）。区分（sens）は public だけを受ける。"""

    __tablename__ = "board_posts"
    __table_args__ = (UniqueConstraint("uid", name="uq_board_post_uid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    uid: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    machine: Mapped[str] = mapped_column(String(60))
    author: Mapped[str] = mapped_column(Text, default="{}")
    task_uid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    thread: Mapped[str] = mapped_column(String(64), default="")
    sens: Mapped[str] = mapped_column(String(12), default="public")
    refs: Mapped[str] = mapped_column(Text, default="[]")
    schema_v: Mapped[int] = mapped_column(Integer, default=1)
    body: Mapped[str] = mapped_column(Text, default="{}")
    client_ts: Mapped[str] = mapped_column(String(24), default="")
    created_at: Mapped[str] = mapped_column(String(24), default="")
    quarantined: Mapped[int] = mapped_column(Integer, default=0)
    q_reason: Mapped[str] = mapped_column(String(160), default="")


Index("ix_board_posts_task", BoardPost.task_uid, BoardPost.id)
Index("ix_board_posts_kind", BoardPost.kind, BoardPost.id)


class BoardTask(Base):
    """掲示板の仕事の今の状態（board.py）。取得（claim）はここの 1 行を原子的に書き換える。token は取得の番号（世代 << 32 | 取るたびに増える数）で、古い持ち主の書き込みを断る。
    lease_until が過ぎた取得は回収され、再開待ちへ戻る。"""

    __tablename__ = "board_tasks"

    uid: Mapped[str] = mapped_column(String(64), primary_key=True)
    state: Mapped[str] = mapped_column(String(16), default="submitted")
    title: Mapped[str] = mapped_column(String(200), default="")
    priority: Mapped[int] = mapped_column(Integer, default=0)
    depends_on: Mapped[str] = mapped_column(Text, default="[]")
    scope: Mapped[str] = mapped_column(Text, default="{}")
    trust: Mapped[str] = mapped_column(String(12), default="any")
    acceptance: Mapped[str] = mapped_column(Text, default="[]")
    budget: Mapped[str] = mapped_column(Text, default="{}")
    parent: Mapped[str] = mapped_column(String(64), default="")
    escalation: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    holder: Mapped[str] = mapped_column(Text, default="{}")
    holder_machine: Mapped[str] = mapped_column(String(60), default="")
    token: Mapped[int] = mapped_column(BigInteger, default=0)
    n: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[str] = mapped_column(String(24), default="")
    claimed_at: Mapped[str] = mapped_column(String(24), default="")
    last_progress_at: Mapped[str] = mapped_column(String(24), default="")
    stall_asked_at: Mapped[str] = mapped_column(String(24), default="")
    checkpoint: Mapped[str] = mapped_column(Text, default="{}")
    dup_work: Mapped[str] = mapped_column(Text, default="[]")
    created_by: Mapped[str] = mapped_column(String(60), default="")
    created_at: Mapped[str] = mapped_column(String(24), default="")
    updated_at: Mapped[str] = mapped_column(String(24), default="")


Index("ix_board_tasks_state", BoardTask.state, BoardTask.priority)


class BoardMachine(Base):
    """掲示板に書く機械（つないだ ControlDeck の名前）と、その権限（roles）・信頼（trust: internal｜external）。機械の鍵（連携トークン）は取り消せる。"""

    __tablename__ = "board_machines"

    name: Mapped[str] = mapped_column(String(60), primary_key=True)
    roles: Mapped[str] = mapped_column(Text, default="[]")
    trust: Mapped[str] = mapped_column(String(12), default="internal")
    created_at: Mapped[str] = mapped_column(String(24), default="")
    updated_at: Mapped[str] = mapped_column(String(24), default="")


class SkillDoc(Base):
    """スキルの台帳の文書（skills.py・docs/PLAN-board.md）。section は installed・custom・candidates・deep_ng・kill_switch（ControlDeck の今までの state.json の 5 区画）・eval（評価の保存）・_meta（rev・migrated）。
    rev は区画ごとでなく台帳全体の通し番号の「この行を最後に変えた番号」（比較して書く CAS は _meta の rev）。中身はスキルの本文ではなく、版・出どころ・検査の結果・許可などの記録だけ（秘密・守る資料は載せない）。"""

    __tablename__ = "skill_docs"

    section: Mapped[str] = mapped_column(String(16), primary_key=True)
    key: Mapped[str] = mapped_column(String(160), primary_key=True)
    body: Mapped[str] = mapped_column(Text, default="{}")
    rev: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[str] = mapped_column(String(24), default="")
    updated_by: Mapped[str] = mapped_column(String(60), default="")


class SkillVersion(Base):
    """スキルの版の履歴（追記だけ）。同じ（スキル・版）の中身のハッシュは、ダウンロードしたものでは変えられない（変えたい物は派生を別に作る）。自作は磨き込みで上書きでき、その印（rewrites）が残る。"""

    __tablename__ = "skill_versions"

    skill_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    version: Mapped[str] = mapped_column(String(100), primary_key=True)
    origin: Mapped[str] = mapped_column(String(10), default="download")
    source: Mapped[str] = mapped_column(String(12), default="")
    ref: Mapped[str] = mapped_column(String(64), default="")
    tree_sha256: Mapped[str] = mapped_column(String(64), default="")
    verdict: Mapped[str] = mapped_column(String(12), default="")
    scan: Mapped[str] = mapped_column(Text, default="{}")
    grants: Mapped[str] = mapped_column(Text, default="{}")
    approved_by: Mapped[str] = mapped_column(String(60), default="")
    approved_at: Mapped[str] = mapped_column(String(24), default="")
    rewrites: Mapped[int] = mapped_column(Integer, default=0)
    machine: Mapped[str] = mapped_column(String(60), default="")
    created_at: Mapped[str] = mapped_column(String(24), default="")


Index("ix_jobs_pick", Job.status, Job.kind, Job.id)
Index("ix_jobs_ref", Job.kind, Job.ref_id)


class Artifact(Base):
    """ControlDeck から受け取った生成物（画像）。sha256 が主キー＝同じ中身は 1 つだけ保存する（重複管理）。ファイルは data_dir/artifacts/images/<sha256>.<ext>。"""

    __tablename__ = "artifacts"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), default="image")
    ext: Mapped[str] = mapped_column(String(5))
    size: Mapped[int] = mapped_column(Integer)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    peer_id: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ResearchRecord(Base):
    """調査の記録（ControlDeck の Web 調査: テーマ・出典・確かめた事実・結論）。いまは保存だけ（使うのは v0.6）。digest（内容の sha256）が同じなら二重に入れない。"""

    __tablename__ = "research_records"
    __table_args__ = (UniqueConstraint("digest", name="uq_research_digest"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    digest: Mapped[str] = mapped_column(String(64))
    peer_id: Mapped[int] = mapped_column(Integer, default=0)
    theme: Mapped[str] = mapped_column(String(200), index=True)
    sources: Mapped[str] = mapped_column(Text, default="[]")
    facts: Mapped[str] = mapped_column(Text, default="[]")
    conclusion: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # 機密の区分（v0.6）。ControlDeck が送る調査の記録は公開の調査だけ（機密の会話の調査は ControlDeck の store に残す）なので、既定は public。読む API は区分で絞る
    sensitivity: Mapped[str] = mapped_column(String(12), default="public", server_default="public")


class AnaMeta(Base):
    """集計の表の状態（sig: 作ったときのチャンネル・出どころの設定の指紋、built_at）。"""

    __tablename__ = "ana_meta"
    key: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


# 後から足した列（既にあるファイルにも足す。そのファイルを初めて開いたとき 1 回）。（表, 列, 宣言）
_LATE_COLUMNS: list[tuple[str, str, str]] = [("news_items", "image_tried", "BOOLEAN NOT NULL DEFAULT 0"), ("news_items", "summary_ja", "TEXT DEFAULT ''"),
                                        ("news_items", "img_prompt", "TEXT DEFAULT ''"), ("news_items", "prep_tries", "INTEGER NOT NULL DEFAULT 0"),
                                        ("news_items", "canon_url", "VARCHAR(1000) DEFAULT ''"), ("news_items", "guid", "VARCHAR(500) DEFAULT ''"),
                                        ("news_items", "simhash", "BIGINT"), ("news_items", "dup_of", "INTEGER"),
                                        ("news_items", "extract_v", "INTEGER NOT NULL DEFAULT 0"), ("news_items", "num_v", "INTEGER NOT NULL DEFAULT 0"), ("news_items", "meas_v", "INTEGER NOT NULL DEFAULT 0"), ("news_items", "image_ai", "BOOLEAN NOT NULL DEFAULT 0"),
                                        ("ana_count", "lag_sum", "BIGINT NOT NULL DEFAULT 0"), ("ana_count", "lag_n", "INTEGER NOT NULL DEFAULT 0"),
                                        ("ana_count", "lag_fast", "INTEGER NOT NULL DEFAULT 0"),
                                        ("news_items", "body_state", "INTEGER NOT NULL DEFAULT 0"), ("news_items", "cold", "INTEGER NOT NULL DEFAULT 0"),
                                        ("news_items", "store_level", "INTEGER NOT NULL DEFAULT 0"), ("news_items", "store_focus", "INTEGER NOT NULL DEFAULT 0"),
                                        ("claims", "document_id", "INTEGER"), ("claims", "sensitivity", "VARCHAR(12) NOT NULL DEFAULT 'public'"),
                                        ("claims", "ai_use", "VARCHAR(12) NOT NULL DEFAULT 'allowed'"),
                                        ("entities", "sensitivity", "VARCHAR(12) NOT NULL DEFAULT 'public'"), ("entities", "ai_use", "VARCHAR(12) NOT NULL DEFAULT 'allowed'"),
                                        ("documents", "tier", "INTEGER NOT NULL DEFAULT 1"), ("documents", "tier_reason", "VARCHAR(160) NOT NULL DEFAULT ''"),
                                        ("documents", "tier_at", "DATETIME"), ("documents", "abstract", "TEXT NOT NULL DEFAULT ''"),
                                        ("documents", "meta", "TEXT NOT NULL DEFAULT ''"), ("documents", "connector", "VARCHAR(40) NOT NULL DEFAULT ''"),
                                        ("research_records", "sensitivity", "VARCHAR(12) NOT NULL DEFAULT 'public'"),
                                        ("entity_cards", "definition", "TEXT NOT NULL DEFAULT ''"), ("entity_cards", "state", "VARCHAR(12) NOT NULL DEFAULT ''"),
                                        ("entity_merges", "basis", "TEXT NOT NULL DEFAULT ''"), ("entity_cards", "questions", "TEXT NOT NULL DEFAULT '[]'"), ("entity_cards", "opposing", "TEXT NOT NULL DEFAULT '[]'"),
                                        ("claims", "stated_at", "DATETIME"), ("evidences", "tier", "VARCHAR(10) NOT NULL DEFAULT ''"), ("evidences", "verdict", "VARCHAR(8) NOT NULL DEFAULT ''"),
                                        ("claims", "cond", "TEXT NOT NULL DEFAULT ''"), ("jobs", "target", "VARCHAR(200) NOT NULL DEFAULT ''"),
                                        ("knowledge_mentions", "sensitivity", "VARCHAR(12) NOT NULL DEFAULT 'public'"), ("knowledge_mentions", "ai_use", "VARCHAR(12) NOT NULL DEFAULT 'allowed'"),
                                        ("knowledge_mentions", "quote_modern", "VARCHAR(600) NOT NULL DEFAULT ''"),
                                        ("claims", "status", "VARCHAR(12) NOT NULL DEFAULT 'unverified'"), ("claims", "rank", "VARCHAR(12) NOT NULL DEFAULT 'normal'"), ("claims", "as_of", "INTEGER"),
                                        ("claims", "valid_from", "VARCHAR(10) NOT NULL DEFAULT ''"), ("claims", "valid_to", "VARCHAR(10) NOT NULL DEFAULT ''"),
                                        ("claims", "superseded_by", "VARCHAR(120) NOT NULL DEFAULT ''"), ("claims", "reason", "VARCHAR(24) NOT NULL DEFAULT ''"),
                                        ("claims", "confidence", "FLOAT NOT NULL DEFAULT 0"), ("claims", "evidence_count", "INTEGER NOT NULL DEFAULT 0"),
                                        ("claims", "independent_book_count", "INTEGER NOT NULL DEFAULT 0"), ("claims", "checks", "TEXT NOT NULL DEFAULT '[]'"),
                                        ("evidences", "kind", "VARCHAR(12) NOT NULL DEFAULT 'quote'"), ("evidences", "stance", "VARCHAR(10) NOT NULL DEFAULT 'support'"),
                                        ("evidences", "ref", "VARCHAR(200) NOT NULL DEFAULT ''"), ("evidences", "quote_modern", "VARCHAR(300) NOT NULL DEFAULT ''")]
# 後から足した索引（既にあるファイルにも足す）
_LATE_INDEXES = [("news_items", "canon_url"), ("news_items", "fetched_at"), ("claims", "document_id"), ("documents", "tier"), ("research_records", "theme")]
# 複数の列の索引で、あとから足したもの（既にあるファイルにも足す）。news_items の user_id・dup_of の部分索引は _partial_indexes
_LATE_INDEX_SQL = ["CREATE INDEX IF NOT EXISTS ix_rel_subj_deg ON relationships (subject_id, sensitivity, last_at)",
                   "CREATE INDEX IF NOT EXISTS ix_rel_obj_deg ON relationships (object_id, sensitivity, last_at)",
                   "CREATE INDEX IF NOT EXISTS ix_documents_kind_tier ON documents (kind, tier)",
                   # 画像の候補（取得のたびに引く。画像の無い、まだ試していない記事だけ）と、同じ画像 URL の記事（サイトのロゴの判定）
                   "CREATE INDEX IF NOT EXISTS ix_news_items_image_todo ON news_items (published_at, id) WHERE image_url IS NULL AND image_tried IS 0",
                   "CREATE INDEX IF NOT EXISTS ix_news_items_image_url ON news_items (image_url) WHERE image_url IS NOT NULL",
                   # 要素を取り出した記事だけ（測定・数値の取り出しの候補。取得のたびに、30 日分の記事の表を全部読んでいた）
                   "CREATE INDEX IF NOT EXISTS ix_news_items_extracted ON news_items (published_at, extract_v, meas_v, num_v, body_state, dup_of, kind) WHERE extract_v > 0",
                   # 公開でない行だけ（写しへ渡してはいけない行を、同期の 1 ページごとに探す。replication._forbidden）
                   *(f"CREATE INDEX IF NOT EXISTS ix_{t}_restricted ON {t} (sensitivity) WHERE sensitivity <> 'public'"
                     for t in ("entities", "claims", "measurements", "documents", "knowledge_mentions"))]
EXTRACTED = text("news_items.extract_v > 0")      # ix_news_items_extracted の条件と同じ文字（束縛の値だと SQLite がこの索引を選べない）
# 捨てた索引（既にあるファイルからも消す）。前の 5 つは、ほとんどの行が同じ値の列や引く所の無い列で、SQLite がこれを選ぶとかえって遅い。
# 残りは、一意の制約の索引の先頭と同じ列なので二重
_DROP_INDEXES = ("ix_measurements_sensitivity", "ix_measurements_status", "ix_documents_sensitivity", "ix_documents_kind", "ix_document_promotions_at",
                 "ix_news_digests_period", "ix_news_actions_user_id", "ix_entity_aliases_entity_id", "ix_trend_notes_day", "ix_document_links_src_id", "ix_mention_candidates_entity_id",
                 "ix_merge_candidates_lo_id", "ix_resolve_judgements_lo_id", "ix_measurement_conds_measurement_id", "ix_station_weeks_week", "ix_taxonomy_scheme", "ix_metric_points_series",
                 "ix_knowledge_mentions_doc")

_engines: dict[str, Engine] = {}
_lock = threading.Lock()


def path() -> Path:
    return data_dir() / "news" / "news.sqlite3"


def _rebuild_claims(conn) -> None:
    """claims.article_id の NOT NULL を外す（ニュース以外の文書の主張は記事が無い）。SQLite は列の制約を変えられないので、表を作り直して写す。
    作り直しは article_id が NOT NULL の古い形のときだけ（1 回だけ。冪等）。claims を参照する外部キーは無い（evidences.claim_id は整数だけ）。"""
    info = {r[1]: r for r in conn.execute(text("PRAGMA table_info(claims)")).all()}
    if not info or not info["article_id"][3]:
        return
    cols = [c for c in info if c in {"id", "article_id", "entity_id", "kind", "text", "value", "source_article_id", "model", "prompt_version", "created_at", "ai_extracted",
                                    "document_id", "sensitivity", "ai_use"}]
    conn.execute(text("ALTER TABLE claims RENAME TO claims_old"))
    conn.execute(text("DROP INDEX IF EXISTS ix_claims_article_id"))
    conn.execute(text("DROP INDEX IF EXISTS ix_claims_entity_id"))
    conn.execute(text("DROP INDEX IF EXISTS ix_claims_document_id"))
    Claim.__table__.create(conn)
    names = ", ".join(cols)
    conn.execute(text(f"INSERT INTO claims ({names}) SELECT {names} FROM claims_old"))
    conn.execute(text("DROP TABLE claims_old"))


_PARTIAL_INDEXES = (("ix_news_items_user_id", "user_id"), ("ix_news_items_dup_of", "dup_of"))


def _partial_indexes(conn) -> None:
    """news_items の user_id・dup_of の索引を部分索引（WHERE 列 IS NOT NULL）へ 1 回だけ作り替える（冪等。古い全行の索引だけ落とす）。"""
    have = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(news_items)")}
    for name, column in _PARTIAL_INDEXES:
        if column not in have:      # 列がまだ無い古い形（試験の古いファイル）。列を足す側が先
            continue
        row = conn.exec_driver_sql("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)).fetchone()
        if row is not None and "WHERE" in (row[0] or "").upper():
            continue
        if row is not None:
            conn.exec_driver_sql(f"DROP INDEX {name}")
        conn.exec_driver_sql(f"CREATE INDEX {name} ON news_items ({column}) WHERE {column} IS NOT NULL")


def _add_missing_columns(conn) -> None:
    have = inspect(conn)
    for table, column, decl in _LATE_COLUMNS:
        if column not in {c["name"] for c in have.get_columns(table)}:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {decl}"))
    _rebuild_claims(conn)      # 索引を足す前に（作り直すと、前の表の索引は消える）
    have = inspect(conn)
    for table, column in _LATE_INDEXES:
        if column in {c["name"] for c in have.get_columns(table)}:
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_{column} ON {table} ({column})"))
    for sql in _LATE_INDEX_SQL:
        conn.exec_driver_sql(sql)
    for name in _DROP_INDEXES:
        conn.exec_driver_sql(f"DROP INDEX IF EXISTS {name}")
    conn.exec_driver_sql("DROP TABLE IF EXISTS ana_topic_src")      # 語 × 出どころの組。AnaTerm に入れたので要らない
    _partial_indexes(conn)
    if "kind" in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(news_items)")} and "published_at" in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(news_items)")}:
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_news_items_kind_pub ON news_items (kind, published_at)")
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_news_items_retain ON news_items (store_focus, store_level, published_at)")      # 保持の段下げ（retention.py）
        conn.exec_driver_sql("DROP INDEX IF EXISTS ix_news_items_kind")      # (kind, published_at) の先頭が kind なので、kind 単独の索引は要らない


def _repair_split_topics(conn) -> None:
    """一度だけ: 話題の語に紛れ込んだ 1 文字の語を外し、集計を作り直させる。
    2026-11-25: 下ごしらえと一言要約が extract_topics(*語) と語を引数に展開していて、3 つ目の語が 1 文字ずつに分かれて
    保存され、ホットトピックの上位が「n・s・e・t」になった（直したのは prep.py・gist.py）。"""
    done = conn.exec_driver_sql("SELECT value FROM news_meta WHERE key = 'repair_topics_v1'").fetchone()
    if done:
        return
    cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(news_items)").fetchall()}
    if "topics" not in cols:      # 話題の列の無い古い版（崩れた語も無い）
        conn.exec_driver_sql("INSERT OR REPLACE INTO news_meta (key, value) VALUES ('repair_topics_v1', '0')")
        return
    fixed = 0
    rows = conn.exec_driver_sql("SELECT id, topics FROM news_items WHERE topics LIKE '[%'").fetchall()
    for item_id, raw in rows:
        try:
            words = json.loads(raw or "[]")
        except ValueError:
            continue
        if not isinstance(words, list):
            continue
        kept = [w for w in words if isinstance(w, str) and len(w.strip()) > 1]
        if len(kept) != len(words):
            conn.exec_driver_sql("UPDATE news_items SET topics = ? WHERE id = ?", (json.dumps(kept, ensure_ascii=False), item_id))
            fixed += 1
    if fixed:
        conn.exec_driver_sql("DELETE FROM ana_meta WHERE key = 'sig'")      # 次のまとめ書きで集計を作り直す
        logger.warning("話題の語の 1 文字の崩れを %d 件の記事で直しました（集計を作り直します）", fixed)
    conn.exec_driver_sql("INSERT OR REPLACE INTO news_meta (key, value) VALUES ('repair_topics_v1', ?)", (str(fixed),))


QNAP_CACHE_MB = 24      # QNAP（platform()=="qnap"）の既定。接続（プール最大 5 本＋あふれ）ごとに持つので、256MB だと 5 本で 1GB を超えて常駐が 2GB になった（2026-12-02 実測）。DB の読みは OS のページキャッシュが受ける


def _cache_kb() -> int:
    """SQLite のページのキャッシュの上限（KiB・接続ごと）。既定 256MB、QNAP は 24MB。NOESIS_SQLITE_CACHE_MB で変える（使った分だけ確保される）。"""
    from noesis.config import platform

    default = QNAP_CACHE_MB if platform() == "qnap" else 256
    try:
        return max(2, int(os.environ.get("NOESIS_SQLITE_CACHE_MB", str(default)))) * 1024
    except ValueError:
        return default * 1024


QNAP_POOL = (3, 2)      # QNAP の接続プール（本線 3＋あふれ 2）。既定は 5＋10。接続ごとにページのキャッシュを持つので、本数が上限（2026-12-02 の評価書）


def _pool_args() -> dict:
    """接続プールの大きさ。QNAP の設定（platform()=="qnap"）のときだけ絞る。NOESIS_POOL=本線,あふれ で変える（試験・調整）。"""
    from noesis.config import platform

    raw = os.environ.get("NOESIS_POOL", "").strip()
    if raw:
        try:
            size, over = (int(x) for x in raw.split(","))
            return {"pool_size": max(1, size), "max_overflow": max(0, over)}
        except ValueError:
            pass
    if platform() == "qnap":
        return {"pool_size": QNAP_POOL[0], "max_overflow": QNAP_POOL[1]}
    return {}


def _open(file: Path) -> Engine:
    file.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{file}", connect_args={"timeout": 10, "check_same_thread": False}, **_pool_args())

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi, _record):  # noqa: ANN001
        cur = dbapi.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA wal_autocheckpoint=0")      # checkpoint は Write Coordinator が、まとめ書きの直後にだけ行う
        cur.execute("PRAGMA busy_timeout=10000")
        cur.execute(f"PRAGMA cache_size=-{_cache_kb()}")      # ページのキャッシュ（ARCHITECTURE 9: 256〜512MB が目安。使った分だけ確保される）
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    from noesis.searchindex import drain, ensure as ensure_search, has_index
    from noesis import loadlog

    loadlog.install_sql_hooks(engine)      # 問い合わせの時間を数える（負荷の計測。値は記録しない）
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        _add_missing_columns(conn)
        _repair_split_topics(conn)
        from noesis import changes

        changes.install(conn)
        from noesis import events, replication

        events.ensure_keys(conn)      # 出来事のまとめで見比べる相手を探す鍵（同期の対象外）
        replication.install(conn)      # 同期する全部の表の変更の記録（repl_log）。古い DB にも冪等に足す
        from noesis import docstore

        docstore.ensure(conn)
        try:
            ensure_search(conn)
        except Exception as exc:  # noqa: BLE001 - 検索は LIKE に落ちる
            logger.warning("全文検索の索引を用意できません: %s", exc)
        indexed = has_index(conn)
    if indexed:
        @event.listens_for(engine, "commit")
        def _search_drain(conn):  # noqa: ANN001 - 書き手がどこでも、確定の直前に、変わった記事の索引を 1 回だけ入れ直す
            drain(conn.connection.dbapi_connection)
    return engine


_idents: dict[str, tuple[int, int] | None] = {}


def _file_ident(file) -> tuple[int, int] | None:
    try:
        st = os.stat(file)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def engine() -> Engine:
    """いまの data_dir のニュース DB。ファイルが消えた（作り直した）ら開き直す。"""
    file = path()
    key = str(file)
    with _lock:
        found = _engines.get(key)
        if found is not None and (not file.exists() or _file_ident(file) != _idents.get(key)):      # 消えた・別のファイルに差し替わった（写しの取り直し・戻し）なら開き直す
            found.dispose()
            found = None
        if found is None:
            found = _engines[key] = _open(file)
            _idents[key] = _file_ident(file)
        return found


def forget_engines() -> None:
    """試験の後始末: 開いた DB の engine を閉じ、接続（fd）を残さない。

    試験はデータの置き場を 1 件ごとに変えるので、閉じないと engine と接続が件数分たまる。
    fd の上限が低い所では全体の試験が途中で EMFILE になる（2026-11-29 に実測）。
    """
    with _lock:
        found = list(_engines.values())
        _engines.clear()
        _idents.clear()
    for item in found:
        item.dispose()


def session() -> Session:
    return sessionmaker(bind=engine(), expire_on_commit=True)()


def get_news_db() -> Iterator[Session]:
    """FastAPI の依存（本体の get_db のニュース版）。"""
    with session() as db:
        yield db
