"""金庫（守る資料）を Noesis の LLM（外部の無料モデルなど）へ送らないための検査。計画 1.6 の「ハブの LLM は守る資料に触れない」。

守りは 4 重（どれか 1 つが破れても残りが止める）:
1. **入口の構造**: 金庫の分野の DB を開く道は pool.acquire だけで、`Scope.vault` が無いと 403。LLM を呼ぶモジュールは金庫の読み出し（knowledge.access）を import しない
   （tests/test_knowledge_shards.py がコードで検査する）。LLM 向けの読み出しは ``llm_text`` だけで、金庫・ai_use が allowed でない文書は断る。
2. **印**: 金庫から読んだ本文は ``VaultText``（str の子）で返す。LLM の呼び出しの入口（llm.complete・llm._post・llm._post_gateway）が、メッセージに
   VaultText が入っていれば断る。
3. **汚染**: 金庫を読んだ処理の中（contextvar）では、LLM の呼び出しを断る（文字列を連結して印が消えても止まる。要求の中だけ）。
4. **試験**: 上の 3 つを試験で確かめる。
Noesis の画面で本人が読むのはよい（LLM を通らない）。ControlDeck へ渡すのは連携の鍵（vault）と本人のログインだけ。
"""
from __future__ import annotations

import contextvars

_tainted: contextvars.ContextVar[bool] = contextvars.ContextVar("noesis_vault_tainted", default=False)

MESSAGE = "守る資料（金庫）は Noesis の LLM に渡せません（ローカル LLM だけ）"


class VaultRefused(Exception):
    """金庫の資料を LLM へ送ろうとした。"""


class VaultText(str):
    """金庫から読んだ文字列の印。連結すると普通の str に戻るので、汚染（mark_read）と併用する。"""

    __slots__ = ()


def mark_read() -> None:
    """この処理の中で金庫を読んだ印を付ける（以後、この処理から LLM は呼べない）。"""
    _tainted.set(True)


def tainted() -> bool:
    return _tainted.get()


def clear() -> None:
    """試験のため。"""
    _tainted.set(False)


def _has_mark(value) -> bool:
    if isinstance(value, VaultText):
        return True
    if isinstance(value, dict):
        return any(_has_mark(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_mark(v) for v in value)
    return False


def check_llm_payload(payload) -> None:
    """LLM へ送る直前の検査（messages か body）。金庫の印か汚染があれば VaultRefused。"""
    if _tainted.get() or _has_mark(payload):
        raise VaultRefused(MESSAGE)


def llm_allowed(*, vault: bool, ai_use: str) -> bool:
    """この文書を Noesis の LLM へ渡してよいか。金庫は常に不可。公開の分野でも ai_use が allowed でなければ不可。"""
    return not vault and ai_use == "allowed"
