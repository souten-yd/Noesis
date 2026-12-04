"""知識の地図の点・線の上限の実測（`./hub.sh map-bench`）。上限の既定を測って決めるための道具（2026-11-29 利用者「後からベンチマークして決定できるように」）。

測るもの（点の数ごと: 1,500・3,000・5,000・10,000・20,000・50,000 が既定）:
- サーバー（things.overview。HTTP を含めない）: 時間（集計・点・線・孤立・配置の段ごと）・応答の大きさ（JSON と gzip）・メモリ（点の数ごとに別のプロセスで測るので、そのサイズの
  ピークの RSS）。まとまりの中（community_members）も同じ点の数で測る。
- 画面（Playwright。frontend/scripts/map-bench.mjs）: 地図を開いてから描き終わる（data-drawn）までの時間・拡大とドラッグ中の 1 コマの時間（P50・P95）と fps・ブラウザの JS ヒープ。
  ブラウザは `--browser chromium|firefox|webkit`。chromium の描画は `--gl gpu`（既定。実 GPU）か `--gl swiftshader`（ソフトウェア＝GPU の無い機器の下限の目安）。

データ:
- 既定は合成（一時の置き場に作る。まとまりごとの塊・べき乗の次数・線は点の 2.5〜3 倍・配置の座標つき）。`--real <データの置き場の写し>` を足すと、実データの写しでも測る
  （本物の置き場は渡さない。sqlite の backup で写した一時の置き場を渡す。この道具は渡された置き場へ書かない: 合成は別の置き場に作る）。
- 本物のデータには触れない。外へ通信しない（ブラウザはこの道具が起こした 127.0.0.1 のサーバーだけへ行く）。

結果: `--out` の置き場へ map-bench.json・map-bench.md。表の下に「既定の決め方」（サーバー 1 秒・描画 2 秒・操作 30fps 以内に収まる最大の点の数）を出す。
使い方: `./hub.sh map-bench [--sizes 1500,3000,...] [--no-browser] [--browser chromium] [--gl gpu|swiftshader] [--real DIR] [--out DIR] [--dir 作業の置き場]`
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import random
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SIZES = [1500, 3000, 5000, 10000, 20000, 50000]
# 既定の決め方の基準（利用者の方針: サーバー 1 秒・描画 2 秒・操作 30fps）
BUDGET = {"server_s": 1.0, "draw_s": 2.0, "fps": 30.0}


# ---- 合成データ ----

def build_synthetic(data_dir: Path, n_conn: int, n_iso: int, edge_ratio: float, seed: int) -> dict:
    """関係のある点 n_conn・孤立した点 n_iso の記事の DB を data_dir/news に作る（NOESIS_DATA を data_dir にして呼ぶ）。"""
    os.environ["NOESIS_DATA"] = str(data_dir)
    os.environ.setdefault("NOESIS_AUTO", "0")
    from sqlalchemy import text

    from noesis import db as news_db

    rng = random.Random(seed)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    n = n_conn + n_iso
    kinds = ["org", "model", "tool", "person", "other"]
    per = 40      # 1 つのまとまりの点の数
    n_comm = max(1, n_conn // per)
    comm_of = [(i // per) + 1 if i < n_conn else 0 for i in range(n)]
    eng = news_db.engine()
    t0 = time.perf_counter()
    cw = [1.0 / (i + 1) ** 0.8 for i in range(n_conn)]
    cum = []
    acc = 0.0
    for w in cw:
        acc += w
        cum.append(acc)
    edges: dict[tuple[int, int, str], tuple] = {}
    types = ["uses", "part_of", "supports", "competes", "implements", "replaces", "co_occurs"]
    target = int(n_conn * edge_ratio)
    while len(edges) < target:
        s = rng.choices(range(n_conn), cum_weights=cum)[0]
        if rng.random() < 0.7:      # まとまりの中
            c = s // per
            o = min(n_conn - 1, c * per + rng.randrange(per))
        else:
            o = rng.choices(range(n_conn), cum_weights=cum)[0]
        if s == o:
            continue
        typ = rng.choice(types)
        a, b = (s + 1, o + 1)
        if typ in ("competes", "co_occurs") and a > b:
            a, b = b, a
        edges.setdefault((a, b, typ), (rng.choice([0.2, 0.4, 0.6, 0.75, 0.9]), rng.randint(1, 6), now - timedelta(days=rng.random() ** 2 * 120)))
    deg = [0] * (n + 1)
    for a, b, _ in edges:
        deg[a] += 1
        deg[b] += 1
    with eng.begin() as c:
        c.execute(text("PRAGMA synchronous=OFF"))
        c.exec_driver_sql("INSERT INTO entities (id, key, name, type, first_seen, last_seen, article_count, sensitivity, ai_use) VALUES (?,?,?,?,?,?,?,'public','allowed')",
                          [(i + 1, f"ent{i}", f"Entity{i}", kinds[i % 5], now, now, max(1, deg[i + 1]) if i < n_conn else 1 + (i % 7)) for i in range(n)])
        c.exec_driver_sql("INSERT INTO relationships (subject_id, object_id, type, directed, confidence, status, evidence_count, last_at, activity_model, activity_version, activity_by, sensitivity, ai_use) VALUES (?,?,?,?,?,'extracted',?,?,'','','','public','allowed')",
                          [(a, b, typ, 0 if typ in ("competes", "co_occurs") else 1, conf, ev, last) for (a, b, typ), (conf, ev, last) in edges.items()])
        c.exec_driver_sql("INSERT INTO communities (id, name, size, rep_id, top_ids, computed_at) VALUES (?,?,?,?,?,?)",
                          [(k + 1, f"まとまり{k + 1}", per, k * per + 1, json.dumps([k * per + 1 + j for j in range(5)]), now) for k in range(n_comm)])
        c.exec_driver_sql("INSERT INTO entity_communities (entity_id, community_id) VALUES (?,?)", [(i + 1, comm_of[i]) for i in range(n_conn)])
        # 配置: まとまりを黄金角のらせんに置き、中はひまわりの種（夜の ForceAtlas2 の代わり。API・画面の測定には座標の有無だけが効く）
        rows = []
        mx = max(deg) or 1
        for i in range(n_conn):
            k, j = divmod(i, per)
            cr, ca = 60 * math.sqrt(k + 0.5) * 3, k * 2.399963
            r, a = 14 * math.sqrt(j + 0.5), j * 2.399963
            rows.append((i + 1, cr * math.cos(ca) + r * math.cos(a), cr * math.sin(ca) + r * math.sin(a), min(1.0, (deg[i + 1] / mx) ** 0.5)))
        c.exec_driver_sql("INSERT INTO map_layout (entity_id, x, y, importance) VALUES (?,?,?,?)", rows)
        c.exec_driver_sql("INSERT OR REPLACE INTO news_meta (key, value) VALUES ('map_layout_ver', '1'), ('map_layout_at', ?)", (now.isoformat(),))
    return {"nodes": n_conn, "isolated": n_iso, "edges": len(edges), "communities": n_comm, "build_s": round(time.perf_counter() - t0, 1)}


# ---- サーバーの測定（1 つの点の数 = 1 つのプロセス） ----

def _rss_mb() -> float:
    with open("/proc/self/status", encoding="utf-8") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


def measure_server_one(data_dir: str, size: int, runs: int) -> dict:
    """このプロセスで 1 つの点の数を測る（呼ぶ側が点の数ごとに別のプロセスにする＝ピークのメモリがその数のものになる）。"""
    os.environ["NOESIS_DATA"] = data_dir
    os.environ.setdefault("NOESIS_AUTO", "0")
    from noesis import db as news_db
    from noesis import settings, things

    news_db.engine()
    base = _rss_mb()
    ceil = settings.MAP_LIMIT_CEIL
    lim = {"nodes": size, "edges": min(ceil["edges"], size * 3), "isolated": 0, "community_nodes": min(size, ceil["community_nodes"]), "community_edges": min(size * 3, ceil["community_edges"])}
    scopes = ["public"]
    out: dict = {"size": size, "rss_base_mb": round(base, 1)}
    times, last_timing, o = [], {}, {}
    for r in range(runs):
        timing: dict = {}
        with news_db.session() as db:
            t = time.perf_counter()
            o = things.overview(db, scopes, limit=lim["nodes"], isolated=lim["isolated"], edges_max=lim["edges"], timing=timing)
            times.append(time.perf_counter() - t)
        last_timing = timing
    raw = json.dumps(o, ensure_ascii=False, separators=(",", ":")).encode()
    out.update({"nodes": len(o["nodes"]), "edges": len(o["edges"]), "with_relations": o["totals"]["with_relations"], "total_edges": o["totals"]["edges"],
                "seconds": round(statistics_median(times), 3), "seconds_first": round(times[0], 3), "stages": {k: round(v, 3) for k, v in last_timing.items()},
                "json_kb": round(len(raw) / 1000), "gzip_kb": round(len(gzip.compress(raw, 5)) / 1000), "rss_peak_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)})
    # まとまりの中: いちばん大きなまとまり（合成は 40 点なので、点の数を大きな 1 つのまとまりにして測れない＝全体の地図の線の取り出しと同じ SQL の経路を community 上限で 1 回測る）
    with news_db.session() as db:
        t = time.perf_counter()
        c = things.community_members(db, 1, scopes, limit=lim["community_nodes"], edges_max=lim["community_edges"])
        out["community_seconds"] = round(time.perf_counter() - t, 3)
        out["community_nodes"] = len(c["nodes"]) if c else 0
    return out


def statistics_median(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[len(xs) // 2]


def measure_server(data_dir: Path, sizes: list[int], runs: int, label: str) -> list[dict]:
    rows = []
    for s in sizes:
        p = subprocess.run([sys.executable, "-W", "ignore", "-m", "tools.map_bench", "--_one", str(data_dir), str(s), str(runs)], cwd=ROOT / "backend", capture_output=True, text=True, timeout=1800)
        if p.returncode != 0:
            rows.append({"size": s, "error": (p.stderr or p.stdout)[-400:]})
            print(f"[{label}] {s}: 失敗 {p.stderr[-200:]}", file=sys.stderr)
            continue
        row = json.loads(p.stdout.strip().splitlines()[-1])
        rows.append(row)
        print(f"[{label}] 点 {s}: {row['seconds']}s・{row['json_kb']}KB（gzip {row['gzip_kb']}KB）・RSS {row['rss_peak_mb']}MB・線 {row['edges']}")
    return rows


# ---- 画面の測定 ----

def measure_browser(data_dir: Path, sizes: list[int], browser: str, port: int, tmp: Path, gl: str = "gpu", viewport: tuple[int, int] = (1280, 800), cpu: int = 1, shots: str = "") -> list[dict]:
    node = shutil.which("node")
    if not node or not (ROOT / "frontend" / "node_modules" / "@playwright").exists():
        print("画面の測定には node と frontend/node_modules（Playwright）が要ります。--no-browser で飛ばせます", file=sys.stderr)
        return []
    if not (ROOT / "frontend" / "dist" / "index.html").exists():
        print("frontend/dist がありません。先に画面を build してください（cd frontend && npx tsc -b && npx vite build）。--no-browser で飛ばせます", file=sys.stderr)
        return []
    env = {**os.environ, "NOESIS_DATA": str(data_dir), "NOESIS_AUTO": "0", "NOESIS_HOST": "127.0.0.1", "NOESIS_PORT": str(port)}
    user, pw = "benchuser", "bench-" + "".join(random.Random(os.getpid()).choices("abcdefghijklmnop", k=12))
    subprocess.run([sys.executable, "-c", f"from noesis import auth; auth.create_admin({user!r}, {pw!r})"], cwd=ROOT / "backend", env=env, check=True, capture_output=True)
    log = open(tmp / "server.log", "w", encoding="utf-8")
    srv = subprocess.Popen([sys.executable, "-m", "noesis.cli", "run"], cwd=ROOT / "backend", env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        for _ in range(80):
            try:
                import urllib.request

                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=1).read()
                break
            except OSError:
                time.sleep(0.5)
        else:
            print("測定用のサーバーが起きませんでした", file=sys.stderr)
            return []
        # 点の数ごとに設定（map.limits）を書き換える: サーバーは呼ぶたびに設定のファイルを読む
        cfgs = []
        from noesis import settings

        for s in sizes:
            ceil = settings.MAP_LIMIT_CEIL
            cfgs.append({"size": s, "limits": {"nodes": min(s, ceil["nodes"]), "edges": min(s * 3, ceil["edges"]), "isolated": 0, "community_nodes": 1000, "community_edges": 5000}})
        spec = tmp / "spec.json"
        spec.write_text(json.dumps({"url": f"http://127.0.0.1:{port}", "user": user, "password": pw, "browser": browser, "gl": gl, "viewport": list(viewport), "cpu": cpu, "shots": shots, "settings_path": str(data_dir / "news" / "settings.json"), "cases": cfgs}), encoding="utf-8")
        p = subprocess.run([node, "scripts/map-bench.mjs", str(spec)], cwd=ROOT / "frontend", capture_output=True, text=True, timeout=3600, env={**os.environ, "NOESIS_DATA": str(data_dir)})
        if p.stderr.strip():
            print(p.stderr.strip()[-3000:], file=sys.stderr, flush=True)
        if p.returncode != 0:
            print("画面の測定が失敗しました:\n" + (p.stderr or p.stdout)[-1500:], file=sys.stderr)
            return []
        return json.loads(p.stdout.strip().splitlines()[-1])
    finally:
        srv.terminate()
        try:
            srv.wait(10)
        except subprocess.TimeoutExpired:
            srv.kill()
        log.close()


# ---- 表と既定の決め方 ----

def decide(rows: list[dict]) -> dict:
    """基準（サーバー 1 秒・描画 2 秒・操作 30fps）に収まる最大の点の数。画面の測定が無ければサーバーだけで決める。"""
    ok = []
    for r in rows:
        if r.get("error"):
            continue
        good = r["seconds"] <= BUDGET["server_s"]
        b = r.get("browser")
        if b and b.get("error"):
            good = False
        elif b:
            good = good and b["draw_s"] <= BUDGET["draw_s"] and b["fps_move"] >= BUDGET["fps"]
        if good:
            ok.append(r["size"])
    return {"max_ok": max(ok) if ok else None, "budget": BUDGET, "browser_included": any(r.get("browser") for r in rows)}


def markdown(report: dict) -> str:
    lines = [f"# 知識の地図の上限の実測（{report['at']}）", "", f"- データ: {report['dataset']}", f"- 機材: {report['machine']}", f"- ブラウザ: {report.get('browser') or '（測っていない）'}（ヘッドレス。描画: {report.get('renderer') or '-'}。画面: {report.get('screen') or '-'}）", ""]
    for name, block in report["tables"].items():
        lines += [f"## {name}", "", "| 点 | 線 | 集計+取り出し(s) | 集計 | 点 | 線 | 配置 | JSON(KB) | gzip(KB) | サーバー RSS(MB) | まとまり(s) | 描画(s) | 操作の P50(ms) | 操作の P95(ms) | 平均(ms) | fps | ブラウザ JS ヒープ(MB) |",
                  "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for r in block["rows"]:
            if r.get("error"):
                lines.append(f"| {r['size']} | 失敗: {r['error'][:60]} |" + " |" * 15)
                continue
            st, b = r["stages"], r.get("browser") or {}
            lines.append(f"| {r['nodes']} | {r['edges']} | {r['seconds']} | {st.get('rank', '')} | {st.get('nodes', '')} | {st.get('edges', '')} | {st.get('layout', '')} | {r['json_kb']} | {r['gzip_kb']} | {r['rss_peak_mb']} | "
                         f"{r['community_seconds']} | {b.get('draw_s', '-')} | {b.get('p50_ms', '-')} | {b.get('p95_ms', '-')} | {b.get('mean_ms', '-')} | {b.get('fps_move', '-')} | {b.get('heap_mb', '-')} |")
        for r in block["rows"]:
            if (r.get("browser") or {}).get("error"):
                lines.append(f"- 点 {r['size']} の画面の測定は失敗: {r['browser']['error'][:160]}")
        if any((r.get("browser") or {}).get("stages") for r in block["rows"]):
            lines += ["", "開いてからの段ごとの時刻（ms）: 応答が届く → 配置の組み立ての前 → 後 → グラフへ入れ始め → 描き終わり", "", "| 点 | 最初に描く点 | 応答(KB・圧縮後) | 応答(ms) | 応答が届く | 組み立ての前 | 後 | 入れ始め | 描き終わり（最初の 1 枚） | 全体が入る |", "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
            for r in block["rows"]:
                s = (r.get("browser") or {}).get("stages")
                if s:
                    lines.append(f"| {r['size']} | {(r.get('browser') or {}).get('first_nodes', '-')} | {s.get('api_kb')} | {s.get('api_ms')} | {s.get('api')} | {s.get('build0')} | {s.get('build1')} | {s.get('draw0')} | {s.get('drawn')} | {s.get('full') or '-'} |")
        d = block["decision"]
        lines += ["", f"既定の決め方: サーバー {BUDGET['server_s']} 秒・描画 {BUDGET['draw_s']} 秒・操作 {BUDGET['fps']:.0f}fps（P50 の逆数）以内に収まる最大の点の数 = **{d['max_ok']}**"
                  + ("" if d["browser_included"] else "（画面は測っていない＝サーバーだけの判断）"), ""]
    return "\n".join(lines)


def main() -> int:
    if len(sys.argv) >= 5 and sys.argv[1] == "--_one":
        print(json.dumps(measure_server_one(sys.argv[2], int(sys.argv[3]), int(sys.argv[4])), ensure_ascii=False))
        return 0
    ap = argparse.ArgumentParser(description="知識の地図の点・線の上限の実測")
    ap.add_argument("--sizes", default=",".join(str(s) for s in SIZES))
    ap.add_argument("--dir", default="", help="作業の置き場（既定は一時。終わったら消す）")
    ap.add_argument("--real", default="", help="実データの写しの置き場（NOESIS_DATA の形。本物は渡さない）")
    ap.add_argument("--out", default="", help="結果の置き場（既定は ./map-bench-結果/）")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--browser", default="chromium", choices=["chromium", "firefox", "webkit"])
    ap.add_argument("--gl", default="gpu", choices=["gpu", "swiftshader"], help="chromium の描画: gpu（実 GPU）・swiftshader（ソフトウェア。GPU の無い機器の下限の目安）")
    ap.add_argument("--viewport", default="1280x800", help="画面の大きさ（幅x高さ。768 未満の幅は携帯として開く＝タッチ・画素の密度 3）")
    ap.add_argument("--cpu", type=int, default=1, help="CPU を何分の 1 に遅くするか（chromium だけ。携帯の目安は 4）")
    ap.add_argument("--shots", default="", help="描き終わった画面の写真の置き場（空なら撮らない）")
    ap.add_argument("--runs", type=int, default=3, help="サーバーの測定の回数（中央値）")
    ap.add_argument("--edge-ratio", type=float, default=2.5, help="合成の線の数 / 関係のある点の数")
    ap.add_argument("--port", type=int, default=18799)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    sizes = sorted({int(x) for x in a.sizes.split(",") if x.strip()})
    work = Path(a.dir) if a.dir else Path(tempfile.mkdtemp(prefix="noesis-mapbench-"))
    work.mkdir(parents=True, exist_ok=True)
    out_dir = Path(a.out) if a.out else Path.cwd() / "map-bench-結果"
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"at": datetime.now().strftime("%Y-%m-%d %H:%M"), "machine": f"{os.cpu_count()} コア・{sys.platform}", "browser": None if a.no_browser else a.browser, "tables": {}, "dataset": ""}
    try:
        syn = work / "synthetic"
        # 点の数は最大の測定サイズ + 余り（上位を選ぶので、関係のある点が測る数より多いこと）
        n_conn = int(max(sizes) * 1.2)
        print(f"合成データを作ります（関係のある点 {n_conn}・線 {int(n_conn * a.edge_ratio)}・孤立 2000）…")
        info = build_synthetic(syn, n_conn, 2000, a.edge_ratio, a.seed)
        report["dataset"] = f"合成（点 {info['nodes']}・孤立 {info['isolated']}・線 {info['edges']}・まとまり {info['communities']}）"
        rows = measure_server(syn, sizes, a.runs, "合成")
        if not a.no_browser:
            vw, vh = (int(x) for x in a.viewport.lower().split("x"))
            br = measure_browser(syn, [r["size"] for r in rows if not r.get("error")], a.browser, a.port, work, a.gl, (vw, vh), max(1, a.cpu), a.shots)
            report["screen"] = f"{vw}×{vh}・CPU 1/{max(1, a.cpu)}"
            by = {b["size"]: b for b in br}
            for r in rows:
                r["browser"] = by.get(r["size"])
        report["renderer"] = next((r["browser"].get("renderer") for r in rows if (r.get("browser") or {}).get("renderer")), "")
        report["tables"]["合成データ"] = {"rows": rows, "decision": decide(rows)}
        if a.real:
            real = Path(a.real)
            rr = measure_server(real, sizes, a.runs, "実データの写し")
            seen: set = set()
            rr = [r for r in rr if r.get("error") or (r["nodes"], r["edges"]) not in seen and not seen.add((r["nodes"], r["edges"]))]      # 実データの点が足りない大きさは同じ結果なので 1 行にまとめる
            report["tables"]["実データの写し（サーバーのみ）"] = {"rows": rr, "decision": decide(rr)}
            report["dataset"] += f"・実データの写し {real.name}"
        (out_dir / "map-bench.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        (out_dir / "map-bench.md").write_text(markdown(report), encoding="utf-8")
        print(markdown(report))
        print(f"\n結果: {out_dir}/map-bench.json・map-bench.md")
    finally:
        if not a.dir:
            shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
