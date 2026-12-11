"""国立国会図書館の図書の取得（connector `ndl_catalog`・`ndl_text`）。計画 docs/PLAN-knowledge-atlas.md（Knowledge Atlas）の P0・P1。

- **ndl_catalog（P0）**: NDL オープンデータセットの書誌 TSV（https://dl.ndl.go.jp/static/files/dataset/dataset_YYYYMM_t_internet_NN.zip）を月 1 回取る。
  対象の NDC（既定 4・5 類）の図書を、分野 books へ「書誌だけ」の文書（ident `ndl:<PID>`・meta は計画 §10）で intake から入れる。
  保護期間満了は公開・AI 可・全文を持てる（store_fulltext）、許諾・裁定は書誌だけ（store_fulltext=False）。同じ PID は更新だけ（冪等。すでに P1 以上の文書は書誌で上書きしない）。
  ファイル名は置き場の一覧が取れないので、設定の月（例 202602）と NN を 01 から進める（404 で月の終わり）。終わったあとは次の月の 01 を 1 回だけ探す。
  位置は汎用の cursor（connectors.Ctx.cursor・save_cursor）に持つ。
- **ndl_text（P1）**: 優先度（atlas_priority）の高い順に、`lab.ndl.go.jp/dl/api/book/layouttext/{PID}`（無ければ `fulltext/{PID}`）を取る。403 は「全文なし」と記録して再試行しない。
  生の ZIP を原本の置き場（ndl_store）へ保存し、コマごとの本文（LINE を ORDER の順・TYPE を保つ）・見出しから目次・OCR の質（CONF の平均・〓 の率）を作って文書を更新し、stage を P1 にする。
  礼儀: 直列・min_gap 3 秒・1 日 300 冊（daily_items）。429・5xx は指数で待ち（待ちの間は次の実行へ回す）、3 回続いたらその日は止める。User-Agent は `Noesis-fetcher/<版>`（連絡先なし）。
- 書き込みは Write Coordinator（writer.run）の 1 つの仕事にまとめる（分野の DB への書き込みと原本の ZIP を同じ仕事で）。XML・ZIP は信じない（DTD・実体宣言を断る・展開の大きさと件数に上限）。
  ZIP の展開はメモリの上（BytesIO）。通信は connectors.Ctx.get だけ（egress・予算・間隔）。
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import time
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from xml.etree import ElementTree

from noesis import net, ndl_store, writer
from noesis.connectors import Ctx, Result

RUNNERS = frozenset({"ndl_catalog", "ndl_text"})
DATASET_BASE = "https://dl.ndl.go.jp/static/files/dataset/"
LAYOUT_URL = "https://lab.ndl.go.jp/dl/api/book/layouttext/{pid}"
FULLTEXT_URL = "https://lab.ndl.go.jp/dl/api/book/fulltext/{pid}"
IIIF_URL = "https://dl.ndl.go.jp/api/iiif/{pid}/R{koma:0{digits}d}/full/1200,/0/default.jpg"
IIIF_DIGITS = 7
SHARD = "books"
SOURCE = "国立国会図書館デジタルコレクション"
ATTRIBUTION = "出典: 国立国会図書館デジタルコレクション（編集・加工済み）"
CATALOG_VER, TEXT_VER = "c1", "t1"
RIGHTS_VALUES = ("保護期間満了", "許諾", "裁定")
PD = "保護期間満了"
CONTACT_LIMIT = 1000      # 設定 contact_registered（NDL へ継続利用の連絡を済ませた）が偽のあいだ、全文の取得の累計がここに達したら自動で止める
CONTACT_NOTICE = 800      # ここからは知らせだけ（状態に出す）
ZIP_MAX_MEMBERS, ZIP_MAX_TOTAL, ZIP_MAX_MEMBER = 20000, 400 * 1024 * 1024, 40 * 1024 * 1024
BATCH = 500
CHUNK_TEXT = 8000
CHUNKS_MAX = 5000
LINES_PER_LOCATOR = 400
NDC_RE = re.compile(r"^\d{1,3}(\.\d+)?$")
_MEMBER = re.compile(r"(?:^|[/_])(\d{7})\.(xml|json|txt)$")
_CJK = "぀-ヿ㐀-鿿"
_SPACE_IN_CJK = re.compile(f"(?<=[{_CJK}])\\s+(?=[{_CJK}])")


# ---- 設定の検査（connectors.normalize_settings から）----

def validate(cid: str, k: str, v: object, default: object):
    """ndl_catalog・ndl_text の設定 1 項目の検査。"""
    from noesis.connectors import ConnectorError, _int, _strs      # noqa: PLC0415

    if k == "month":
        if not re.fullmatch(r"20\d{2}(0[1-9]|1[0-2])", str(v)):
            raise ConnectorError("月は YYYYMM の形です（例: 202602）")
        return str(v)
    if k == "ndc_prefixes":
        return _strs(v, "NDC の前方一致", re.compile(r"^\d{1,3}(\.\d{1,3})?$"), 20)
    if k == "rights":
        out = _strs(v, "権利区分", re.compile(r"^[^\x00-\x1f]{1,20}$"), 10)
        if any(r not in RIGHTS_VALUES for r in out):
            raise ConnectorError("権利区分は 保護期間満了・許諾・裁定 のどれかです")
        return out
    if k == "access":
        return _strs(v, "公開範囲", re.compile(r"^[^\x00-\x1f]{1,30}$"), 10)
    if k == "rows_per_run":
        return _int(v, "1 回の最大の行数", 100, 200000)
    if k == "fields":
        from noesis import atlas

        out = _strs(v, "分野", re.compile(r"^[a-z][a-z0-9_.]{1,40}$"), 100)
        if any(f not in atlas.ALL_FIELD_CODES for f in out):
            raise ConnectorError("知らない分野があります")
        return out
    if k == "depth":
        if v not in ("P1", "P3", "P4"):
            raise ConnectorError("どこまで読み込むかは P1（本文まで）・P3（知識まで）・P4（深く）です")
        return v
    if k == "daily_books":
        return _int(v, "1 日の冊数", 1, 2000)
    if k == "delay_sec":
        return _int(v, "1 件ごとの待ち（秒）", 3, 120)
    if k == "image_cache_gb":
        return _int(v, "原本・画像の置き場の上限（GB）", 1, 2000)
    if k == "contact_registered":
        return bool(v)
    if k == "max_file":
        return _int(v, "ファイル番号の上限", 1, 999)
    if k == "books_per_run":
        return _int(v, "1 回の冊数", 1, 100)
    if k == "backoff_seconds":
        return _int(v, "429・5xx の最初の待ち（秒）", 1, 600)
    if k == "zip_max_mb":
        return _int(v, "ZIP の大きさの上限（MB）", 1, 200)
    if k in ("weights", "field_weights"):
        if not isinstance(v, dict) or len(v) > 40:
            raise ConnectorError("重みは {名前: 数} の表です")
        out = dict(default) if k == "weights" and isinstance(default, dict) else {}
        keys = ("field", "demand", "links", "quality")
        for name, w in v.items():
            if k == "weights" and name not in keys:
                raise ConnectorError(f"重みの名前は {'・'.join(keys)} です")
            if k == "field_weights" and not re.fullmatch(r"[a-z][a-z0-9_.]{1,60}", str(name)):
                raise ConnectorError("分野の符号の形が違います")
            if isinstance(w, bool) or not isinstance(w, (int, float)) or not 0 <= float(w) <= 1000:
                raise ConnectorError("重みは 0〜1000 の数です")
            out[str(name)] = float(w)
        return out
    raise ConnectorError("知らない設定です")


# ---- 書誌（P0）。通信をしない純粋な関数 ----

def pid_of(value: str) -> str:
    m = re.search(r"pid/(\d+)\s*$", str(value or "").strip())
    return m.group(1) if m else ""


def _split(value: str) -> list[str]:
    return [t.strip() for t in str(value or "").split("||") if t.strip()]


def ndc_codes(row: dict) -> list[str]:
    """NDC・NDC8・NDC9 の記号（重複なし・形が数字だけのもの）。"""
    out: list[str] = []
    for col in ("分類（NDC）", "分類（NDC8）", "分類（NDC9）"):
        for c in _split(row.get(col, "")):
            c = c.strip()
            if NDC_RE.match(c) and c not in out:
                out.append(c)
    return out


def is_target(row: dict, settings: dict) -> bool:
    """設定の対象か（公開範囲・権利区分・NDC の前方一致）。"""
    if (row.get("公開範囲") or "").strip() not in settings["access"]:
        return False
    if (row.get("権利区分") or "").strip() not in settings["rights"]:
        return False
    codes = ndc_codes(row)
    if not any(c.startswith(p) for c in codes for p in settings["ndc_prefixes"]):
        return False
    if settings.get("fields"):      # 取り込む分野の選び（小分野も可）。選びが空なら NDC の前方一致だけ
        from noesis import atlas

        return atlas.matches_fields(codes, settings["fields"])
    return True


def policy_for(rights: str) -> dict:
    """権利区分から intake の policy。保護期間満了だけ全文を持てる。許諾・裁定は書誌だけ（全文の再利用の条件が資料ごとに違うため）。"""
    full = rights == PD
    basis = ("NDL オープンデータセット: 保護期間満了（パブリックドメイン）。全文を保存してよい。出典と加工した旨を表示する" if full
             else f"NDL オープンデータセット: {rights}。書誌だけ保存する（本文の再利用の条件が資料ごとに違うため）。読むときは NDL の画面へ")
    return {"ai_use": "allowed", "store_fulltext": full, "basis": basis, "decision": {"source": "ndl_catalog", "rights": rights}}


def _year(value: str) -> int | None:
    m = re.match(r"^(\d{4})", str(value or ""))
    return int(m.group(1)) if m else None


def catalog_doc(row: dict) -> dict | None:
    """書誌 1 行 → {pid, rec, policy, classes}。PID が読めない行は None。meta は計画 §10 の形（stage P0）。"""
    pid = pid_of(row.get("永続的識別子", ""))
    title = (row.get("タイトル") or "").strip()
    if not pid or not title:
        return None
    volume = (row.get("巻次又は部編番号") or "").strip()
    authors = _split(row.get("著者", ""))
    publisher = (row.get("出版者") or "").strip()
    w3c = (row.get("出版日（W3CDTF）") or "").strip()
    year = _year(w3c)
    ndlsh = _split(row.get("件名（NDLSH）", ""))
    ndc, ndc9, ndlc = _first(row, "分類（NDC）"), _first(row, "分類（NDC9）"), _first(row, "分類（NDLC）")
    rights = (row.get("権利区分") or "").strip()
    meta = {"source": "ndl", "pid": pid, "title": title, "volume": volume, "authors": authors, "publisher": publisher, "year": year, "ndc": ndc, "ndc9": ndc9, "ndlc": ndlc,
            "ndlsh": ndlsh, "rights": rights, "access": (row.get("公開範囲") or "").strip(), "stage": "P0", "text_format": "", "ocr": {}, "toc": [],
            "attribution": ATTRIBUTION, "catalog_ver": CATALOG_VER, "text_status": "queued" if rights == PD else "rights_biblio_only", "error": {}, "koma_count": 0, "priority": 0.0, "extent": (row.get("容量・大きさ") or "").strip(), "series": (row.get("シリーズタイトル") or "").strip(),
            "isbn": (row.get("識別子（ISBN）") or "").strip(), "rights_note": (row.get("権利区分注記") or "").strip()}
    full_title = f"{title} {volume}".strip()
    abstract = " / ".join(x for x in (" ".join(authors), publisher, str(year or ""), " ".join(ndlsh)) if x)[:2000]
    rec = {"ident": f"ndl:{pid}", "kind": "book", "title": full_title, "url": f"https://dl.ndl.go.jp/pid/{pid}", "source": SOURCE, "published_at": w3c or None,
           "version": CATALOG_VER, "abstract": abstract, "meta": meta}
    classes = [("ndc", c) for c in _split(row.get("分類（NDC）", "")) if NDC_RE.match(c)] + [("ndc9", c) for c in _split(row.get("分類（NDC9）", "")) if NDC_RE.match(c)]
    classes += [("ndlc", c) for c in _split(row.get("分類（NDLC）", ""))] + [("ndlsh", c) for c in ndlsh]
    return {"pid": pid, "rec": rec, "policy": policy_for(rights), "classes": list(dict.fromkeys(classes)), "codes": ndc_codes(row)}


def _first(row: dict, col: str) -> str:
    vals = _split(row.get(col, ""))
    return vals[0] if vals else ""


def check_zip(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """ZIP の展開の前の検査（件数・1 つの大きさ・合計の大きさ。zip 爆弾を断る）。"""
    infos = zf.infolist()
    if len(infos) > ZIP_MAX_MEMBERS:
        raise ValueError("ZIP の中身が多すぎます")
    if sum(i.file_size for i in infos) > ZIP_MAX_TOTAL or any(i.file_size > ZIP_MAX_MEMBER for i in infos):
        raise ValueError("ZIP の展開後が大きすぎます")
    return infos


def iter_tsv_rows(data: bytes):
    """データセットの ZIP（1 つの TSV）の行を 1 行ずつ（dict）。引用符は解釈しない（NDL の TSV は引用しない。題に " があっても壊れない）。"""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = check_zip(zf)
        member = next((i for i in infos if i.filename.lower().endswith((".tsv", ".txt")) and not i.is_dir()), None)
        if member is None:
            raise ValueError("ZIP に TSV がありません")
        with zf.open(member) as raw:
            reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""), delimiter="\t", quoting=csv.QUOTE_NONE)
            for row in reader:
                yield row


# ---- 全文（P1）。通信をしない純粋な関数 ----

@dataclass
class Line:
    text: str
    type: str = "本文"
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    conf: float | None = None
    order: int | None = None      # layouttext の ORDER（読む順としては使わない。参考として残すだけ）


@dataclass
class Koma:
    n: int
    lines: list[Line] = field(default_factory=list)
    w: int = 0      # ページの寸法（layouttext の PAGE WIDTH・HEIGHT。fulltext は行の外接から）
    h: int = 0

    def text(self) -> str:
        return "\n".join(ln.text for ln in self.lines)


@dataclass
class Parsed:
    fmt: str
    komas: list[Koma]
    ocr: dict
    toc: list[dict]


def _clean_xml(data: bytes) -> bytes:
    if re.search(rb"<!(DOCTYPE|ENTITY)", data[:4096], re.I) or b"<!ENTITY" in data:
        raise ValueError("DTD・実体宣言を含む XML は読みません")
    return data


def _num(v, default=0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def reading_order(lines: list[Line], width: int, height: int) -> list[Line]:
    """行を読む順に並べる（汎用の決まり。ORDER は信じない: 実データのコマ 20 では ORDER 0 が Y=499 の式で、上の Y=434 の行が ORDER 5 だった）。本文・目次・チャンクはすべてこの 1 つを通る。
    - 見開き（WIDTH > HEIGHT）なら、行の中心の X でページの左右に分ける。
    - 縦書き（HEIGHT > WIDTH × 2 の行が過半）: 右のページから、X の大きい順（右の行が先）、同じ列は Y の順。
    - 横書き: 左のページから、Y の順、次に X の順。"""
    if not lines:
        return []
    vertical = sum(1 for ln in lines if ln.h > ln.w * 2) * 2 > len(lines)
    spread = width > height > 0

    def page(ln: Line) -> int:
        return 1 if spread and ln.x + ln.w / 2 >= width / 2 else 0

    if vertical:
        return sorted(lines, key=lambda ln: (1 - page(ln), -(ln.x + ln.w / 2), ln.y))
    return sorted(lines, key=lambda ln: (page(ln), ln.y, ln.x))


def parse_layout_page(data: bytes) -> tuple[list[Line], int, int]:
    """1 コマの layouttext の XML → (読む順の LINE の列, ページの幅, 高さ)。TYPE・座標・CONF・ORDER を持つ。"""
    try:
        root = ElementTree.fromstring(_clean_xml(data))
    except ElementTree.ParseError as exc:
        raise ValueError("XML を読めません") from exc
    page = root.find(".//PAGE")
    w, h = (_num(page.get("WIDTH")), _num(page.get("HEIGHT"))) if page is not None else (0, 0)
    lines: list[Line] = []
    for el in root.iter("LINE"):
        t = el.get("STRING") or ""
        if not t.strip():
            continue
        try:
            conf = float(el.get("CONF")) if el.get("CONF") not in (None, "") else None
        except ValueError:
            conf = None
        order = _num(el.get("ORDER"), -1)
        lines.append(Line(t, el.get("TYPE") or "本文", _num(el.get("X")), _num(el.get("Y")), _num(el.get("WIDTH")), _num(el.get("HEIGHT")), conf, order if order >= 0 else None))
    if not (w and h) and lines:
        w, h = max(ln.x + ln.w for ln in lines), max(ln.y + ln.h for ln in lines)
    return reading_order(lines, w, h), w, h


def parse_layout_xml(data: bytes) -> list[Line]:
    return parse_layout_page(data)[0]


def parse_words_json(data: bytes) -> list[Line]:
    """1 コマの fulltext の座標つき JSON（語の列）→ 行の列。語の並び（id の順）を保ち、縦位置が大きく動いたら行を分ける。"""
    try:
        words = json.loads(data)
    except ValueError as exc:
        raise ValueError("JSON を読めません") from exc
    if not isinstance(words, list):
        raise ValueError("JSON の形が違います")
    lines: list[Line] = []
    cur: Line | None = None
    last_y = 0.0
    for w in words:
        if not isinstance(w, dict) or not str(w.get("contenttext") or "").strip():
            continue
        x0, y0, x1, y1 = (float(w.get(k) or 0) for k in ("xmin", "ymin", "xmax", "ymax"))
        h = max(1.0, y1 - y0)
        if cur is None or abs(y0 - last_y) > 0.6 * h:
            cur = Line(str(w["contenttext"]), "本文", int(x0), int(y0), int(x1 - x0), int(h))
            lines.append(cur)
        else:
            cur.text += str(w["contenttext"])
            cur.w = max(cur.w, int(x1) - cur.x)
            cur.h = max(cur.h, int(h))
        last_y = y0
    return lines


def _koma_members(zf: zipfile.ZipFile, ext: tuple[str, ...]) -> dict[int, zipfile.ZipInfo]:
    out: dict[int, zipfile.ZipInfo] = {}
    for info in check_zip(zf):
        m = _MEMBER.search(info.filename)
        if m and not info.is_dir() and m.group(2) in ext:
            out[int(m.group(1))] = info
    return out


def _tidy(title: str) -> str:
    t = _SPACE_IN_CJK.sub("", unicodedata.normalize("NFKC", title))
    return re.sub(r"\s+", " ", t).strip()


def heading_level(title: str) -> int:
    s = re.sub(r"\s+", "", unicodedata.normalize("NFKC", title))
    if re.match(r"^第?[〇一二三四五六七八九十百千\d]+(編|篇|部)", s):
        return 1
    if re.match(r"^第?[〇一二三四五六七八九十百千\d]+章", s):
        return 2
    if re.match(r"^第?[〇一二三四五六七八九十百千\d]+節", s) or re.match(r"^\d+[.．、]", s):
        return 3
    if re.match(r"^([a-zA-Z]|[ａ-ｚ]|\(\d+\)|（\d+）)[.．)）]", s):
        return 4
    return 3


def build_toc(komas: list[Koma]) -> list[dict]:
    """見出し（TYPE にタイトルを含む行。信頼度が低い・〓 ばかり・長すぎるものを除く）から目次。ほとんどのページに出る柱（繰り返し）は、章・編の形でなければ除く。"""
    cand: list[tuple[str, int]] = []
    for k in komas:
        for ln in k.lines:
            if "タイトル" not in ln.type:
                continue
            t = _tidy(ln.text)
            if not 2 <= len(t) <= 80 or t.count("〓") * 2 >= len(t) or (ln.conf is not None and ln.conf < 0.5):
                continue
            cand.append((t, k.n))
    counts: dict[str, int] = {}
    for t, _n in cand:
        counts[t] = counts.get(t, 0) + 1
    running = max(3, int(len(komas) * 0.1))
    out: list[dict] = []
    for t, n in cand:
        lv = heading_level(t)
        if counts[t] > running and lv >= 3:
            continue
        if out and out[-1]["title"] == t and out[-1]["koma"] == n:
            continue
        out.append({"title": t, "koma": n, "level": lv})
    return out[:500]


def ocr_quality(komas: list[Koma]) -> dict:
    """CONF の平均（文字数で重みづけ。layouttext だけ）と 〓（判読不能の印）の率。"""
    total = geta = 0
    wsum = wn = 0.0
    for k in komas:
        for ln in k.lines:
            n = len(ln.text.replace(" ", ""))
            total += n
            geta += ln.text.count("〓")
            if ln.conf is not None and n:
                wsum += ln.conf * n
                wn += n
    return {"conf_mean": round(wsum / wn, 4) if wn else None, "geta_ratio": round(geta / total, 4) if total else 0.0, "chars": total}


def parse_layout_zip(data: bytes) -> Parsed:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        members = _koma_members(zf, ("xml",))
        komas = []
        for n in sorted(members):
            lines, w, h = parse_layout_page(zf.read(members[n]))
            if lines:
                komas.append(Koma(n, lines, w, h))
    return Parsed("layouttext/1", komas, ocr_quality(komas), build_toc(komas))


def parse_fulltext_zip(data: bytes) -> Parsed:
    """fulltext の ZIP。座標つき JSON があればそれ、無ければコマごとの txt を使う（全連結のファイルは使わない）。見出し・CONF は無い。"""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        js = _koma_members(zf, ("json",))
        tx = _koma_members(zf, ("txt",))
        komas = []
        for n in sorted(set(js) | set(tx)):
            lines: list[Line] = []
            if n in js:
                try:
                    lines = parse_words_json(zf.read(js[n]))
                except ValueError:
                    lines = []
            if not lines and n in tx:
                text = zf.read(tx[n]).decode("utf-8", "replace")
                lines = [Line(s) for s in text.splitlines() if s.strip()]
            if lines:
                w, h = max(ln.x + ln.w for ln in lines), max(ln.y + ln.h for ln in lines)
                komas.append(Koma(n, reading_order(lines, w, h), w, h))
    return Parsed("fulltext/1", komas, ocr_quality(komas), [])


def parse_koma(data: bytes, zip_name: str, koma: int) -> Koma | None:
    """原本の ZIP から 1 コマだけを読む（ページの原文用。全体を解析しない）。無ければ None。"""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        if zip_name == "layout.zip":
            info = _koma_members(zf, ("xml",)).get(koma)
            if info is None:
                return None
            lines, w, h = parse_layout_page(zf.read(info))
            return Koma(koma, lines, w, h) if lines else None
        js, tx = _koma_members(zf, ("json",)).get(koma), _koma_members(zf, ("txt",)).get(koma)
        lines: list[Line] = []
        if js is not None:
            try:
                lines = parse_words_json(zf.read(js))
            except ValueError:
                lines = []
        if not lines and tx is not None:
            lines = [Line(t) for t in zf.read(tx).decode("utf-8", "replace").splitlines() if t.strip()]
        if not lines:
            return None
        w, h = max(ln.x + ln.w for ln in lines), max(ln.y + ln.h for ln in lines)
        return Koma(koma, reading_order(lines, w, h), w, h)


def build_chunks(pid: str, parsed: Parsed) -> tuple[str, list[dict], bool]:
    """本文（コマを空行で区切る）とチャンク（コマごと。長いコマは CHUNK_TEXT 字で分ける）。locator = {pid, koma, lines[[x,y,w,h]], types[], heading}。(本文, チャンク, 切り詰めたか)。"""
    toc_by_koma: dict[int, str] = {}
    for t in parsed.toc:
        toc_by_koma.setdefault(t["koma"], t["title"])
    heading = ""
    chunks: list[dict] = []
    parts: list[str] = []
    truncated = False
    for k in parsed.komas:
        heading = toc_by_koma.get(k.n, heading)
        parts.append(k.text())
        buf: list[Line] = []
        size = 0

        def flush() -> None:
            nonlocal buf, size
            if buf:
                chunks.append({"text": "\n".join(ln.text for ln in buf)[:CHUNK_TEXT],
                               "locator": {"pid": pid, "koma": k.n, "lines": [[ln.x, ln.y, ln.w, ln.h] for ln in buf[:LINES_PER_LOCATOR]], "types": [ln.type for ln in buf[:LINES_PER_LOCATOR]], "orders": [ln.order for ln in buf[:LINES_PER_LOCATOR]], "page": [k.w, k.h],
                                           "heading": heading}})
                buf, size = [], 0

        for ln in k.lines:
            if size + len(ln.text) + 1 > CHUNK_TEXT and buf:
                flush()
            buf.append(ln)
            size += len(ln.text) + 1
        flush()
        if len(chunks) >= CHUNKS_MAX:
            truncated = True
            chunks = chunks[:CHUNKS_MAX]
            break
    return "\n\n".join(parts), chunks, truncated


META_HEADROOM = 2000      # meta の上限（intake.META_MAX）のうち、後の段（選別・P2・P3 の印）のために空けておく字数


def fit_toc(meta: dict, toc: list[dict], limit: int) -> tuple[list[dict], bool]:
    """目次を meta の大きさの上限に収める（目次の長い本で intake が「meta が大きすぎます」で落ちないように）。
    全部が入らなければ章（level 2）までに絞り、それでも入らなければ先頭から入るだけ。(目次, 削ったか)。"""
    def size(items: list[dict]) -> int:
        return len(json.dumps({**meta, "toc": items}, ensure_ascii=False))

    if size(toc) <= limit:
        return toc, False
    items = [t for t in toc if t.get("level", 3) <= 2] or toc
    if size(items) > limit:
        lo, hi = 0, len(items)      # 入る最大の件数を二分で
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if size(items[:mid]) <= limit:
                lo = mid
            else:
                hi = mid - 1
        items = items[:lo]
    return items, True


def text_meta(old: dict, parsed: Parsed, source_zip: str, *, truncated: bool, now: str, priority: float = 0.0) -> dict:
    """P1 の meta（P0 の meta に重ねる）。目次は meta の上限に収める（全部の見出しは本文の各コマの heading に残る）。"""
    from noesis.knowledge import intake

    meta = dict(old)
    meta.update(stage="P1", text_format=parsed.fmt, ocr={"conf_mean": parsed.ocr["conf_mean"], "geta_ratio": parsed.ocr["geta_ratio"]}, toc=[], text_ver=TEXT_VER,
                text_status="ok", error={}, priority=round(priority, 3), text_source=source_zip, text_fetched_at=now, koma_count=len(parsed.komas), text_chars=parsed.ocr["chars"], text_truncated=truncated)
    toc, trimmed = fit_toc(meta, parsed.toc, intake.META_MAX - META_HEADROOM)
    meta["toc"] = toc
    if trimmed:
        meta["toc_total"] = len(parsed.toc)
    else:
        meta.pop("toc_total", None)
    return meta


# ---- 書き込み（Write Coordinator の 1 つの仕事。分野の DB・原本の置き場）----

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _existing(idx, idents: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i in range(0, len(idents), 400):
        part = idents[i:i + 400]
        for r in idx.execute(f"SELECT id, ident, meta FROM docs WHERE ident IN ({','.join('?' * len(part))})", part):
            try:
                meta = json.loads(r["meta"] or "{}")
            except ValueError:
                meta = {}
            out[r["ident"]] = {"id": r["id"], "meta": meta}
    return out


def write_catalog(docs: list[dict]) -> dict:
    """書誌の文書をまとめて書く（writer のスレッドで）。すでに P0 でない文書（本文あり・全文なしの記録つき）は書誌で上書きしない。doc_classes も同じ仕事で書く。"""
    from noesis import atlas
    from noesis import db as news_db
    from noesis.knowledge import intake, pool

    created = updated = skipped = 0
    adm_cache: dict[str, intake.Admission] = {}
    class_rows: list[tuple] = []
    for i in range(0, len(docs), BATCH):
        part = docs[i:i + BATCH]
        with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
            have = _existing(idx, [d["rec"]["ident"] for d in part])
        for d in part:
            old = have.get(d["rec"]["ident"])
            if old and old["meta"].get("stage") not in (None, "P0"):
                skipped += 1
                continue
            if old and old["meta"].get("text_status") in ("no_fulltext", "failed"):      # 「全文なし」「失敗」の記録は残す（書誌の更新で消さない）
                for k in ("text_status", "error", "text_checked_at", "priority"):
                    if k in old["meta"]:
                        d["rec"]["meta"][k] = old["meta"][k]
            key = d["policy"]["basis"]
            adm = adm_cache.get(key)
            if adm is None:
                adm = adm_cache[key] = intake.admit(SHARD, pool.PUBLIC, d["policy"], via="session")
            res = intake.write(adm, pool.PUBLIC, d["rec"])
            if res.get("created"):
                created += 1
            elif not res.get("unchanged"):
                updated += 1
            class_rows.extend(atlas.classes_for(d["rec"]["ident"], d["classes"], d["codes"]))
    if class_rows:
        with news_db.session() as db:
            atlas.ensure_fields(db)
            atlas.put_classes(db, class_rows)
            db.commit()
    return {"created": created, "updated": updated, "skipped": skipped}


def write_text(pid: str, zip_name: str, zip_bytes: bytes, parsed: Parsed, priority: float = 0.0) -> dict:
    """P1: 原本の ZIP を置き場へ・本文とチャンクを文書へ（writer のスレッドで）。文書が無い・保存できない文書なら何も書かない。"""
    from noesis.knowledge import intake, pool

    ident = f"ndl:{pid}"
    with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
        row = idx.execute("SELECT * FROM docs WHERE ident = ?", (ident,)).fetchone()
    if row is None or not row["store_fulltext"]:
        return {"written": False, "reason": "文書が無いか、全文を保存できない文書です"}
    meta = json.loads(row["meta"] or "{}")
    body, chunks, truncated = build_chunks(pid, parsed)
    meta = text_meta(meta, parsed, zip_name, truncated=truncated, now=_now(), priority=priority)
    if "triage" not in meta:      # 書誌の規則（種類の表）で先に「保留」へ寄せる（取り込む／捨てるは LLM か人が決める）
        from noesis import atlas

        rule = atlas.triage_rule(meta, row["title"])
        if rule:
            meta["triage"] = atlas.triage_meta("hold", "rule", rule["reason"], kinds=[rule["kind"]])
            meta["text_status"] = "hold"
    abstract = (row["abstract"].split("\n目次:")[0] + ("\n目次: " + " / ".join(t["title"] for t in parsed.toc[:60]) if parsed.toc else ""))[:3000]
    rec = {"ident": ident, "kind": "book", "title": row["title"], "url": row["url"], "source": row["source"], "published_at": row["published_at"], "version": TEXT_VER, "abstract": abstract, "meta": meta}
    ndl_store.save(pid, zip_name, zip_bytes)
    res = intake.intake(SHARD, pool.PUBLIC, rec, policy=policy_for(meta.get("rights", "")), via="session", body=body, chunks=chunks)
    return {"written": True, "chunks": len(chunks), "koma": len(parsed.komas), **{k: res.get(k) for k in ("created", "unchanged")}}


def mark_unavailable(pid: str, status: str, reason: str, code: int = 0) -> bool:
    """取れなかった本の記録（再試行しない）。status は no_fulltext（NDL が全文を出していない）か failed（取れたが読めない）。meta の text_status・error だけを変える（writer のスレッドで）。"""
    from noesis.knowledge import intake, pool

    if status not in ("no_fulltext", "failed"):
        raise ValueError("status が正しくありません")
    ident = f"ndl:{pid}"
    with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
        row = idx.execute("SELECT * FROM docs WHERE ident = ?", (ident,)).fetchone()
    if row is None:
        return False
    meta = json.loads(row["meta"] or "{}")
    if meta.get("stage") not in (None, "P0"):
        return False
    tries = int((meta.get("error") or {}).get("tries", 0)) + 1
    now = _now()
    meta.update(text_status=status, text_checked_at=now, error={"code": code, "reason": reason[:120], "at": now, "tries": tries})
    rec = {"ident": ident, "kind": "book", "title": row["title"], "url": row["url"], "source": row["source"], "published_at": row["published_at"], "version": row["version"],
           "abstract": row["abstract"], "meta": meta}
    intake.intake(SHARD, pool.PUBLIC, rec, policy=policy_for(meta.get("rights", "")), via="session")
    return True


# ---- ndl_catalog（P0）----

def _month_next(month: str) -> str:
    y, m = int(month[:4]), int(month[4:])
    return f"{y + (m == 12)}{(m % 12) + 1:02d}"


def dataset_url(month: str, nn: int) -> str:
    return f"{DATASET_BASE}dataset_{month}_t_internet_{nn:02d}.zip"


def _process_dataset(data: bytes, settings: dict, start: int, limit: int) -> tuple[list[dict], int, bool]:
    """TSV の start 行目（0 始まり。全行の通し番号）から、対象の行を limit 件まで。(文書の列, 次の行番号, ファイルの終わりまで読んだか)。"""
    docs: list[dict] = []
    n = 0
    for n, row in enumerate(iter_tsv_rows(data)):
        if n < start:
            continue
        if len(docs) >= limit:
            return docs, n, False
        if not is_target(row, settings):
            continue
        d = catalog_doc(row)
        if d:
            docs.append(d)
    return docs, n + 1, True


async def ndl_catalog(ctx: Ctx) -> Result:
    from noesis.knowledge import quota

    res = ctx.begin()
    s = ctx.settings
    cur = ctx.cursor()
    month = cur.get("month") or s["month"]
    if s["month"] > month:      # 設定で新しい月を指定した → そこから
        cur = {}
        month = s["month"]
    nn, row = int(cur.get("nn", 1)), int(cur.get("row", 0))
    ok, why = await asyncio.to_thread(quota.has_room, SHARD)
    if not ok:
        ctx.notes.append(why)
        res.note = why
        return res
    if cur.get("done") == month:      # その月は取り終えた → 次の月の 01 があれば進む（月 1 回の確認）
        nxt = _month_next(month)
        try:
            status, _h, _b = await ctx.get(dataset_url(nxt, 1), accept="application/zip", headers={"Range": "bytes=0-0"}, max_bytes=1024)
        except net.NetError as exc:      # Range を無視して全体が返ってきた（1 KB を超えた）＝ファイルはある
            status = 200 if "大きすぎ" in str(exc) else 0
        if status in (200, 206):
            ctx.save_cursor(month=nxt, nn=1, row=0, done=None)
            ctx.more = True
            res.note = f"{nxt} の書誌が公開されていたので、続けて取ります"
        else:
            res.note = f"{month} までを取り終えています（{nxt} はまだ公開されていません）"
        return res
    if nn > s["max_file"]:
        ctx.save_cursor(month=month, done=month)
        return res
    url = dataset_url(month, nn)
    status, _h, body = await ctx.get(url, accept="application/zip", max_bytes=200 * 1024 * 1024)
    if status == 404:
        if nn == 1:
            ctx.notes.append(f"{month} の書誌のファイルがまだありません")
        else:
            ctx.save_cursor(month=month, nn=nn, row=0, done=month)
            ctx.notes.append(f"{month} の書誌を取り終えました（{nn - 1} ファイル）")
        res.note = "; ".join(ctx.notes)
        return res
    if status >= 400:
        raise net.HttpError(status)
    docs, nxt_row, finished = await asyncio.to_thread(_process_dataset, body, s, row, s["rows_per_run"])
    if docs:
        out = await asyncio.to_thread(writer.run, "knowledge.ndl_catalog", lambda: write_catalog(docs))
        res.done = out["created"] + out["updated"]
        ctx.notes.append(f"{url.rsplit('/', 1)[-1]}: 新規 {out['created']}・更新 {out['updated']}・取り込み済みで飛ばした {out['skipped']}")
    if finished:
        ctx.save_cursor(month=month, nn=nn + 1, row=0)
    else:
        ctx.save_cursor(month=month, nn=nn, row=nxt_row)
    ctx.more = True
    await asyncio.to_thread(quota.measure, SHARD)
    res.note = "; ".join(ctx.notes)
    return res


# ---- ndl_text（P1）----

class _Transient(Exception):
    def __init__(self, why: str, retry_after: float | None = None) -> None:
        super().__init__(why)
        self.retry_after = retry_after


def _classify(status: int, head: dict) -> str:
    """応答の扱い: ok・fallback（次の API を試す）・none（全文なし）・retry（一時の失敗）。"""
    if status == 200:
        return "ok"
    if status == 404:
        return "fallback"
    if status in (429,) or status >= 500:
        return "retry"
    return "none"


async def _fetch_zip(ctx: Ctx, url: str, max_mb: int) -> tuple[str, bytes, int]:
    try:
        status, head, body = await ctx.get(url, accept="application/zip", max_bytes=max_mb * 1024 * 1024)
    except net.NetError as exc:
        if "大きすぎ" in str(exc):
            return "none", b"", 0
        raise _Transient(f"通信の失敗: {str(exc)[:60]}") from exc
    kind = _classify(status, head)
    if kind == "retry":
        raise _Transient(f"HTTP {status}", net.parse_retry_after(head.get("retry-after")))
    return kind, body, status


async def fetch_book(ctx: Ctx, pid: str) -> tuple[str, str, bytes, Parsed | None, str, int]:
    """1 冊の全文を取る。(結果, ZIP の名前, ZIP, 解析した本文, 理由, 応答の番号)。結果: ok・no_fulltext（NDL が出していない）・failed（取れたが読めない）。一時の失敗は _Transient。"""
    max_mb = ctx.settings["zip_max_mb"]
    reason, code, saw_404, saw_bad = "", 0, 0, False
    for name, url, parse in (("layout.zip", LAYOUT_URL, parse_layout_zip), ("fulltext.zip", FULLTEXT_URL, parse_fulltext_zip)):
        kind, body, status = await _fetch_zip(ctx, url.format(pid=pid), max_mb)
        if kind == "ok":
            try:
                parsed = await asyncio.to_thread(parse, body)
            except (zipfile.BadZipFile, ValueError) as exc:
                reason, code, saw_bad = f"{name} を読めません（{str(exc)[:40]}）", 200, True
                continue
            if parsed.komas:
                return "ok", name, body, parsed, "", 200
            reason, code, saw_bad = f"{name} に本文がありません", 200, True
        elif kind == "none":
            if status == 403:      # "This PID is not allowed"（全文を出せない本）。fulltext も同じなので試さない
                return "no_fulltext", "", b"", None, "全文の提供がない本です（403 This PID is not allowed）", 403
            reason, code, saw_bad = (f"HTTP {status}" if status else "ZIP が大きすぎます"), status, True
        else:
            saw_404 += 1
    if saw_404 == 2 and not saw_bad:
        return "no_fulltext", "", b"", None, "layouttext・fulltext のどちらも 404 でした", 404
    return "failed", "", b"", None, reason or "全文を取れませんでした", code


async def ndl_text(ctx: Ctx) -> Result:
    from noesis import atlas_priority, connectors
    from noesis.knowledge import quota

    res = ctx.begin()
    s = ctx.settings
    cur = ctx.cursor()
    today = connectors.today()
    if cur.get("halt_day") == today:
        res.note = "429・5xx が続いたため、今日は止めています"
        return res
    if cur.get("halt_day"):
        ctx.save_cursor(halt_day=None, fail_streak=0)
    total = int(cur.get("total_fetched", 0))
    if not s.get("contact_registered") and total >= CONTACT_LIMIT:
        res.note = f"{CONTACT_LIMIT} 冊で止めています（NDL へ継続利用の連絡〔利用者登録〕が済んでいません。済ませたら設定の「連絡を済ませた」を入れてください）"
        return res
    ok, why = await asyncio.to_thread(quota.has_room, SHARD)
    if not ok:
        res.note = why
        return res
    left = min(connectors.budget_left(ctx.cid)["items"], max(0, s["daily_books"] - connectors.usage(ctx.cid)["items"]))
    picks = await asyncio.to_thread(atlas_priority.pick_for_text, min(s["books_per_run"], left), s)
    if not picks:
        res.note = "取りに行く本がありません（書誌を取り込む・全文のある本が残っていない）" if left > 0 else "今日の冊数に達しました"
        return res
    streak = int(cur.get("fail_streak", 0))
    for pick in picks:
        if left - res.done <= 0:
            break
        try:
            outcome, name, body, parsed, reason, code = await fetch_book(ctx, pick["pid"])
        except _Transient as exc:
            streak += 1
            wait = exc.retry_after or min(1800.0, s["backoff_seconds"] * (2 ** (streak - 1)))
            wait = min(float(wait), 1800.0)
            if streak >= 3:
                ctx.save_cursor(fail_streak=streak, halt_day=today, backoff_until=None)
                ctx.notes.append(f"{exc} が 3 回続いたため、今日は止めます")
            else:
                ctx.save_cursor(fail_streak=streak, backoff_until=time.time() + wait)
                ctx.notes.append(f"{exc}。{int(wait)} 秒あとにやり直します（{streak} 回目）")
                ctx.more, ctx.wait_s = True, wait
            break
        streak = 0
        if outcome == "ok":
            try:
                await asyncio.to_thread(writer.run, "knowledge.ndl_text", lambda: write_text(pick["pid"], name, body, parsed, pick["score"]))
                total += 1
            except Exception as exc:  # noqa: BLE001 - 1 冊が書けなくても、列の先頭で止まらず次の本へ（その本は「失敗」と記録して再試行しない）
                reason = f"書き込めません: {exc}"[:200]
                await asyncio.to_thread(writer.run, "knowledge.ndl_text", lambda: mark_unavailable(pick["pid"], "failed", reason, 0))
                ctx.notes.append(f"{pick['pid']}: {reason}")
        else:
            await asyncio.to_thread(writer.run, "knowledge.ndl_text", lambda: mark_unavailable(pick["pid"], outcome, reason, code))
            ctx.notes.append(f"{pick['pid']}: {reason}")
        res.done += 1      # 取れなかった本も 1 冊に数える（1 日の冊数の上限は通信の回数の上限でもある）
        ctx.save_cursor(fail_streak=0, backoff_until=None, total_fetched=total)
        if not s.get("contact_registered") and total >= CONTACT_LIMIT:
            ctx.notes.append(f"{CONTACT_LIMIT} 冊に達したため止めます（連絡が済んでいません）")
            break
    else:
        if len(picks) >= min(s["books_per_run"], left):
            ctx.more = True
    await asyncio.to_thread(quota.measure, SHARD)
    res.note = "; ".join(ctx.notes)[:300] or f"{res.done} 冊の全文を取りました"
    return res


# ---- ページの画像（IIIF）----

_page_locks: dict[int, asyncio.Lock] = {}
_page_last: dict[str, float] = {}      # 画像の取得の最後の時刻（monotonic。connector の min_gap を呼び出しをまたいで守る）
JPEG_MAGIC = b"\xff\xd8\xff"
PAGE_MAX_BYTES = 8 * 1024 * 1024


class PageError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class PageBusy(Exception):
    """同じページを別の要求が取りに行っている（202 で返す）。"""


_inflight: set[tuple[str, int, int]] = set()


async def fetch_page(pid: str, koma: int, width: int | None = None, *, cached_only: bool = False) -> bytes | None:
    """ページの画像を原本の置き場から。無ければ IIIF から 1 枚取って置き場へ溜める（connector の礼儀: 入・切・予算・直列・間隔・専用の User-Agent）。
    cached_only は置き場だけを見て、無ければ None（204）。同じページを別の要求が取っているあいだは PageBusy（202）。"""
    from noesis import connectors

    w = int(width or ndl_store.WIDTH_DEFAULT)
    name = ndl_store.page_name(koma, w)
    hit = await asyncio.to_thread(ndl_store.read, pid, name)
    if hit is not None or cached_only:
        return hit
    key = (pid, int(koma), w)
    if key in _inflight:
        raise PageBusy()
    _inflight.add(key)
    try:
        loop = asyncio.get_running_loop()
        lock = _page_locks.setdefault(id(loop), asyncio.Lock())
        async with lock:      # NDL へは 1 枚ずつ（直列）
            hit = await asyncio.to_thread(ndl_store.read, pid, name)
            if hit is not None:
                return hit
            ok, why = connectors.gate("ndl_text", manual=True)
            if not ok:
                raise PageError(503, why)
            ctx = Ctx("ndl_text", connectors.conf("ndl_text")["settings"], manual=True)
            ctx._last = _page_last.get("t", 0.0)      # noqa: SLF001  前の通信からの間隔は、呼び出しをまたいで守る
            url = IIIF_URL.format(pid=pid, koma=koma, digits=IIIF_DIGITS).replace("/full/1200,/", f"/full/{w},/")
            try:
                status, _h, body = await ctx.get(url, accept="image/jpeg", max_bytes=PAGE_MAX_BYTES)
            except connectors.BudgetStop:
                raise PageError(503, "1 日の通信量の予算に達したため止めています") from None
            except net.NetError as exc:
                raise PageError(502, "NDL から取れませんでした") from exc
            finally:
                _page_last["t"] = ctx._last      # noqa: SLF001
                connectors.note_usage("ndl_text", nbytes=ctx.nbytes, requests=ctx.requests)
            if status == 404:
                raise PageError(404, "そのページはありません")
            if status != 200 or not body.startswith(JPEG_MAGIC):
                raise PageError(502, f"NDL がページを返しませんでした（HTTP {status}）")
            await asyncio.to_thread(ndl_store.save, pid, name, body)
            return body
    finally:
        _inflight.discard(key)
