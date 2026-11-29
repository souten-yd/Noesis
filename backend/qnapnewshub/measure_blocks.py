"""S1（MEASUREMENT 3 章）: 本文を構造を保ったブロックに分ける。

見出し・段落・リスト・表の行・キャプション・脚注・コードに分け、元の text の文字位置を
そのまま持つ（``text[block["start"]:block["end"]] == block["text"]``）。
表は連続する ``|`` 行を 1 つの table_id にまとめ、行・列・見出しだけを扱う。
rowspan / colspan の展開は C4 の担当なのでここではしない。
"""
from __future__ import annotations

import re
from typing import Any

# 見出し（Markdown の # と、短く句点で終わらない行）
_HEADING_MD = re.compile(r"^\s*(#{1,6})\s+(\S.*?)\s*$")
_SENTENCE_MARK = re.compile(r"[。．！？!?]")
_HEADING_TAIL = "」』】）)]}"
MAX_HEADING_CHARS = 80

# リスト・脚注・キャプション（先に判定するものから順に使う）
_LIST = re.compile(r"^\s*(?:[-+]\s+|\*\s+|\d+[.)]\s+)")
# 「* item」は箇条書き、「*1 / **注**」は脚注（アスタリスクの直後に空白が無いもの）。
_FOOTNOTE = re.compile(r"^\s*(?:\*+(?!\s)|[†‡]+|注\s*[:：]|[（(]?\d+[）)]?\s*注)")
_NOTE_SECTION = re.compile(r"^\s*(?:注|注釈|脚注|Note|Notes|Footnote|Footnotes)\s*[:：]?\s*$", re.I)
_CAPTION = re.compile(r"^\s*(?:(?:表|図)(?:\s*\d|\s)|Table\b|Figure\b)", re.I)
MAX_CAPTION_CHARS = 120

# コード。Markdown のフェンス（``` / ~~~）の中と、記号の並びでコードと分かる行。
# 本文の取り出しは HTML をプレーンな文にするため、フェンスの無いコードの行が普通に混ざる。
# 数を測定にしないための印で、見出しや段落として読まない（コードの行が見出しの文脈を汚さない）。
_FENCE = re.compile(r"^\s*(?:```|~~~)")
_CODE_END = re.compile(r"(?:[{};\\]|\*/)\s*$")
_CODE_START = re.compile(
    r"^\s*(?:[}\]{]|//|/\*|\*/|#!|\$ |>>> |@\w|\"[^\"]+\"\s*:"
    r"|(?:import|from\s+\S+\s+import|def|class|func|const|let|var|return|export|if|for|while|else|try|catch|fn)\b[^。]*[={;]"
    r"|--[a-z][\w-]*(?:[= ]|$))")
# 文のなかには普通出ない記号（アロー関数・論理演算・名前空間・代入演算・シェルの変数・行末のコメント・HTML のタグ）。
_CODE_INSIDE = re.compile(r"=>|&&|\|\||::|:=|!=|==|\$\{|\$\(|\$[A-Za-z_]|\s//\s|</\w+>|/>|\);")
# 図（罫線・上下の矢印）の行。
_CODE_DIAGRAM = re.compile(r"[─│└┌┐┘├┤┬┴┼↑↓]")

# Markdown の区切り行（|---| / | - |）。セルの中身は :-: のような形だけ。
_CELL_RULE = re.compile(r"^:?-+:?$")
_DIGIT = re.compile(r"\d")
_RULE = re.compile(r"^(?:[-*_]\s*){3,}$")   # 水平線を見出しにしない


def _cells(line: str, base: int) -> list[dict[str, Any]]:
    """1 行の | 区切りのセルを元の文字位置つきで読む。結合セルは展開しない。"""
    spans: list[tuple[int, int]] = []
    start = 0
    for i, ch in enumerate(line):
        if ch == "|":
            spans.append((start, i))
            start = i + 1
    spans.append((start, len(line)))
    if spans and not line[spans[0][0]:spans[0][1]].strip():
        spans.pop(0)          # 先頭の | より前の空き
    if spans and not line[spans[-1][0]:spans[-1][1]].strip():
        spans.pop()           # 末尾の | より後の空き
    out: list[dict[str, Any]] = []
    for col, (a, b) in enumerate(spans):
        raw = line[a:b]
        lead = len(raw) - len(raw.lstrip())
        trail = len(raw) - len(raw.rstrip())
        s, e = a + lead, b - trail
        if s > e:               # 空のセルも残して col の位置を保つ
            s = e = a
        out.append({"text": line[s:e], "start": base + s, "end": base + e, "col": col})
    return out


def looks_like_code(line: str) -> bool:
    """1 行がコード・図の行か（フェンスの外）。リストの行（- / 1.）は文として扱う。"""
    if not line.strip() or _LIST.match(line):
        return False
    if _SENTENCE_MARK.search(line) and not _CODE_END.search(line) and not _CODE_DIAGRAM.search(line):
        return False                      # 句点で終わる文は文（--flag で始まる説明など）
    return bool(_CODE_END.search(line) or _CODE_START.match(line)
                or _CODE_INSIDE.search(line) or _CODE_DIAGRAM.search(line))


def _classify(line: str, in_notes: bool):
    """(kind, 見出しレベル, 見出し文字列, 注の節かどうか) を返す。"""
    stripped = line.strip()
    if _NOTE_SECTION.fullmatch(stripped):
        return "footnote", None, True
    if line.lstrip().startswith("|") and line.count("|") >= 2:
        return "table_row", None, in_notes
    if _RULE.fullmatch(stripped):
        return "paragraph", None, False   # *** / - - - は水平線（脚注・リストより先）
    if looks_like_code(line):
        return "code", None, in_notes
    if _FOOTNOTE.match(line) or in_notes:
        return "footnote", None, True
    if (len(stripped) <= MAX_CAPTION_CHARS and _CAPTION.match(line)
            and not _SENTENCE_MARK.search(stripped)):
        return "caption", None, in_notes
    if _LIST.match(line):
        return "list", None, in_notes
    md = _HEADING_MD.match(line)
    if md and md.group(2).strip():
        return "heading", len(md.group(1)), False, md.group(2).strip()
    if (len(stripped) <= MAX_HEADING_CHARS
            and not _SENTENCE_MARK.search(stripped)
            and not stripped.endswith(".")   # 英文の文末のピリオドで終わる行は文で、見出しでない
            and not stripped.endswith(tuple(_HEADING_TAIL))):
        return "heading", None, False, stripped
    return "paragraph", None, in_notes


def parse_blocks(text: str) -> list[dict[str, Any]]:
    """本文を行に分け、位置つきのブロックの列を返す（LLM なし・同期のみ）。

    見出しは ``heading``（直前の見出しの文字列）と ``level`` を後続のブロックにも
    引き継ぐ。表の ``header`` は区切り行があるときはその前の行、
    無いときは「数値の無い行」で、どの行にも数値が無い（確実でない）ときは全部 False。
    """
    records: list[dict[str, Any]] = []
    pos = 0
    heading = ""
    level = 0
    in_notes = False
    table_id: str | None = None
    row = 0
    table_no = 0
    table_open = False
    fenced = False
    prev_code = False

    for raw in str(text or "").splitlines(keepends=True):
        line = raw.rstrip("\r\n")
        base = pos
        pos += len(raw)
        if _FENCE.match(line):
            fenced = not fenced    # フェンスの行そのものも、中の行もコード
            table_open = False
            prev_code = True
            records.append({"kind": "code", "text": line, "start": base, "end": base + len(line),
                            "level": level, "heading": heading})
            continue
        if not line.strip():
            table_open = False
            in_notes = False       # 空行で注の節は終わり（次の見出し等を脚注にしない）
            prev_code = prev_code and fenced
            continue
        if fenced:
            table_open = False
            records.append({"kind": "code", "text": line, "start": base, "end": base + len(line),
                            "level": level, "heading": heading})
            continue
        kind, md_level, notes, *rest = _classify(line, in_notes)
        if (kind not in ("code", "table_row") and prev_code and line[:1] in " \t"
                and not _SENTENCE_MARK.search(line)):
            kind, notes, rest = "code", in_notes, []   # コードの続き（字下げのある行）
        prev_code = kind == "code"
        in_notes = notes
        if kind == "table_row":
            if not table_open:
                table_id = f"t{table_no}"
                table_no += 1
                table_open = True
                row = 0
            cells = _cells(line, base)
            records.append({
                "kind": kind, "text": line, "start": base, "end": base + len(line),
                "level": level, "heading": heading, "table_id": table_id, "row": row,
                "cells": cells,
                "separator": bool(cells) and all(_CELL_RULE.fullmatch(c["text"]) for c in cells),
                "numeric": any(_DIGIT.search(c["text"]) for c in cells),
            })
            row += 1
            continue
        table_open = False
        if kind == "heading":
            # 記号の無い見出しは階層を推せないので、現在の階層を保つ（単調増にしない）
            level = md_level if md_level is not None else (level or 1)
            heading = rest[0] if rest else line.strip()
        records.append({
            "kind": kind, "text": line, "start": base, "end": base + len(line),
            "level": level, "heading": heading,
        })

    # 表の見出し行を表ごとに確定する（表全体を見てから判定するため後処理）。
    groups: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        if rec["kind"] == "table_row":
            groups.setdefault(rec["table_id"], []).append(rec)
    for members in groups.values():
        first_sep = next((i for i, r in enumerate(members) if r["separator"]), None)
        has_number = any(r["numeric"] for r in members)
        for i, rec in enumerate(members):
            if first_sep is not None:
                rec["header"] = i < first_sep
            else:
                rec["header"] = has_number and not rec["numeric"]

    blocks: list[dict[str, Any]] = []
    for i, rec in enumerate(records):
        is_table = rec["kind"] == "table_row"
        blocks.append({
            "id": f"b{i}",
            "kind": rec["kind"],
            "text": rec["text"],
            "start": rec["start"],
            "end": rec["end"],
            "level": rec["level"],
            "table_id": rec["table_id"] if is_table else None,
            "row": rec["row"] if is_table else None,
            "col": 0 if is_table else None,
            "header": rec["header"] if is_table else False,
            "cells": rec["cells"] if is_table else [],
            "heading": rec["heading"],
        })
    return blocks
