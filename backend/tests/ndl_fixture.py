"""NDL の試験の共通の部品（見本 fixtures/ndl から ZIP・TSV を組み立てる。外へ通信しない）。"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

FIX = Path(__file__).resolve().parent / "fixtures" / "ndl"
PID = "1025358"


def head_rows() -> list[str]:
    return (FIX / "dataset_head.tsv").read_text(encoding="utf-8").splitlines()


def dataset_zip(extra_lines: list[str] | None = None, name: str = "dataset_202602_t_internet_01.tsv", *, head: bool = True) -> bytes:
    """見本の先頭の行（head=True）に extra_lines を足した書誌 TSV の ZIP。head=False はヘッダーの行と extra_lines だけ。"""
    lines = (head_rows() if head else head_rows()[:1]) + (extra_lines or [])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, "\n".join(lines) + "\n")
    return buf.getvalue()


def tsv_line(pid: str, title: str, ndc: str, rights: str = "保護期間満了", access: str = "インターネット公開", **kw) -> str:
    """ヘッダーの列順に合わせた 1 行。"""
    cols = ["info:ndljp/pid/" + pid, title, kw.get("volume", ""), "", "", kw.get("authors", "著者 著"), kw.get("publisher", "出版社"), "昭和10", kw.get("w3c", "1935"), "", "100p ; 20cm",
            ndc, "", kw.get("ndc9", ""), kw.get("ndlc", ""), kw.get("ndlsh", ""), access, rights, ""]
    return "\t".join(cols)


def layout_zip(pid: str = PID, komas: tuple[str, ...] = ("0000009", "0000020")) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for k in komas:
            zf.writestr(f"{pid}_{k}.xml", (FIX / f"{PID}_{k}.xml").read_bytes())
    return buf.getvalue()


def fulltext_zip(pid: str = PID) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{pid}_0000020.json", (FIX / f"{PID}_0000020.json").read_bytes())
        zf.writestr(f"{pid}_all.txt", "全連結（使わない）")
    return buf.getvalue()


def words_json(words: list[str]) -> bytes:
    return json.dumps([{"id": i, "contenttext": w, "xmin": 10.0 + i * 50, "ymin": 10.0, "xmax": 50.0 + i * 50, "ymax": 40.0} for i, w in enumerate(words)]).encode()
