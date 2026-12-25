"""物（entities）の API（/api/v1/entities）。ログインした利用者が読む。読むだけ（書き込みは Write Coordinator のまとめ書きだけ）。"""
from __future__ import annotations

from fastapi import APIRouter

from noesis import things_router

router = APIRouter(prefix="/entities", tags=["entities"])


# 一覧は /things と同じ関数（名前・別名の部分一致・種類・期間・並び）。画面の Things の一覧はこの道を呼ぶ
router.add_api_route("", things_router.list_things, methods=["GET"])
# 旧い名前: GET /entities/{id} は GET /things/{id} と同じ関数（entities.detail）。ControlDeck の noesis_view が呼ぶので残す。画面は /things/{id} を使う
router.add_api_route("/{entity_id}", things_router.get_thing, methods=["GET"], include_in_schema=False)
