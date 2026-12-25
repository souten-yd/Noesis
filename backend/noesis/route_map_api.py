"""ルートマップ・機能マップの API（/api/v1/route-map・/feature-map）。地図の正本は route_map.py・feature_map.py のデータで、ここは JSON にして返すだけ（手で写さない）。

目的: 画面（診断の「ルートマップ」「機能マップ」）が、要約・一覧・検査の結果をこの応答から描く。管理者だけが読める。鍵の値は地図に元から入っていない。
検査（route_verify）は起動したアプリの経路を見る。重いので 1 回だけ流して覚える（コードは再起動まで変わらない）。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Request

from noesis import feature_map, route_map, route_verify
from noesis.auth import AuthUser, require_admin

router = APIRouter(prefix="/route-map", tags=["route-map"])
feature_router = APIRouter(prefix="/feature-map", tags=["feature-map"])


def build_routes(findings: list) -> dict:
    data = route_verify.summary(findings)
    fails = route_verify.failures(findings)
    return {
        "nodes": [{"id": n.id, "label": n.label} for n in route_map.NODES],
        "routes": [{"id": r.id, "src": r.src, "dst": r.dst, "channel": r.channel, "carries": r.carries, "guards": list(r.guards),
                    "owner": list(r.owner), "notes": r.notes, "status": r.status, "purposes": list(r.purposes), "stage": r.stage, "calls": list(r.calls)} for r in route_map.ROUTES],
        "channels": [{"id": c, "label": route_map.CHANNEL_LABELS.get(c, c)} for c in route_map.CHANNELS],
        "guards": [{"id": k, "label": v} for k, v in route_map.GUARDS.items()],
        "stages": [{"id": k, "label": label, "note": note} for k, (label, note) in route_map.STAGES.items()],
        "unguarded": data["unguarded"],
        "verify": {
            "total": len(findings), "ok": sum(1 for f in findings if f.ok), "known": sum(1 for f in findings if f.known),
            "failed": [{"target": f.target, "check": f.check, "detail": f.detail} for f in fails],
            "kinds": {k: {"ok": v[0], "known": v[1], "failed": v[2]} for k, v in sorted(data["kinds"].items())},
            "known_gaps": [{"target": t, "check": c, "risk": r, "reason": why} for t, c, r, why in data["known"]],
        },
    }


_cache: dict[str, object] = {}


def _routes_data(app) -> dict:
    if "routes" not in _cache:
        _cache["routes"] = build_routes(route_verify.verify(api=route_verify.collect_api(app)))
    return _cache["routes"]  # type: ignore[return-value]


def _features_data(app) -> dict:
    if "features" not in _cache:
        _cache["features"] = feature_map.build(api=feature_map.collect_api(app))
    return _cache["features"]  # type: ignore[return-value]


@router.get("")
async def get_route_map(request: Request, user: AuthUser = Depends(require_admin)):
    return await asyncio.to_thread(_routes_data, request.app)


@feature_router.get("")
async def get_feature_map(request: Request, user: AuthUser = Depends(require_admin)):
    return await asyncio.to_thread(_features_data, request.app)
