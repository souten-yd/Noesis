"""Sitemap の自動発見と差分（S2。調査 2.2 の Crawl4AI の URL seeder の順「robots.txt の Sitemap 行 → 既定の場所 → index をたどる」を真似た）。

- 発見: 登録するのはサイトのトップ（https://example.com/）でも sitemap の URL でもよい。トップなら、robots.txt の `Sitemap:` の行（同じホストのものだけ）と
  既定の場所（/sitemap.xml・/sitemap_index.xml・/news-sitemap.xml）を順に試し、読めた sitemap（最大 MAX_ROOTS 本）を起点にする。RSS の有る・無いは問わない。
- たどる: index は深さ MAX_DEPTH・1 サイト 1 回あたり MAX_FILES ファイルまで。新しい lastmod の子から。子の lastmod が前回と同じなら取り直さない。
- 差分: 前回の最大の日時（hw）より新しい（猶予 GRACE_DAYS）か、日時の無い URL で前に出していないものだけを候補にする。前に出した印（URL＋日時のハッシュ）は 3000 件まで。
  状態はサイトごとに connector-state.json の sitemap.sites.<host>（小さい: 印は 10 桁のハッシュ）。
- News sitemap（Google の仕様。news:news の news:title・news:publication_date）の題・日時を使う。無ければ URL から作った題と lastmod。
- 守ること: robots.txt（通信は connectors.Ctx.get の関所・予算・間隔、ホストの礼儀は politeness）。同じホストの URL だけ。DTD・実体は断る。取れた物は L0（URL・題・日付）まで。本文は取らない。
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit

from qnapnewshub import connectors, net, sources

DEFAULT_PATHS = ("/sitemap.xml", "/sitemap_index.xml", "/news-sitemap.xml")
MAX_ROOTS = 3
MAX_DEPTH = 2
MAX_FILES = 8
GRACE_DAYS = 2
REDISCOVER_SECONDS = 7 * 86400      # 見つけた sitemap の場所を覚えておく日数（過ぎるか読めなくなったら探し直す）
MAX_SEEN = 3000
MAX_CHILDREN = 200
MAX_BYTES = 10 * 1024 * 1024
_UTC = timezone.utc
_XML = re.compile(r"\.(xml|xml\.gz|gz|txt)$", re.I)


def is_sitemap_url(url: str) -> bool:
    """登録された URL が sitemap そのものか（トップのページや /news/ のような道は、発見の対象）。"""
    path = urlsplit(url).path.lower()
    return bool(_XML.search(path)) or "sitemap" in path


def parse_rich(raw: bytes) -> tuple[str, list[dict]]:
    """sitemap・index の XML を ("urlset"|"index", [{loc, lastmod, title, pub}]) にする。title・pub は News sitemap の news:title・news:publication_date。
    DTD・実体は断る（conn_impl.parse_sitemap と同じ守り）。形が違えば ValueError。"""
    import xml.etree.ElementTree as ET

    from qnapnewshub import conn_impl

    raw = conn_impl._decompress(raw)  # noqa: SLF001 - 展開の上限・gzip の判定を使い回す
    if b"<!doctype" in raw[:4096].lower() or b"<!entity" in raw[:20000].lower():
        raise ValueError("DTD・実体を含む sitemap は読みません")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError("sitemap の XML を読めません") from exc
    kind = root.tag.rsplit("}", 1)[-1].lower()
    if kind not in ("urlset", "sitemapindex"):
        raise ValueError("sitemap の形ではありません")
    rows = []
    for el in root:
        row = {"loc": "", "lastmod": "", "title": "", "pub": ""}
        for node in el.iter():
            tag = node.tag.rsplit("}", 1)[-1].lower()
            text = (node.text or "").strip()
            if tag == "loc" and not row["loc"]:
                row["loc"] = text
            elif tag == "lastmod" and not row["lastmod"]:
                row["lastmod"] = text
            elif tag == "title" and not row["title"] and node.tag.endswith("}title") and "news" in node.tag:
                row["title"] = text
            elif tag == "publication_date" and not row["pub"]:
                row["pub"] = text
        if row["loc"]:
            rows.append(row)
    return ("index" if kind == "sitemapindex" else "urlset"), rows


def _when(row: dict) -> datetime | None:
    return sources.parse_time(row.get("pub") or row.get("lastmod"))


def _mark(row: dict) -> str:
    return hashlib.sha1(f"{row['loc']}|{row.get('lastmod', '')}|{row.get('pub', '')}".encode()).hexdigest()[:10]


def site_state(host: str) -> dict:
    return connectors.state("sitemap").setdefault("sites", {}).setdefault(host, {})


def select_new(rows: list[dict], st: dict) -> list[dict]:
    """前回との差分: 前回の最大の日時（st["hw"]）から猶予を引いた日時より新しい物、日時の無い物は前に出していない物だけ。通信をしない純粋な関数（状態は更新しない）。"""
    seen = set(st.get("seen") or [])
    hw = sources.parse_time(st.get("hw")) if st.get("hw") else None
    floor = hw - timedelta(days=GRACE_DAYS) if hw else None
    out = []
    for row in rows:
        if _mark(row) in seen:
            continue
        when = _when(row)
        if when is not None and floor is not None and when < floor:
            continue
        out.append(row)
    return out


def remember(st: dict, emitted: list[dict]) -> None:
    """出した行を状態へ（印は新しい方を MAX_SEEN 件まで・最大の日時）。"""
    seen = [*(st.get("seen") or []), *[_mark(r) for r in emitted]]
    st["seen"] = list(dict.fromkeys(seen))[-MAX_SEEN:]
    whens = [w for w in (_when(r) for r in emitted) if w]
    old = sources.parse_time(st["hw"]) if st.get("hw") else None
    best = max([*whens, *([old] if old else [])], default=None)
    if best:
        st["hw"] = best.astimezone(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _same_host(url: str, host: str) -> str | None:
    safe = sources.safe_url(url)
    return safe if safe and (urlsplit(safe).hostname or "").lower() == host else None


def candidate_urls(origin: str, host: str, declared: list[str]) -> list[str]:
    """発見の候補の順: robots.txt の Sitemap 行（同じホストだけ）→ 既定の場所。"""
    parts = urlsplit(origin)
    base = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
    out = [u for u in (_same_host(d, host) for d in declared) if u]
    out += [base + p for p in DEFAULT_PATHS]
    return list(dict.fromkeys(out))


class Crawl:
    """1 サイト 1 回ぶんの sitemap のたどり（ファイルの数の上限を共有する）。"""

    def __init__(self, ctx, host: str, allowed, st: dict):
        self.ctx, self.host, self.allowed, self.st = ctx, host, allowed, st
        self.files = 0
        self.rows: list[dict] = []
        self.skipped_unchanged = 0

    async def fetch(self, url: str):
        """sitemap を 1 ファイル取る。失敗は None（理由は notes）。ファイル数の上限を超えたら取らない。"""
        if self.files >= MAX_FILES:
            return None
        self.files += 1
        try:
            status, _, body = await self.ctx.get(url, accept="application/xml,text/xml,*/*", max_bytes=MAX_BYTES, with_key=False)
        except net.HttpError as exc:
            self.ctx.notes.append(f"{self.host}: sitemap が取れません（HTTP {exc.status}）")
            return None
        if status >= 400:
            if status != 404:
                self.ctx.notes.append(f"{self.host}: sitemap が取れません（HTTP {status}）")
            return None
        try:
            return parse_rich(body)
        except ValueError as exc:
            self.ctx.notes.append(f"{self.host}: {exc}")
            return None

    async def walk(self, url: str, depth: int = 0, first=None) -> bool:
        """url の sitemap をたどる。読めたら True。index は新しい子から、前回と同じ lastmod の子は取り直さない。"""
        got = first or await self.fetch(url)
        if got is None:
            return False
        kind, rows = got
        if kind == "urlset":
            self.rows.extend(rows)
            return True
        if depth >= MAX_DEPTH:
            return True
        children = self.st.setdefault("children", {})
        ordered = sorted(rows, key=lambda r: r["lastmod"], reverse=True)
        for row in ordered:
            child = _same_host(row["loc"], self.host)
            if not child or not self.allowed(child):
                continue
            if row["lastmod"] and children.get(child) == row["lastmod"]:
                self.skipped_unchanged += 1
                continue
            if self.files >= MAX_FILES:
                break
            if await self.walk(child, depth + 1):
                children[child] = row["lastmod"]
        if len(children) > MAX_CHILDREN:
            for k in list(children)[: len(children) - MAX_CHILDREN]:
                children.pop(k)
        return True


async def find_roots(ctx, origin: str, host: str, rules, allowed, crawl: Crawl) -> list[tuple[str, tuple]]:
    """発見: 候補を順に取り、読めた sitemap（最大 MAX_ROOTS 本）を (url, 取れた中身) で返す。取った中身は、たどりの再取得を避けるために渡す。"""
    found = []
    for url in candidate_urls(origin, host, rules.sitemaps() if rules is not None else []):
        if len(found) >= MAX_ROOTS or crawl.files >= MAX_FILES:
            break
        if not allowed(url):
            continue
        got = await crawl.fetch(url)
        if got is not None:
            found.append((url, got))
    return found


# ---- 候補の提案（登録済みの取得先のドメインから。通信しない） ----

_API_FORMATS = ("github", "codeberg", "reddit", "hackernews", "huggingface", "steam", "search", "arxiv", "discourse")


def suggestions(limit: int = 50) -> list[dict]:
    """登録済みの取得先（RSS・一覧の巡回）のドメインのうち、sitemap のサイトにまだ入れていない物。{domain, url, sources, has_feed, added}。
    RSS の有る・無いは問わない（RSS の無い一覧の巡回のサイトは追加の道になる）。入れるのは利用者（画面で「調べる」→「追加」）。通信はしない。"""
    from qnapnewshub import sourcemgr

    cfg = sources.load_config()
    have = {(urlsplit(x["url"]).hostname or "").lower() for x in connectors.conf("sitemap")["settings"].get("sites", [])}
    by: dict[str, dict] = {}
    for e in sourcemgr.entries(cfg):
        if not e["enabled"] or e["format"] in _API_FORMATS or not e["domain"]:
            continue
        dom = e["domain"].lower()
        row = by.setdefault(dom, {"domain": dom, "url": f"https://{dom}/", "sources": 0, "has_feed": False, "added": dom in have})
        row["sources"] += 1
        row["has_feed"] = row["has_feed"] or e["format"] == "rss"
    out = [r for r in by.values() if not r["added"]]
    out.sort(key=lambda r: (-r["sources"], r["domain"]))
    return out[:limit]


async def probe_site(ctx, url: str, rules, allowed) -> dict:
    """画面の「調べる」: 発見だけを 1 回（最大 MAX_ROOTS 本）。{host, roots: [{url, kind, urls, newest, news}]}。文書は作らない。"""
    host = (urlsplit(url).hostname or "").lower()
    crawl = Crawl(ctx, host, allowed, {})
    roots = await find_roots(ctx, url, host, rules, allowed, crawl)
    out = []
    for root_url, (kind, rows) in roots:
        whens = [w for w in (_when(r) for r in rows) if w]
        out.append({"url": root_url, "kind": kind, "urls": len(rows), "newest": max(whens).strftime("%Y-%m-%d") if whens else "", "news": any(r.get("pub") for r in rows)})
    return {"host": host, "roots": out}
