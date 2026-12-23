"""settings.json（更新・LLM・翻訳などの詳細設定）のうち、2 台で共有する項目だけを「設定の文書」として配る（設計は docs/REPLICATION.md 4.5 章）。

- 共有（SHARED）: 取得・分析・翻訳・夜の仕事・表示の既定など「どちらが正本になっても同じであってほしい」項目。
- 機械ごと（LOCAL）: 鍵に近いもの・その機械の資源・置き場・到達の仕方が機械で違うもの。迷うものはこちら。
- 新しい項目を settings.DEFAULTS に足したら、ここへ分類を足す（`unclassified()` を試験が見張る）。
"""
from __future__ import annotations

import copy
import json

# 葉（または表ごと）の道。共有の表は丸ごと共有、LOCAL は丸ごと機械ごと。深い方（長い道）が優先。
SHARED: tuple[tuple[str, ...], ...] = (
    ("feed_refresh_minutes",), ("digest_daily",), ("digest_weekly",), ("quiet",), ("body",),
    ("translate", "body_enabled"), ("translate", "body_per_day"), ("translate", "body_max_chars"), ("translate", "ondemand"), ("translate", "hq_jobs"),
    ("translate", "llm_wait_hours"), ("translate", "glossary"), ("translate", "keep"), ("translate", "max_en_ratio"),
    ("map", "window_days"), ("map", "weights"),
    ("llm", "digest_model"), ("llm", "gist_enabled"), ("llm", "gist_model"), ("llm", "digest_focus"), ("llm", "paused"), ("llm", "prep_enabled"), ("llm", "prep_model"),
    ("llm", "prep_max_per_run"), ("llm", "daily_limit"), ("llm", "minute_limit"), ("llm", "resolve_enabled"), ("llm", "extract_enabled"), ("llm", "numeric_enabled"),
    ("llm", "fallback_models"), ("llm", "quota"), ("llm", "night_from"), ("llm", "backfill_enabled"),
    ("llm", "analysis", "enabled"), ("llm", "analysis", "model"), ("llm", "analysis", "thinking"), ("llm", "analysis", "lead_chars"),
    ("llm", "analysis", "relation_pass"), ("llm", "analysis", "verify"), ("llm", "analysis", "verify_add"),
)
LOCAL: tuple[tuple[str, ...], ...] = (
    ("rest",), ("storage",), ("link",), ("load",), ("peer",), ("measure",),      # measure: 機械ごと（QNAP は CPU が遅く、読む元の切り替えも機械ごとに写しで確かめてから）
    ("translate", "engine"), ("translate", "threads"), ("translate", "batch"), ("translate", "beam"), ("translate", "cpu_isa"),
    ("map", "limits"),
    ("llm", "gateway"),
    ("llm", "analysis", "batch"), ("llm", "analysis", "parallel"), ("llm", "analysis", "idle_minutes"), ("llm", "analysis", "swap_when_idle"), ("llm", "analysis", "max_per_run"),
)


def _covered(path: tuple[str, ...], table) -> bool:
    return any(path[:len(p)] == p for p in table)


def leaves(cfg: dict, prefix: tuple = ()) -> list[tuple[str, ...]]:
    out: list[tuple] = []
    for k, v in cfg.items():
        if isinstance(v, dict) and v and not _covered(prefix + (k,), SHARED) and not _covered(prefix + (k,), LOCAL):
            out += leaves(v, prefix + (k,))
        else:
            out.append(prefix + (k,))
    return out


def unclassified(cfg: dict) -> list[tuple[str, ...]]:
    return [p for p in leaves(cfg) if not _covered(p, SHARED) and not _covered(p, LOCAL)]


def _get(cfg: dict, path: tuple):
    for k in path:
        if not isinstance(cfg, dict) or k not in cfg:
            return None, False
        cfg = cfg[k]
    return cfg, True


def shared_part(cfg: dict) -> dict:
    out: dict = {}
    for p in SHARED:
        v, ok = _get(cfg, p)
        if ok:
            d = out
            for k in p[:-1]:
                d = d.setdefault(k, {})
            d[p[-1]] = copy.deepcopy(v)
    return out


def overlay(local: dict, shared: dict) -> dict:
    """機械ごとの項目はそのまま、共有の項目だけ shared で置き換えた設定。"""
    out = copy.deepcopy(local)
    for p in SHARED:
        v, ok = _get(shared, p)
        if ok:
            d = out
            for k in p[:-1]:
                d = d.setdefault(k, {})
            d[p[-1]] = copy.deepcopy(v)
    return out


def body(cfg: dict) -> str:
    return json.dumps(shared_part(cfg), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
