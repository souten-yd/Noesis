"""AI（LLM）を使う作業の一覧・入切・行き先（2026-12-23 利用者「LLM を使う作業の入り切りをまとめて設定」「AONEXIS の LLM 以外に OpenRouter も選べる」）。

作業の入切と行き先を **1 枚の表** で見せ、1 つの口で変える。Noesis の設定の画面（/ai）と、つないだ AONEXIS（/link/ai）が同じ view・apply を使う。
値の置き場は今までの設定（settings.json の llm・digest_*）のまま。二重に持たない。作業を足すときは TASKS に 1 行足す。

- 行き先（route）: aonexis_first（AONEXIS を先に、だめなら OpenRouter）・aonexis（AONEXIS だけ）・openrouter（OpenRouter だけ）・openrouter_first（OpenRouter を先に）。
  中身は llm.gateway の enabled・first・only。
- まとめて止める（paused）: llm.complete・analysis_complete の入口で断る。作業ごとの入切は変えない（戻せば元どおり）。
"""
from __future__ import annotations

import copy

from noesis import llm, llm_models, settings

ROUTES = {"openrouter": (False, False, False), "aonexis_first": (True, True, False), "openrouter_first": (True, False, False), "aonexis": (True, True, True)}      # 名前 → (enabled, first, only)

# (id, 名前, 説明, 設定の道, 親の id（切なら動かない）)
TASKS: tuple[tuple[str, str, str, tuple[str, ...], str], ...] = (
    ("prep", "記事の下ごしらえ", "日本語の概要と話題の語。切にすると、知識カード・傾向の解説・イベントの要約も止まります", ("llm", "prep_enabled"), ""),
    ("extract", "物と事実の取り出し", "記事に出る製品・組織・事実を拾い、知識の地図へつなぎます", ("llm", "extract_enabled"), "prep"),
    ("numeric", "数値の取り出し", "性能・価格などの数値を拾います", ("llm", "numeric_enabled"), "extract"),
    ("backfill", "夜の取り出し直し", "古い記事の取り出しを、夜の余った枠で進めます", ("llm", "backfill_enabled"), "extract"),
    ("resolve", "名寄せの判定", "同じ物を指す別の名前をまとめます", ("llm", "resolve_enabled"), ""),
    ("analysis", "くわしい分析", "本文から関係まで取り出します。AONEXIS の LLM だけで動きます", ("llm", "analysis", "enabled"), "extract"),
    ("gist", "一言要約", "新しい記事に短い要約を付けます", ("llm", "gist_enabled"), ""),
    ("digest_daily", "日刊のまとめ", "決めた時刻に、その日のニュースをまとめます", ("digest_daily", "enabled"), ""),
    ("digest_weekly", "週刊のまとめ", "決めた曜日と時刻に、1 週間をまとめます", ("digest_weekly", "enabled"), ""),
)
_PATH = {t[0]: t[3] for t in TASKS}


def paused() -> bool:
    return bool(settings.load()["llm"]["paused"])


def _get(cfg: dict, path: tuple[str, ...]):
    for key in path:
        cfg = cfg[key]
    return cfg


def _set(cfg: dict, path: tuple[str, ...], value) -> None:
    _get(cfg, path[:-1])[path[-1]] = value


def route_of(gateway: dict) -> str:
    if not gateway["enabled"]:
        return "openrouter"
    if gateway["only"]:
        return "aonexis"
    return "aonexis_first" if gateway["first"] else "openrouter_first"


def view() -> dict:
    """画面と AONEXIS へ出す形。鍵の本文は含まない（入っているかだけ）。"""
    cfg = settings.load()
    conf = cfg["llm"]
    on = {t[0]: bool(_get(cfg, t[3])) for t in TASKS}
    stats = llm.stats()
    return {"paused": conf["paused"], "route": route_of(conf["gateway"]),
            "aonexis": {"base_url": conf["gateway"]["base_url"], "model": conf["gateway"]["model"], "key_set": llm.gateway_key_is_set(),
                        "analysis_model": conf["analysis"]["model"], "down_seconds": llm_models.status()["gateway_down_in_seconds"]},
            "openrouter": {"model": conf["prep_model"], "digest_model": conf["digest_model"], "gist_model": conf["gist_model"], "key_set": llm.key_is_set()},
            "tasks": [{"id": i, "label": label, "description": text, "enabled": on[i], "parent": parent, "blocked": bool(parent and not on[parent])}
                      for i, label, text, _path, parent in TASKS],
            "today": {"openrouter": stats["total"], "openrouter_limit": stats["daily_limit"], "aonexis": stats["gateway_calls"], "failed": stats["failed"], "last_error": stats["last_error"]}}


def apply(patch: dict) -> dict:
    """変える項目だけを受け取って保存する。知らない名前・形の違いは settings.ConfigError（黙って直さない）。

    patch: {paused, route, tasks: {id: bool}, base_url, aonexis_model, analysis_model, openrouter_model}。openrouter_model は、下ごしらえ・まとめ・一言要約の 3 つに同じ値を入れる。"""
    unknown = set(patch) - {"paused", "route", "tasks", "base_url", "aonexis_model", "analysis_model", "openrouter_model"}
    if unknown:
        raise settings.ConfigError(f"知らない項目です: {sorted(unknown)[0]}")
    cfg = copy.deepcopy(settings.load())
    conf = cfg["llm"]
    if "paused" in patch:
        conf["paused"] = bool(patch["paused"])
    for task, value in (patch.get("tasks") or {}).items():
        if task not in _PATH:
            raise settings.ConfigError(f"知らない作業です: {task}")
        _set(cfg, _PATH[task], bool(value))
    if "base_url" in patch:
        conf["gateway"]["base_url"] = patch["base_url"]
    if "aonexis_model" in patch:
        conf["gateway"]["model"] = patch["aonexis_model"]
    if "analysis_model" in patch:
        conf["analysis"]["model"] = patch["analysis_model"]
    if "openrouter_model" in patch:
        conf["prep_model"] = conf["digest_model"] = conf["gist_model"] = patch["openrouter_model"]
    if "route" in patch:
        if patch["route"] not in ROUTES:
            raise settings.ConfigError("行き先は aonexis・aonexis_first・openrouter・openrouter_first のどれかです")
        conf["gateway"]["enabled"], conf["gateway"]["first"], conf["gateway"]["only"] = ROUTES[patch["route"]]
    settings.save(cfg)
    return view()
