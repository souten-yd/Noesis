"""情報源の候補（CSV）を、本番と同じ取得の関所（probe・egress）で 1 件 1 回だけ確かめる道具。

使い方: ../.venv/bin/python tools/verify_candidates.py <CSV> <出力 JSONL> [--limit N]
- source_type が rss・atom・search_rss: GET して HTTP 状態・XML・最新日・件数・重複・言語・本文の有無・有料の気配を測る。
- source_type が web: トップを 1 回だけ GET し、<link rel=alternate> の RSS・Atom を見つけるところまで（クロールしない）。
- 並列は 2 本まで。同じホストへは 1 秒以上あける。robots.txt はホストごとに 1 回だけ取って守る。User-Agent は Noesis と同じ（net.UA）。
- 個人情報・鍵は送らない。ロボット確認・ログインの画面はすり抜けず「blocked／login」と記録するだけ。
"""
from __future__ import annotations

import asyncio
import csv
import json
import re
import statistics
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from noesis import probe, sources  # noqa: E402

CONCURRENCY = 2
HOST_GAP = 1.0
PAYWALL_WORDS = re.compile(r"subscribe to (?:read|continue)|subscription required|subscribers only|members? only|paywall|有料会員|有料記事|会員限定|購読者限定|続きを読むには|ログインして", re.I)
PAYWALL_HOSTS = ("wsj.com", "bloomberg.com", "ft.com", "nikkei.com", "economist.com", "nytimes.com", "technologyreview.com", "aviationweek.com", "flightglobal.com", "flightglobal", "janes.com")
_TAG = re.compile(r"<[^>]+>")
_KANA = re.compile(r"[぀-ヿ]")
_CJK = re.compile(r"[㐀-鿿]")

_host_last: dict[str, float] = {}
_host_lock = asyncio.Lock()
_robots: dict[str, "probe._Robots | None"] = {}


async def _pace(host: str) -> None:
    async with _host_lock:
        wait = _host_last.get(host, 0.0) + HOST_GAP - time.monotonic()
        _host_last[host] = time.monotonic() + max(wait, 0.0)
    if wait > 0:
        await asyncio.sleep(wait)


async def robots_ok(url: str) -> tuple[bool, str]:
    parts = urlsplit(url)
    host = parts.netloc
    if host not in _robots:
        await _pace(host)
        try:
            status, _h, body = await probe.http_fetch(f"{parts.scheme}://{host}/robots.txt")
            if 400 <= status < 500:
                _robots[host] = None
            elif status >= 500:
                _robots[host] = False  # type: ignore[assignment]
            else:
                _robots[host] = probe._Robots(body.decode("utf-8", "replace"))
        except probe.ProbeError:
            _robots[host] = False  # type: ignore[assignment]
    r = _robots[host]
    if r is None:
        return True, "no-robots"
    if r is False:
        return False, "robots-unreadable"
    return (r.allowed(url), "robots")


def _plain(s: str) -> str:
    return re.sub(r"\s+", " ", _TAG.sub(" ", s or "")).strip()


def analyse_feed(raw: bytes) -> dict:
    root = ET.fromstring(raw.lstrip(b"\xef\xbb\xbf \r\n\t"))
    ents = [e for e in root.iter() if sources._local(e.tag) in ("item", "entry")]
    titles, links, dates, summ, body, paywall, srcs = [], [], [], [], [], 0, set()
    for e in ents:
        f: dict[str, str] = {}
        for c in e:
            t = sources._local(c.tag)
            txt = (c.text or "").strip()
            if t == "link" and not txt and c.get("rel") in (None, "alternate"):
                f.setdefault("link", c.get("href", ""))
            elif t in ("description", "summary") and txt:
                f.setdefault("summary", txt)
            elif t in ("encoded", "content") and txt:
                f.setdefault("body", txt)
            elif t == "source":
                srcs.add(c.get("url") or txt)
            elif t in ("title", "link", "pubdate", "published", "updated", "date") and txt:
                f.setdefault(t, txt)
        titles.append(_plain(f.get("title", "")))
        links.append(f.get("link", ""))
        d = sources.parse_time(f.get("pubdate") or f.get("published") or f.get("updated") or f.get("date"))
        if d:
            dates.append(d)
        summ.append(len(_plain(f.get("summary", ""))))
        body.append(len(_plain(f.get("body", ""))))
        if PAYWALL_WORDS.search(f.get("summary", "") + f.get("body", "")):
            paywall += 1
    n = len(ents)
    sample = " ".join(titles[:20])
    kana = len(_KANA.findall(sample))
    cjk = len(_CJK.findall(sample))
    lang = "ja" if kana >= 3 else ("zh" if cjk > 10 else "en/other")
    uniq_t = len({t for t in titles if t})
    uniq_l = len({l for l in links if l})
    return {
        "count": n, "latest": max(dates).strftime("%Y-%m-%d") if dates else "", "oldest": min(dates).strftime("%Y-%m-%d") if dates else "",
        "dated": len(dates), "dup_title": n - uniq_t if n else 0, "dup_link": n - uniq_l if n else 0,
        "lang_detected": lang, "summary_med": int(statistics.median(summ)) if summ else 0, "body_med": int(statistics.median(body)) if body else 0,
        "has_fulltext": sum(1 for b in body if b > 800) , "paywall_hits": paywall, "titles": titles[:3], "links": links[:50], "gn_sources": len(srcs),
    }


async def get(url: str):
    """probe.fetch と同じ（リダイレクトは 3 回まで追う）。"""
    await _pace(urlsplit(url).netloc)
    return await probe.fetch(url)


async def check_feed(row: dict) -> dict:
    out = {"source_id": row["source_id"], "url": row["url"], "type": row["source_type"]}
    t0 = time.monotonic()
    ok, why = await robots_ok(row["url"])
    out["robots"] = why if ok else "DISALLOW:" + why
    if not ok:
        out["error"] = "robots"
        return out
    try:
        got = await get(row["url"])
        out.update(status=got.status, final_url=got.url, redirected=got.redirected, ctype=got.content_type[:60], bytes=len(got.body))
        out.update(analyse_feed(got.body))
    except probe.ProbeError as e:
        out.update(error=e.code, detail=e.detail[:100], status=e.status)
    except ET.ParseError as e:
        out.update(error="xml", detail=str(e)[:100], parse="not-xml" if probe.looks_like_html(got) else "bad-xml")
    except Exception as e:  # noqa: BLE001
        out.update(error="other", detail=f"{type(e).__name__}: {e}"[:100])
    out["ms"] = int((time.monotonic() - t0) * 1000)
    return out


async def check_site(row: dict) -> dict:
    out = {"source_id": row["source_id"], "url": row["url"], "type": "web"}
    t0 = time.monotonic()
    ok, why = await robots_ok(row["url"])
    out["robots"] = why if ok else "DISALLOW:" + why
    if not ok:
        out["error"] = "robots"
        return out
    try:
        got = await get(row["url"])
        out.update(status=got.status, final_url=got.url, redirected=got.redirected, bytes=len(got.body))
        if not probe.looks_like_html(got):
            out["error"] = "not-html"
        else:
            stop = probe.blocked_page(got)
            if stop:
                out["error"] = "blocked"
            page = probe.parse_html(got.text)
            out["title"] = probe._clean(page.title)[:80] if hasattr(probe, "_clean") else page.title[:80]
            out["feeds"] = probe.alternate_feeds(page, got.url)[:6]
            out["links"] = len(page.anchors)
    except probe.ProbeError as e:
        out.update(error=e.code, detail=e.detail[:100], status=e.status)
    except Exception as e:  # noqa: BLE001
        out.update(error="other", detail=f"{type(e).__name__}: {e}"[:100])
    out["ms"] = int((time.monotonic() - t0) * 1000)
    return out


async def main(csv_path: str, out_path: str, limit: int | None) -> None:
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8-sig")))[:limit]
    done = {json.loads(l)["source_id"] for l in open(out_path)} if Path(out_path).exists() else set()
    rows = [r for r in rows if r["source_id"] not in done]
    if "--only-web" in sys.argv:      # 433 件の CSV から Web サイト 300 件だけ（フィードは別の CSV で確かめ済みのとき、2 度取らない）
        rows = [r for r in rows if r["source_type"] == "web"]
    sem = asyncio.Semaphore(CONCURRENCY)
    fh = open(out_path, "a", encoding="utf-8")

    async def one(r):
        async with sem:
            res = await (check_site(r) if r["source_type"] == "web" else check_feed(r))
            fh.write(json.dumps(res, ensure_ascii=False) + "\n")
            fh.flush()

    await asyncio.gather(*(one(r) for r in rows))
    fh.close()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    lim = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else None
    if lim:
        args = [a for a in args if a != str(lim)]
    asyncio.run(main(args[0], args[1], lim))
