"""目的: 知識の地図の ①「丸と丸は必ず重ならない」の保証（どの型の配置も最後に separate を通す）と ②新しい型「流星」（次数が主・大きい点ほど中心・大きい点どうしは離れる・小さい点は親の周り）の試験。
  外へ通信しない・LLM は呼ばない。5,000 点の密なグラフでも 0 になること・流星の計算時間の上限・流星を足しても銀河の座標が変わらないこと・API が流星の座標を返すことを見る。
根拠: 利用者の指示（2026-11-30「丸と丸は必ず重ならず、間を空ける（どの型でも）」「新しい型『流星』: 丸は重ならない＞関係の多い点は大きく中心に近い＞大きい点どうしは反発＞大きい点の周りに小さい点が集まる」）。
  実データ（5,000 点）で、保存した配置に重なりが 5,317 組（間隔 0）残っていた（remove_overlap が 40 回で収まり切らない）ことが原因。"""
from __future__ import annotations

import math
import random
import time

from sqlalchemy import select

from qnapnewshub import mapgrav
from qnapnewshub import db as news_db
from qnapnewshub.db import MapLayout, MapLayoutMeteor
from tests.test_things import _link


def _scale_free(n: int, seed: int = 7, m: int = 2) -> dict[int, dict[int, float]]:
    """優先的選択（次数の多い点へつながりやすい）のグラフ。実データのように少数のハブと多数の葉ができる。"""
    rnd = random.Random(seed)
    adj: dict[int, dict[int, float]] = {1: {2: 1.0}, 2: {1: 1.0}}
    pool = [1, 2]
    for i in range(3, n + 1):
        adj[i] = {}
        for t in {rnd.choice(pool) for _ in range(m if i % 3 else 1)}:
            adj[i][t] = adj[t][i] = rnd.uniform(0.3, 2.0)
            pool += [i, t]
    return adj


def _inputs(adj):
    ids = list(adj)
    return {"ids": ids, "adj": adj, "search": {}, "card": {}, "recent": {i: float(len(adj[i])) for i in ids}, "old": {}, "cfg": mapgrav.map_config()}


def _rad(out_imp: dict[int, float], pos):
    cap = mapgrav.size_cap(out_imp.values())
    return {i: mapgrav.radius(out_imp[i], cap) for i in pos}


def _ranks(v: list[float]) -> list[float]:
    order = sorted(range(len(v)), key=lambda k: v[k])
    r = [0.0] * len(v)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
            j += 1
        for q in range(i, j + 1):
            r[order[q]] = (i + j) / 2
        i = j + 1
    return r


def _spearman(a: list[float], b: list[float]) -> float:
    ra, rb = _ranks(a), _ranks(b)
    n = len(a)
    m = (n - 1) / 2
    va, vb = sum((x - m) ** 2 for x in ra), sum((y - m) ** 2 for y in rb)
    return sum((x - m) * (y - m) for x, y in zip(ra, rb)) / math.sqrt(va * vb)


def _nn_mean(sub: list[int], pos) -> float:
    cell, grid = 60.0, {}
    for i in sub:
        grid.setdefault((int(pos[i][0] // cell), int(pos[i][1] // cell)), []).append(i)
    tot = 0.0
    for i in sub:
        cx, cy = int(pos[i][0] // cell), int(pos[i][1] // cell)
        best, w = 1e18, 1
        while best > (w - 1) * cell and w < 60:
            for gx in range(cx - w, cx + w + 1):
                for gy in range(cy - w, cy + w + 1):
                    for j in grid.get((gx, gy), ()):
                        if j != i:
                            best = min(best, math.hypot(pos[i][0] - pos[j][0], pos[i][1] - pos[j][1]))
            w += 1
        tot += best
    return tot / len(sub)


def test_separate_guarantees_zero_overlap_even_when_everything_is_stacked():
    """目的: separate は、5,000 個の丸が狭い円盤に詰め込まれて（重なりだらけ）いても、重なりの組を 0 にして返す（収まらなければ全体を広げる）。間隔も gap の半分以上ある。同じ場所の点も離れる。
    根拠: 実データで remove_overlap だけだと 5,317 組が重なったまま保存された（2026-11-30 の測定）。"""
    rnd = random.Random(1)
    ids = list(range(1, 5001))
    pos = {i: (rnd.uniform(-150, 150), rnd.uniform(-150, 150)) for i in ids}
    pos[2] = pos[1]
    rad = {i: 2.0 + 7.0 * rnd.random() ** 2 for i in ids}
    assert mapgrav.count_overlaps(ids, pos, rad) > 1000
    t0 = time.monotonic()
    out = mapgrav.separate(ids, pos, rad)
    assert time.monotonic() - t0 < 60
    assert mapgrav.count_overlaps(ids, out, rad, 0.0) == 0
    assert mapgrav.count_overlaps(ids, out, rad, mapgrav.OVERLAP_GAP * 0.5) == 0


def test_galaxy_and_meteor_have_zero_overlaps_on_dense_5000_graph():
    """目的: 密な 5,000 点のグラフで、銀河も流星も、丸（半径は各型の大きさの元から）の重なりが 0。間隔は OVERLAP_GAP の半分以上。銀河は力の回数を減らして試験を速くする（重なりの保証は力の回数に依らない）。
    根拠: 利用者の指示（どの型でも丸は重ならない）・スマホの実画面で約 5,000 点の丸が大きく重なっていた。"""
    adj = _scale_free(5000, m=3)
    out = mapgrav.compute(_inputs(adj), iterations=15)
    gal_rad = _rad(out["importance"], out["pos"])
    assert len(out["pos"]) == 5000 and mapgrav.count_overlaps(list(adj), out["pos"], gal_rad, mapgrav.OVERLAP_GAP * 0.5) == 0
    met = out["meteor"]
    met_rad = _rad(met["score"], met["pos"])
    assert len(met["pos"]) == 5000 and mapgrav.count_overlaps(list(adj), met["pos"], met_rad, mapgrav.OVERLAP_GAP * 0.5) == 0


def test_meteor_rules_center_hubs_apart_children_near_parent_and_time():
    """目的: 流星の規則を数で見る。(2) 大きい点（ハブ）の中で、次数と中心からの距離の順位相関が負（関係の多い点ほど中心に近い）・次数の上位 20 点の平均の中心距離が全体の 7 割未満（小さい点は親の周りに付くので、全点の相関は規則 4 とぶつかる＝試験の対象にしない）
    (3) 大きい点どうしの最短距離の平均が、大きくない点どうしより大きい (4) 大きくない点の 6 割以上が、親の近く（丸の縁から 40 以内）にいる (1) 丸は重ならない。
    5,000 点の計算が 20 秒以内（実データで 1 秒未満）。同じ入力は同じ座標。根拠: 利用者の指示（2026-11-30 流星の規則の優先度）。"""
    adj = _scale_free(5000)
    ids = list(adj)
    imp = {i: 0.0 for i in ids}
    score = mapgrav.meteor_score(adj, imp)
    t0 = time.monotonic()
    pos = mapgrav.meteor_layout(ids, adj, score)
    assert time.monotonic() - t0 < 20
    assert pos == mapgrav.meteor_layout(ids, adj, score)
    rad = _rad(score, pos)
    assert mapgrav.count_overlaps(ids, pos, rad, 0.0) == 0
    d = {i: math.hypot(*pos[i]) for i in ids}
    hubs, parent = mapgrav.meteor_roles(adj, score)
    hub_list = sorted(hubs)
    assert _spearman([len(adj[i]) for i in hub_list], [d[i] for i in hub_list]) < -0.3      # 大きい点の中で、次数が大きいほど中心に近い
    top = sorted(ids, key=lambda i: (-len(adj[i]), i))[:20]
    assert sum(d[h] for h in top) / 20 < 0.7 * sum(d.values()) / len(d)      # 次数の上位 20 点の平均の中心距離は、全体の 7 割未満
    assert _nn_mean(sorted(hubs), pos) > 1.3 * _nn_mean([i for i in ids if i not in hubs], pos)
    near = sum(1 for c, p in parent.items() if math.hypot(pos[c][0] - pos[p][0], pos[c][1] - pos[p][1]) <= rad[c] + rad[p] + 40)
    assert near / len(parent) > 0.6
    assert all(c not in hubs or score[parent[c]] > score[c] for c in parent)      # 親は自分より大きい点


def test_meteor_is_saved_next_to_galaxy_without_changing_it_and_api_returns_both(client, monkeypatch):
    """目的: 夜の計算が流星の座標を map_layout_meteor へ保存し、銀河の map_layout の座標は流星の有無で 1 点も変わらない。全体の地図の API が x・y（銀河）と mx・my・mimportance（流星）を返す。
    根拠: 利用者の指示（銀河の座標を壊さない・型ごとに座標を持つ）。"""
    for h in range(4):
        for k in range(9):
            _link(f"Hub{h}", "uses", f"Sat{h}x{k}", 1)
    _link("Hub0", "uses", "Hub1", 1)
    inputs = mapgrav._read_inputs(mapgrav.datetime.now(mapgrav._UTC))  # noqa: SLF001
    with monkeypatch.context() as mp:      # 流星を作らない計算
        mp.setattr(mapgrav, "meteor_layout", lambda *a, **k: {})
        without = mapgrav.compute(inputs)["pos"]
    assert mapgrav.compute(inputs)["pos"] == without      # 流星の有無で銀河の座標は 1 点も変わらない
    mapgrav.compute_and_save()
    with news_db.session() as db:
        gal = {int(i) for (i,) in db.execute(select(MapLayout.entity_id))}
        met = {int(i): (x, y, imp) for i, x, y, imp in db.execute(select(MapLayoutMeteor.entity_id, MapLayoutMeteor.x, MapLayoutMeteor.y, MapLayoutMeteor.importance))}
    assert gal == set(met) == set(without) and len(met) >= 40
    o = client.get("/api/v1/things/map/overview?limit=60").json()
    hub = next(n for n in o["nodes"] if n["name"] == "Hub0")
    assert "x" in hub and "mx" in hub and 0 < hub["mimportance"] <= 1
    assert (hub["mx"], hub["my"]) != (hub["x"], hub["y"])


def test_screen_overlap_gap_matches_server():
    """目的: 画面（mapLayout.ts）の OVERLAP_GAP がサーバー（mapgrav.OVERLAP_GAP）と同じ値。違うと、画面で足した点・再配置の間隔が夜の配置と食い違う。根拠: 丸が必ず重ならない保証を両側で同じ間隔で持つ（2026-11-30）。"""
    from pathlib import Path

    ts = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "features" / "knowledge" / "mapLayout.ts").read_text(encoding="utf-8")
    assert f"OVERLAP_GAP = {mapgrav.OVERLAP_GAP:g}" in ts
