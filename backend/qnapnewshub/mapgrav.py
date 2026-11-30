"""知識の地図の「重力」の配置（ForceAtlas2）と点の大きさ（重要度）。夜にサーバーで計算して保存し、画面は保存した座標で出す。ARCHITECTURE 6 章。

- **使い方の数え**: 検索で当たった回数・カードを開いた回数は、メモリで数えて Write Coordinator のまとめ書きで保存する（entity_usage_daily＝日ごとの集計の表）。
  `note_search` / `note_card` はメモリに積むだけ（同じ点を 60 秒以内に数え直さない＝打鍵ごとの検索で膨らまない）。
- **重要度**（0〜1）: 直近 window_days 日の「検索で当たった回数」「カードを開いた回数」「記事での出現」と、関係の中心性（PageRank）を、それぞれ log(1+x) で縮めて最大で割り、
  設定（map.weights）の重みで混ぜる。最後に最大を 1 に合わせる。点の大きさ＝重要度（画面が決める）。
- **配置**: ForceAtlas2（Jacomy ら 2014）を依存なしの Python で書く。反発は点の重さ（（次数＋1）×（0.5＋重要度））の積に比例、引力は線の重み（根拠の数×確かさ）の LinLog、
  重力で中心へ（全点同じ強さ。重さに比例させると重い点が中心に固まって離れない）、outbound attraction distribution（点ごとの引力を（重さ／平均）^0.5 で割る＝大きな点どうしは離れ、小さな点は重い点の周りに集まる）。反発は Barnes-Hut（四分木の葉ごとに遠い塊を 1 点に畳む）。
- **銀河の形（2026-11-25）**: 重力は弱く・反発は強く・引力は線形（LinLog は切る）。中心に点が詰まるので、中心からの距離を円盤（どこでも同じ密度）へ寄せる（flatten_density）。次数 1 の葉は親の周りに放射状に並べ直す（radial_leaves）。
- **丸は必ず重ならない（2026-11-30）**: どの型の配置も最後に `separate`（近すぎる組を離し、重なりの組を数えて 0 でなければ全体を広げて繰り返す。画面は mapLayout.ts の separateCircles）。
- **流星（2026-11-30）**: もう 1 つの型。丸の大きさは次数が主・大きい点ほど中心・大きい点どうしは離れ・小さい点は親（最も強く結び付く大きい点）の周り。決まった置き方（`meteor_layout`）。座標は別の表 map_layout_meteor（銀河の map_layout は触らない）。
- **丸の大きさ**: 半径は 2〜9（radius。重要度を上位 5% の値で割って平方根・頭打ち。画面の radiusOf と同じ式）。ForceAtlas2 と葉の並べ直しのあと、重なっている組を離す（大きな点ほど動かさない）。
- **版**: 配置の値・式を変えたら LAYOUT_ALGO を上げる（news_meta の map_layout_algo と違えば、前回の座標を使わず作り直す）。
- **形を毎回変えない**: 前回の座標から始めて（新しい点は、つながる最も重い点の近くから）、短く整えるだけ。座標の表（map_layout）と版（news_meta の map_layout_ver）に保存する。
- 外へ通信しない。LLM を呼ばない。機密（confidential）の物は計算に入れない（public だけ）。
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, insert, select

from qnapnewshub import db as news_db
from qnapnewshub import settings, writer
from qnapnewshub.db import ArticleEntity, Entity, EntityUsage, MapLayout, MapLayoutMeteor, NewsItem, NewsMeta, Relationship

logger = logging.getLogger("qnapnewshub.mapgrav")
_UTC = timezone.utc

LAYOUT_MAX = 5000            # 配置する点の上限（次数＋最近の線の多い順）
DEDUP_SECONDS = 60           # 同じ（種類・点）を数え直さない間隔
USAGE_KEEP_DAYS = 120        # 日ごとの集計を残す日数
COLD_ITER, WARM_ITER, WARM_SPEED = 300, 60, 0.1
THETA = 1.2                  # Barnes-Hut の「遠い」の判定（葉の大きさ / 距離）
LEAF = 6
GRAVITY, SCALING, OUTBOUND, GMASS = 0.3, 4.0, 0.5, 0.0      # 銀河: 重力は弱く・反発は強く（Obsidian の「中心の力 弱・反発 強」に寄せる。2026-11-25）
LINLOG = 0.0                 # 引力の LinLog の割合（0＝線形＝ばねのように長さに比例。1＝LinLog）。LinLog は点を 1 つの球に詰めるので切る
LAYOUT_ALGO = 5              # 配置の値・式の版。変えたら上げる（前回の座標を使わず、最初から作り直す）
DEFAULT_MAP = {"window_days": 30, "weights": {"search": 0.25, "card": 0.15, "recent": 0.35, "centrality": 0.25}}


def map_config() -> dict:
    try:
        cfg = settings.load().get("map") or {}
    except Exception:  # noqa: BLE001
        cfg = {}
    w = {**DEFAULT_MAP["weights"], **(cfg.get("weights") or {})}
    return {"window_days": int(cfg.get("window_days", DEFAULT_MAP["window_days"])), "weights": {k: float(w[k]) for k in DEFAULT_MAP["weights"]}}


# ---- 数える（メモリ → まとめ書き） ----

_seen: dict[tuple[str, int], float] = {}
_seen_lock = threading.Lock()


def _today() -> str:
    return datetime.now(_UTC).strftime("%Y-%m-%d")


def _note(kind: str, ids: list[int], *, now: float | None = None) -> int:
    t = time.monotonic() if now is None else now
    fresh: list[int] = []
    with _seen_lock:
        if len(_seen) > 20000:
            for k in [k for k, v in _seen.items() if t - v > DEDUP_SECONDS]:
                del _seen[k]
        for i in dict.fromkeys(ids):
            if t - _seen.get((kind, i), -1e9) >= DEDUP_SECONDS:
                _seen[(kind, i)] = t
                fresh.append(int(i))
    if fresh:
        writer.get().stage_usage(_today(), kind, fresh)
    return len(fresh)


def note_search(ids: list[int], *, now: float | None = None) -> int:
    """検索で当たった点（上位の数件）を数える。"""
    return _note("search", ids[:10], now=now)


def note_card(entity_id: int, *, now: float | None = None) -> int:
    """カードを開いた点を数える。"""
    return _note("card", [entity_id], now=now)


def apply_usage(db, usage: dict[tuple[str, str, int], int]) -> None:
    """まとめ書きの中で、日ごとの集計の表へ足す（同じ day・kind・点の行へ加算）。"""
    for (day, kind, eid), n in usage.items():
        row = db.get(EntityUsage, (day, eid, kind))
        if row is None:
            if db.get(Entity, eid) is None:
                continue
            db.add(EntityUsage(day=day, entity_id=eid, kind=kind, n=int(n)))
        else:
            row.n = int(row.n) + int(n)
    db.flush()
    db.execute(delete(EntityUsage).where(EntityUsage.day < (datetime.now(_UTC) - timedelta(days=USAGE_KEEP_DAYS)).strftime("%Y-%m-%d")))


# ---- 重要度 ----

def _norm(vals: dict[int, float]) -> dict[int, float]:
    top = max(vals.values(), default=0.0)
    if top <= 0:
        return {}
    d = math.log1p(top)
    return {i: math.log1p(v) / d for i, v in vals.items() if v > 0}


def pagerank(adj: dict[int, dict[int, float]], damping: float = 0.85, iters: int = 30) -> dict[int, float]:
    n = len(adj)
    if n == 0:
        return {}
    rank = {i: 1.0 / n for i in adj}
    out = {i: sum(d.values()) for i, d in adj.items()}
    for _ in range(iters):
        nxt = {i: (1 - damping) / n for i in adj}
        dangling = sum(rank[i] for i in adj if out[i] <= 0)
        for i, nbrs in adj.items():
            if out[i] > 0:
                share = damping * rank[i] / out[i]
                for j, w in nbrs.items():
                    nxt[j] += share * w
        spread = damping * dangling / n
        rank = {i: v + spread for i, v in nxt.items()}
    return rank


def importance(ids: list[int], adj: dict[int, dict[int, float]], search: dict[int, float], card: dict[int, float], recent: dict[int, float], cfg: dict | None = None) -> dict[int, float]:
    """点ごとの重要度 0〜1（最大が 1）。各成分は log(1+x)/log(1+最大) に縮め、重みで混ぜる。成分が全部 0 の点は 0。"""
    w = (cfg or map_config())["weights"]
    comps = {"search": _norm(search), "card": _norm(card), "recent": _norm(recent), "centrality": _norm(pagerank(adj))}
    total = sum(max(0.0, v) for v in w.values()) or 1.0
    raw = {i: sum(max(0.0, w[k]) * comps[k].get(i, 0.0) for k in comps) / total for i in ids}
    top = max(raw.values(), default=0.0)
    return {i: (v / top if top > 0 else 0.0) for i, v in raw.items()}


# ---- ForceAtlas2（Barnes-Hut） ----

def _golden_start(ids: list[int], mass: dict[int, float]) -> dict[int, tuple[float, float]]:
    """前回の座標が無いときの始め: 重い点ほど中心に近いひまわりの並び（決まった順なので毎回同じ）。"""
    order = sorted(ids, key=lambda i: (-mass[i], i))
    ga = 2.399963229728653
    return {i: (math.sqrt(k + 0.5) * 18 * math.cos(k * ga), math.sqrt(k + 0.5) * 18 * math.sin(k * ga)) for k, i in enumerate(order)}


def _jitter(i: int) -> tuple[float, float]:
    a = ((i * 2654435761) % 3600) / 3600 * 2 * math.pi
    r = 25 + (i * 40503) % 20
    return r * math.cos(a), r * math.sin(a)


def forceatlas2(ids: list[int], adj: dict[int, dict[int, float]], mass: dict[int, float], init: dict[int, tuple[float, float]] | None = None, *, iterations: int | None = None,
                gravity: float | None = None, scaling: float | None = None, theta: float = THETA, start_speed: float = 1.0, outbound: float = OUTBOUND, gmass: float = GMASS, rad: dict[int, float] | None = None, linlog: float | None = None) -> dict[int, tuple[float, float]]:
    """ForceAtlas2。{点: (x, y)}。init が空でなければ（前回の座標）その続きから短く整える。同じ入力・同じ結果（乱数なし）。
    init に無い点は、つながる最も重い点（init にある）の近くから始める。"""
    n = len(ids)
    if n == 0:
        return {}
    gravity = GRAVITY if gravity is None else gravity      # 呼ぶときに決める（試験・評価で差し替えられる）
    scaling = SCALING if scaling is None else scaling
    linlog = LINLOG if linlog is None else linlog
    idx = {i: k for k, i in enumerate(ids)}
    warm = bool(init) and any(i in init for i in ids)
    iters = iterations if iterations is not None else (WARM_ITER if warm else COLD_ITER)
    start = _golden_start(ids, mass)
    px, py = [0.0] * n, [0.0] * n
    for i in sorted(ids, key=lambda i: (-mass[i], i)):
        k = idx[i]
        if init and i in init:
            px[k], py[k] = init[i]
        elif warm:
            anchor = None
            for j, w in sorted(adj.get(i, {}).items(), key=lambda t: (-mass.get(t[0], 0.0), t[0])):
                if init and j in init:
                    anchor = j
                    break
            if anchor is not None:
                jx, jy = _jitter(i)
                px[k], py[k] = init[anchor][0] + jx, init[anchor][1] + jy
            else:
                px[k], py[k] = start[i]
        else:
            px[k], py[k] = start[i]
    m = [mass[i] for i in ids]
    r = [rad.get(i, 0.0) for i in ids] if rad else None      # 丸の半径（近い組の反発は、丸の縁の間の距離で測る＝丸が重ならない向きに働く）
    nbr: list[list[tuple[int, float]]] = [[(idx[j], w) for j, w in adj.get(i, {}).items() if j in idx and j != i] for i in ids]
    avg_mass = sum(m) / n
    avg_mass = avg_mass or 1.0
    fx0, fy0 = [0.0] * n, [0.0] * n
    speed, speed_eff = (min(start_speed, WARM_SPEED) if warm else start_speed), 1.0
    for _ in range(iters):
        fx, fy = [0.0] * n, [0.0] * n
        _repulse(px, py, m, fx, fy, scaling, theta, r)
        for a in range(n):
            xa, ya, ma = px[a], py[a], m[a]
            sx = sy = 0.0
            comp = (ma / avg_mass) ** outbound      # 重い点ほど 1 本あたりの引力を小さく（大きな点どうしが離れ、小さな点が周りに残る）
            for b, w in nbr[a]:
                dx, dy = px[b] - xa, py[b] - ya
                d = math.hypot(dx, dy)
                if d > 1e-9:
                    f = w * (linlog * math.log1p(d) + (1.0 - linlog) * d) / d / comp      # 線形と LinLog の混ぜ + outbound attraction distribution
                    sx += dx * f
                    sy += dy * f
            fx[a] += sx
            fy[a] += sy
            d0 = math.hypot(xa, ya)
            if d0 > 1e-9:
                g = gravity * ma ** gmass / d0      # 中心へ（重さの gmass 乗。0 なら全点同じ強さ）
                fx[a] -= xa * g
                fy[a] -= ya * g
        swing = traction = 0.0
        sw = [0.0] * n
        for a in range(n):
            sw[a] = m[a] * math.hypot(fx[a] - fx0[a], fy[a] - fy0[a])
            swing += sw[a]
            traction += m[a] * math.hypot(fx[a] + fx0[a], fy[a] + fy0[a]) / 2
        jt = max(math.sqrt(0.05 * math.sqrt(n)), min(10.0, 0.05 * math.sqrt(n) * traction / (n * n)))      # FA2 の揺れの許容
        if swing > jt * traction and speed_eff > 0.05:
            speed_eff *= 0.5
        target = float("inf") if swing == 0 else jt * speed_eff * traction / swing
        speed = speed + min(target - speed, 0.5 * speed)
        for a in range(n):
            factor = speed / (1.0 + math.sqrt(speed * sw[a]))
            dxm, dym = fx[a] * factor, fy[a] * factor
            dl = math.hypot(dxm, dym)
            if dl > 200.0:
                dxm, dym = dxm * 200.0 / dl, dym * 200.0 / dl
            px[a] += dxm
            py[a] += dym
        fx0, fy0 = fx, fy
    cx = sum(px[a] * m[a] for a in range(n)) / sum(m)
    cy = sum(py[a] * m[a] for a in range(n)) / sum(m)
    return {ids[a]: (round(px[a] - cx, 2), round(py[a] - cy, 2)) for a in range(n)}


def _repulse(px: list[float], py: list[float], m: list[float], fx: list[float], fy: list[float], kr: float, theta: float, rad: list[float] | None = None) -> None:
    """反発（kr × m_i × m_j / d）。四分木の葉ごとに、遠い塊は 1 点（重さ・重心）に畳み、近い葉は点どうしを直接。"""
    n = len(px)
    minx, maxx, miny, maxy = min(px), max(px), min(py), max(py)
    size = max(maxx - minx, maxy - miny, 1.0) * 1.0001
    cells: list[list] = []      # [mass, cx, cy, size, children(list|None), members(list|None)]

    def build(members: list[int], x0: float, y0: float, s: float, depth: int) -> int:
        mm = sum(m[a] for a in members)
        cxm = sum(px[a] * m[a] for a in members) / mm
        cym = sum(py[a] * m[a] for a in members) / mm
        cid = len(cells)
        if len(members) <= LEAF or depth >= 24:
            cells.append([mm, cxm, cym, s, None, members])
            return cid
        cells.append([mm, cxm, cym, s, [], None])
        h = s / 2
        quad: list[list[int]] = [[], [], [], []]
        for a in members:
            quad[(1 if px[a] >= x0 + h else 0) + (2 if py[a] >= y0 + h else 0)].append(a)
        kids = cells[cid][4]
        for q in range(4):
            if quad[q]:
                kids.append(build(quad[q], x0 + (h if q & 1 else 0.0), y0 + (h if q & 2 else 0.0), h, depth + 1))
        return cid

    build(list(range(n)), minx, miny, size, 0)
    leaves = [c for c in range(len(cells)) if cells[c][5] is not None]
    for lf in leaves:
        lm, lx, ly, _s, _k, members = cells[lf]
        sx = sy = 0.0
        near: list[list[int]] = []
        stack = [0]
        while stack:
            c = stack.pop()
            cm, cx, cy, cs, kids, mem = cells[c]
            if c == lf:
                near.append(mem)
                continue
            dx, dy = lx - cx, ly - cy
            d2 = dx * dx + dy * dy
            if kids is None:
                near.append(mem)
            elif cs * cs < theta * theta * d2:
                inv = cm / d2 if d2 > 1e-12 else 0.0
                sx += dx * inv
                sy += dy * inv
            else:
                stack.extend(kids)
        for a in members:
            xa, ya, ma = px[a], py[a], m[a]
            ax = sx * ma * kr
            ay = sy * ma * kr
            for grp in near:
                for b in grp:
                    if b == a:
                        continue
                    dx, dy = xa - px[b], ya - py[b]
                    d2 = dx * dx + dy * dy
                    if d2 < 1e-6:
                        dx, dy, d2 = 0.01 * ((a - b) % 7 - 3 or 1), 0.01, 0.0001
                    if rad is not None:      # 縁の間の距離（重なっていれば距離に依らない強い反発）
                        d = math.sqrt(d2)
                        gap = d - rad[a] - rad[b]
                        k = kr * ma * m[b] / (gap * d) if gap > 1.0 else kr * ma * m[b] * 10.0 / d
                    else:
                        k = kr * ma * m[b] / d2
                    ax += dx * k
                    ay += dy * k
            fx[a] += ax
            fy[a] += ay


# ---- 丸が重ならない（半径は重要度から。画面と同じ式） ----

R_MIN, R_MAX, CAP_PCT = 2.0, 9.0, 0.95      # 丸の半径の幅（px 相当。最大は最小の約 4.5 倍）。画面（mapLayout.ts の radiusOf）と同じ式
OVERLAP_GAP = 3.0      # 丸の縁の最小の間隔（世界の単位。2026-11-25 に 1.0 から広げた＝スマホで丸がかぶる不具合）
EXTENT = 450.0              # 配置の広がり（中心から 90% の点まで。残りは外側に散らばる）。丸の半径 2〜9・葉の距離はこの単位
FLATTEN = 0.65              # 中心の密度を下げる割合（flatten_density）
LEAF_GAP = 5.0               # 葉と親の丸の縁の間（世界の単位）


def flatten_density(pos: dict[int, tuple[float, float]], target: float = EXTENT, blend: float = FLATTEN) -> dict[int, tuple[float, float]]:
    """中心の密度を下げる。中心からの距離を、順位から決めた「どこでも同じ密度の円盤」の距離と blend の割合で混ぜる（角度は変えない・順序は保つ）。
    弱い重力でも ForceAtlas2 は中心に点が詰まるので、銀河の円盤のように全体へ広げる。target は円盤の半径。"""
    n = len(pos)
    if n < 3:
        return pos
    order = sorted(pos, key=lambda i: (math.hypot(*pos[i]), i))
    ds = [math.hypot(*pos[i]) for i in order]
    ext = ds[min(n - 1, int(n * 0.9))] or 1.0
    out = {}
    for rank, i in enumerate(order):
        x, y = pos[i]
        d = ds[rank]
        if d < 1e-9:
            out[i] = (x, y)
            continue
        lin = d / ext * target
        uni = target * math.sqrt((rank + 0.5) / (n * 0.9))
        r = (1.0 - blend) * lin + blend * uni
        out[i] = (round(x / d * r, 2), round(y / d * r, 2))
    return out


def normalize_extent(pos: dict[int, tuple[float, float]], target: float = EXTENT) -> dict[int, tuple[float, float]]:
    """全体の広がり（中心から 90% の点までの距離）を target に合わせて拡大・縮小する。丸の半径・葉の距離が世界の単位で決まるので、広がりを毎回そろえる。"""
    if len(pos) < 2:
        return pos
    ds = sorted(math.hypot(x, y) for x, y in pos.values())
    ext = ds[min(len(ds) - 1, int(len(ds) * 0.9))]
    k = target / ext if ext > 1e-9 else 1.0
    return {i: (round(x * k, 2), round(y * k, 2)) for i, (x, y) in pos.items()}


def size_cap(imps) -> float:
    """重要度の上位 5% の値（これ以上は同じ大きさ＝頭打ち）。値が無い・0 なら 1。"""
    v = sorted(x for x in imps if x > 0)
    return v[min(len(v) - 1, int(len(v) * CAP_PCT))] if v else 1.0


def radius(importance: float, cap: float = 1.0) -> float:
    """点の半径。重要度を cap で割って平方根で縮め（少数の大きな点が突出しない）、cap 以上は頭打ち。幅は R_MIN〜R_MAX。"""
    t = math.sqrt(max(0.0, importance) / cap) if cap > 0 else 0.0
    return R_MIN + (R_MAX - R_MIN) * min(1.0, t)


def radial_leaves(adj: dict[int, dict[int, float]], pos: dict[int, tuple[float, float]], rad: dict[int, float], gap: float = LEAF_GAP) -> dict[int, tuple[float, float]]:
    """次数 1 の点（葉）を、つながる点（親）の周りに放射状に並べ直す（配置の後処理）。親から見て外向き（原点の反対）を始めに、全周へ等しい角度で。
    1 周に入らなければ外側へ輪を重ねる（輪ごとに半周の半分ずらす）。親の座標は変えない。親も次数 1（2 点だけの対）なら動かさない。決まった順で乱数なし。"""
    groups: dict[int, list[int]] = {}
    for i, nb in adj.items():
        if len(nb) == 1 and i in pos:
            (p,) = nb
            if p in pos and len(adj.get(p, {})) > 1:
                groups.setdefault(p, []).append(i)
    out = dict(pos)
    for p, leaves in groups.items():
        leaves.sort()
        px, py = pos[p]
        base = math.atan2(py, px) if (px or py) else 0.0
        rl = max(rad[i] for i in leaves)
        left, ring = list(leaves), 0
        while left:
            d = rad[p] + gap + rl + ring * (2 * rl + gap)
            cap = max(1, int(2 * math.pi * d / (2 * rl + 2.0)))
            take, left = left[:cap], left[cap:]
            step = 2 * math.pi / len(take)
            a0 = base + (ring % 2) * step / 2
            for k, i in enumerate(take):
                out[i] = (round(px + d * math.cos(a0 + k * step), 2), round(py + d * math.sin(a0 + k * step), 2))
            ring += 1
    return out


def _grid(ids: list[int], x: dict[int, float], y: dict[int, float], cell: float) -> dict[tuple[int, int], list[int]]:
    grid: dict[tuple[int, int], list[int]] = {}
    for i in ids:
        grid.setdefault((int(x[i] // cell), int(y[i] // cell)), []).append(i)
    return grid


def count_overlaps(ids: list[int], pos: dict[int, tuple[float, float]], rad: dict[int, float], gap: float = 0.0) -> int:
    """丸の縁の間が gap 未満の組の数（格子で近い組だけ見る。gap 0 なら「重なっている組」）。"""
    if len(ids) < 2:
        return 0
    cell = 2 * max(rad[i] for i in ids) + gap + 1e-6
    x = {i: pos[i][0] for i in ids}
    y = {i: pos[i][1] for i in ids}
    grid = _grid(ids, x, y, cell)
    n = 0
    for i in ids:
        cx, cy = int(x[i] // cell), int(y[i] // cell)
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                for j in grid.get((gx, gy), ()):
                    if j > i and math.hypot(x[i] - x[j], y[i] - y[j]) < rad[i] + rad[j] + gap:
                        n += 1
    return n


def remove_overlap(ids: list[int], pos: dict[int, tuple[float, float]], rad: dict[int, float], passes: int = 40, gap: float = OVERLAP_GAP) -> dict[int, tuple[float, float]]:
    """丸どうしが重ならないように、近すぎる組を離す（面積の大きい点ほど動かさない）。1 つの格子（1 マス＝最大の丸の直径＋gap）で隣のマスまで見る。決まった順で乱数なし。
    passes 回で収まらないことがある（密な所）ので、収まりの保証は separate が持つ。"""
    if not ids:
        return {}
    cell = 2 * max(rad[i] for i in ids) + gap + 1e-6
    x = {i: pos[i][0] for i in ids}
    y = {i: pos[i][1] for i in ids}
    area = {i: rad[i] ** 2 for i in ids}
    for _ in range(passes):
        grid = _grid(ids, x, y, cell)
        moved = 0
        for i in ids:
            cx, cy = int(x[i] // cell), int(y[i] // cell)
            for gx in (cx - 1, cx, cx + 1):
                for gy in (cy - 1, cy, cy + 1):
                    for j in grid.get((gx, gy), ()):
                        if j <= i:
                            continue
                        dx, dy = x[i] - x[j], y[i] - y[j]
                        d = math.hypot(dx, dy)
                        need = rad[i] + rad[j] + gap
                        if d >= need:
                            continue
                        if d < 1e-6:      # 同じ場所なら、決まった向きへ
                            ang = ((i * 2654435761 + j) % 3600) / 3600 * 2 * math.pi
                            dx, dy, d = math.cos(ang), math.sin(ang), 1.0
                        wi, wj = area[j], area[i]      # 重い（大きい）方ほど動かさない
                        mv = (need - d) * 1.02 / (wi + wj)
                        x[i] += dx / d * mv * wi
                        y[i] += dy / d * mv * wi
                        x[j] -= dx / d * mv * wj
                        y[j] -= dy / d * mv * wj
                        moved += 1
        if not moved:
            break
    return {i: (round(x[i], 2), round(y[i], 2)) for i in ids}


SEPARATE_ROUNDS = 40      # 収まらないときに全体を広げる回数の上限（1 回 8% ずつ。実際は数回で収まる）


def separate(ids: list[int], pos: dict[int, tuple[float, float]], rad: dict[int, float], gap: float = OVERLAP_GAP) -> dict[int, tuple[float, float]]:
    """丸が重ならないことの保証（どの型の配置も最後にこれを通す）。近すぎる組を離し（remove_overlap）、重なりの組を数えて 0 でなければ、全体を重心から 8% 広げてまた離す。
    広げると丸の大きさは変わらず間隔だけが増えるので、回を重ねれば必ず 0 になる（SEPARATE_ROUNDS で打ち切り。検査は gap の半分を割る組＝座標を小数 2 桁に丸めても重ならない余裕）。
    画面（frontend の separate）も同じ考え。"""
    if len(ids) < 2:
        return dict(pos)
    cur = {i: pos[i] for i in ids}
    for r in range(SEPARATE_ROUNDS + 1):
        cur = remove_overlap(ids, cur, rad, passes=40 if r == 0 else 20, gap=gap)
        if count_overlaps(ids, cur, rad, gap * 0.5) == 0:
            return cur
        cx = sum(p[0] for p in cur.values()) / len(cur)
        cy = sum(p[1] for p in cur.values()) / len(cur)
        cur = {i: (round(cx + (p[0] - cx) * 1.08, 2), round(cy + (p[1] - cy) * 1.08, 2)) for i, p in cur.items()}
    left = count_overlaps(ids, cur, rad, 0.0)
    if left:
        logger.warning("丸の重なりが %d 組残りました（広げる回数の上限）", left)
    return cur


# ---- 流星（もう 1 つの型。次数が主） ----

HUB_FRAC, HUB_MIN_DEG = 0.04, 3      # 大きい点（ハブ）＝次数の上位 4%（次数 3 以上）
HUB_SPACE = 1.8              # 大きい点の取り分（面積）の倍率＝大きい点どうしの間を広げる（反発）
PACK = 3.0                   # 取り分の見込み（丸の面積を、輪に詰めたときの余白込みで何倍にするか）


def meteor_score(adj: dict[int, dict[int, float]], imp: dict[int, float]) -> dict[int, float]:
    """流星の丸の大きさの元（0〜1）。関係の数（次数）が主（0.8）、既存の重要度が従（0.2）。次数は log で縮めて最大で割る。半径は radius()（銀河と同じ式）で決める。"""
    top = max((len(nb) for nb in adj.values()), default=0)
    d = math.log1p(top) or 1.0
    return {i: 0.8 * math.log1p(len(nb)) / d + 0.2 * imp.get(i, 0.0) for i, nb in adj.items()}


def meteor_roles(adj: dict[int, dict[int, float]], score: dict[int, float]) -> tuple[set[int], dict[int, int]]:
    """大きい点（次数の上位 HUB_FRAC）と、点ごとの親。大きい点は根（親なし）。
    大きくない点の親＝つながる大きい点のうち線の重みが最大のもの（同点は番号の小さい方）。大きい点につながらなければ、自分より大きい（score が上）点のうち線の重みが最大のもの。
    どちらも無い点（局所の頂点）も根。親をたどると必ず根に着く（score の大きい方へしか進まない）。"""
    k = max(1, int(len(adj) * HUB_FRAC))
    hubs = {i for i in sorted(adj, key=lambda i: (-len(adj[i]), i))[:k] if len(adj[i]) >= HUB_MIN_DEG}
    parent: dict[int, int] = {}
    for i, nb in adj.items():
        if i in hubs:      # 大きい点は根（中心の候補）。親を持たない
            continue
        bigger = [(w, -j) for j, w in nb.items() if (score[j], -j) > (score[i], -i)]
        cands = [c for c in bigger if -c[1] in hubs] or bigger      # 大きい点につながるなら、その中で最も強い点。なければ自分より大きい点の中で最も強い点
        if cands:
            parent[i] = -max(cands)[1]
    return hubs, parent


def meteor_layout(ids: list[int], adj: dict[int, dict[int, float]], score: dict[int, float]) -> dict[int, tuple[float, float]]:
    """流星の配置（決まった式・乱数なし。同じ入力は同じ形）。規則の優先度は (1) 丸が重ならない（最後に separate）(2) 関係の多い点は大きく中心に近い
    (3) 大きい点どうしは反発し合う (4) 大きくない点は親の周りに集まる。
    - 根（親のいない点）を score の大きい順に、中心から黄金角のひまわりで置く。1 つの根が取る面積は、その根につながる点すべての丸の面積の合計（大きい点は HUB_SPACE 倍）。
      大きい根ほど中心（2）、大きい点の取り分が広いので大きい点どうしは離れる（3＝反発の代わり）。
    - 根につながる点（子・孫…）は、根の周りの輪に深さの順に並べる（4）。同じ深さでは親の向きの順＝線が根から外へ向かって短く伸びる。
    ForceAtlas2 の形の力（重さに比例する重力・大きい点の反発・親への引力）で整える案は、5,000 点の実データで測ると中心の順位相関・親の近さが落ちた
    （始めの並びを崩す）ので採らなかった。数字は docs/ARCHITECTURE の「流星」に残す。"""
    if not ids:
        return {}
    cap = size_cap(score.values())
    rad = {i: radius(score[i], cap) for i in ids}
    hubs, parent = meteor_roles(adj, score)
    depth: dict[int, int] = {}

    def dep(i: int) -> int:
        chain = []
        while i not in depth and i in parent:
            chain.append(i)
            i = parent[i]
        base = depth.setdefault(i, 0)
        for k, c in enumerate(reversed(chain)):
            depth[c] = base + k + 1
        return depth[chain[0]] if chain else base

    for i in ids:
        dep(i)
    root_of: dict[int, int] = {}
    for i in sorted(ids, key=lambda i: depth[i]):      # 浅い方から: 親の根を引き継ぐ
        root_of[i] = root_of[parent[i]] if i in parent else i
    members: dict[int, list[int]] = {}
    for i in ids:
        members.setdefault(root_of[i], []).append(i)
    ga = 2.399963229728653
    out: dict[int, tuple[float, float]] = {}
    roots = sorted(members, key=lambda r: (-score[r], r))
    acc = 0.0
    for k, r in enumerate(roots):
        area = PACK * sum((rad[i] + OVERLAP_GAP) ** 2 * (HUB_SPACE if i in hubs else 1.0) for i in members[r])
        d = math.sqrt((acc + area / 2) / math.pi)
        rx, ry = d * math.cos(k * ga), d * math.sin(k * ga)
        out[r] = (rx, ry)
        acc += area
        ang = {r: math.atan2(ry, rx) if (rx or ry) else 0.0}      # 各点の、根から見た向き（子は親の向きの順に並べる）
        levels: dict[int, list[int]] = {}
        for i in members[r]:
            if i != r:
                levels.setdefault(depth[i], []).append(i)
        cur = rad[r] + OVERLAP_GAP      # 次の輪の内側の半径
        for lv in sorted(levels):
            row = sorted(levels[lv], key=lambda i: (ang[parent[i]], -score[i], i))
            at = 0
            while at < len(row):
                rl = rad[row[at]]
                dd = cur + rl
                circ = 2 * math.pi * dd
                take, used = [], 0.0
                while at < len(row) and (not take or used + 2 * rad[row[at]] + OVERLAP_GAP <= circ):
                    take.append(row[at])
                    used += 2 * rad[row[at]] + OVERLAP_GAP
                    at += 1
                step = 2 * math.pi / len(take)
                a0 = ang[parent[take[0]]]
                for q, i in enumerate(take):
                    ang[i] = a0 + q * step
                    out[i] = (rx + dd * math.cos(ang[i]), ry + dd * math.sin(ang[i]))
                cur = dd + max(rad[i] for i in take) + OVERLAP_GAP
    return separate(ids, {i: (round(x, 2), round(y, 2)) for i, (x, y) in out.items()}, rad)


# ---- 夜の計算 ----

def _read_inputs(now: datetime) -> dict:
    cfg = map_config()
    since_usage = (now - timedelta(days=cfg["window_days"])).strftime("%Y-%m-%d")
    since_art = now - timedelta(days=cfg["window_days"])
    with news_db.session() as db:
        public = {i for (i,) in db.execute(select(Entity.id).where(Entity.sensitivity == "public"))}
        rows = db.execute(select(Relationship.subject_id, Relationship.object_id, Relationship.confidence, Relationship.evidence_count, Relationship.type, Relationship.last_at)
                          .where(Relationship.sensitivity == "public")).all()
        score: dict[int, float] = {}
        edges: list[tuple[int, int, float]] = []
        recent_cut = now - timedelta(days=cfg["window_days"])
        for a, b, c, ev, t, last in rows:
            if a == b or a not in public or b not in public:
                continue
            w = float(c or 0.1) * (1.0 + math.log1p(int(ev or 0))) * (0.6 if t == "co_occurs" else 1.0)
            edges.append((a, b, w))
            rec = 2 if (last is not None and (last if last.tzinfo else last.replace(tzinfo=_UTC)) >= recent_cut) else 0
            for x in (a, b):
                score[x] = score.get(x, 0) + 1 + rec
        ids = [i for i, _ in sorted(score.items(), key=lambda t: (-t[1], t[0]))[:LAYOUT_MAX]]
        keep = set(ids)
        usage: dict[str, dict[int, float]] = {"search": {}, "card": {}}
        for eid, kind, n in db.execute(select(EntityUsage.entity_id, EntityUsage.kind, func.sum(EntityUsage.n)).where(EntityUsage.day >= since_usage).group_by(EntityUsage.entity_id, EntityUsage.kind)):
            if eid in keep and kind in usage:
                usage[kind][eid] = float(n)
        recent: dict[int, float] = {}
        for eid, n in db.execute(select(ArticleEntity.entity_id, func.count()).join(NewsItem, NewsItem.id == ArticleEntity.article_id)
                                 .where(NewsItem.published_at >= since_art).group_by(ArticleEntity.entity_id)):
            if eid in keep:
                recent[eid] = float(n)
        algo = db.get(NewsMeta, "map_layout_algo")
        same = algo is not None and algo.value == str(LAYOUT_ALGO)      # 配置の式の版が違えば、前回の座標は使わず最初から作る
        old = {int(e): (float(x), float(y)) for e, x, y in db.execute(select(MapLayout.entity_id, MapLayout.x, MapLayout.y))} if same else {}
        ver = db.get(NewsMeta, "map_layout_ver")
    adj: dict[int, dict[int, float]] = {i: {} for i in ids}
    for a, b, w in edges:
        if a in keep and b in keep:
            adj[a][b] = adj[a].get(b, 0.0) + w
            adj[b][a] = adj[b].get(a, 0.0) + w
    return {"ids": ids, "adj": adj, "search": usage["search"], "card": usage["card"], "recent": recent, "old": old, "ver": int(ver.value) if ver and ver.value.isdigit() else 0, "cfg": cfg}


def compute(inputs: dict, *, iterations: int | None = None) -> dict:
    ids, adj = inputs["ids"], inputs["adj"]
    imp = importance(ids, adj, inputs["search"], inputs["card"], inputs["recent"], inputs["cfg"])
    mass = {i: (len(adj[i]) + 1) * (0.5 + imp[i]) for i in ids}
    cap = size_cap(imp.values())
    rad = {i: radius(imp[i], cap) for i in ids}
    pos = forceatlas2(ids, adj, mass, inputs["old"], iterations=iterations, rad=rad)
    pos = normalize_extent(pos)
    pos = flatten_density(pos)      # 中心に詰まらないよう円盤状に広げる
    pos = radial_leaves(adj, pos, rad)      # 葉は親の周りに放射状に
    pos = separate(ids, pos, rad)      # 丸が重ならない保証（0 になるまで離し、収まらなければ広げる）
    score = meteor_score(adj, imp)
    return {"pos": pos, "importance": imp, "mass": mass, "meteor": {"pos": meteor_layout(ids, adj, score), "score": score}}      # 流星は前回の座標を使わず、決まった式で毎回作る（銀河の座標は触らない）


def save(result: dict, ver: int, seconds: float) -> None:
    pos, imp = result["pos"], result["importance"]

    def do() -> None:
        with news_db.session() as db:
            db.execute(delete(MapLayout))
            db.execute(delete(MapLayoutMeteor))
            met = result.get("meteor") or {"pos": {}, "score": {}}
            if met["pos"]:
                db.execute(insert(MapLayoutMeteor), [{"entity_id": i, "x": x, "y": y, "importance": round(met["score"].get(i, 0.0), 4)} for i, (x, y) in met["pos"].items()])
            if pos:
                db.execute(insert(MapLayout), [{"entity_id": i, "x": x, "y": y, "importance": round(imp.get(i, 0.0), 4)} for i, (x, y) in pos.items()])
            for key, value in (("map_layout_ver", str(ver)), ("map_layout_algo", str(LAYOUT_ALGO)), ("map_layout_at", datetime.now(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ")),
                               ("map_layout_stat", json.dumps({"nodes": len(pos), "seconds": round(seconds, 1)}))):
                row = db.get(NewsMeta, key)
                if row is None:
                    db.add(NewsMeta(key=key, value=value))
                else:
                    row.value = value
            db.commit()

    writer.run("news.map_layout", do, user=False)


def compute_and_save(now: datetime | None = None) -> dict:
    """夜: 重要度と配置を計算して保存する（計算は書き手の外。保存だけ書き手で 1 トランザクション）。"""
    started = time.monotonic()
    inputs = _read_inputs(now or datetime.now(_UTC))
    result = compute(inputs)
    secs = time.monotonic() - started
    save(result, inputs["ver"] + 1, secs)
    logger.info("地図の配置を計算しました（%d 点・%.1f 秒・版 %d）", len(result["pos"]), secs, inputs["ver"] + 1)
    return {"nodes": len(result["pos"]), "seconds": round(secs, 1), "version": inputs["ver"] + 1}
