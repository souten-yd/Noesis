"""目的: データの移行（書き出し→検査→予約→適用→照合）が、全データを欠けなく・安全に移すことの試験。
根拠: 2026-11-29 利用者の依頼（デスクトップの Noesis を QNAP へ全データごと移す）。ARCHITECTURE 14.5。
  - 往復で全表の行数と中身が一致する・鍵を含めない選択・壊れた／悪意のあるファイル（`..`・リンク・sha 不一致・新しすぎる版・大きすぎる展開）を断る・適用の失敗で元へ戻る。
  - 旧い版の DB でも取り込める（起動の移行が効く）。data_dir に新しい名前を足したのに表へ書かない（漏れる）ことを防ぐ。
外への通信はしない。データは一時のフォルダだけ。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import tarfile
from pathlib import Path

import pytest

from noesis import artifacts, auth, config, db, migration, secretbox, settings, sources, writer
from noesis.db import Entity, NewsItem
from tests.conftest import ADMIN_NAME, ADMIN_PASSWORD, CSRF_HEADERS

SECRET_VALUE = "-".join(["sk", "test", "value", "123"])


def use(path: Path, monkeypatch) -> Path:
    """data_dir を切り替える（開いている DB・書き手を閉じる）。"""
    writer.forget_all()
    db.forget_engines()
    auth.forget_connections()
    monkeypatch.setenv("NOESIS_DATA", str(path))
    path.mkdir(parents=True, exist_ok=True)
    return config.data_dir()


def populate() -> None:
    """全部の種類のデータを 1 つずつ入れる（利用者・セッション・トークン・秘密・設定・取得先・記事・Things・画像）。"""
    uid = auth.create_admin(ADMIN_NAME, ADMIN_PASSWORD)
    auth.login(ADMIN_NAME, ADMIN_PASSWORD, "127.0.0.1")      # sessions に 1 行
    auth.create_token(uid, "t", "read")
    secretbox.set_secret("openrouter_key", SECRET_VALUE)
    settings.save({"feed_refresh_minutes": 33})
    sources.save_config({"rss": [{"url": "https://example.com/feed.xml", "name": "例"}]})
    with db.session() as s:
        s.add(NewsItem(kind="news", source="s", source_key="k", title="題", url="https://example.com/a", published_at=db.utcnow()))
        s.add(Entity(key="gpu", name="GPU", type="other"))
        s.commit()
    png = b"\x89PNG-test-bytes"
    img = artifacts.images_dir()
    img.mkdir(parents=True, exist_ok=True)
    (img / ("a" * 64 + ".png")).write_bytes(png)
    (config.data_dir() / "hub.json").write_text('{"host": "0.0.0.0", "port": 9999}')


def close_all() -> None:
    writer.forget_all()
    db.forget_engines()
    auth.forget_connections()


def tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


def build(path: Path, files: dict[str, bytes], manifest_over: dict | None = None, extra=None, kinds: dict[str, str] | None = None) -> Path:
    """試験用の書き出しファイルを組み立てる。files は data/ の下の相対パス → 中身。extra(tar) で細工を足す。"""
    entries = [{"path": p, "size": len(b), "sha256": hashlib.sha256(b).hexdigest(), "kind": (kinds or {}).get(p, "file")} for p, b in files.items()]
    manifest = {"kind": migration.KIND, "format": 1, "app_version": "0.1.1", "created_at": "2026-11-29T00:00:00Z", "includes_secrets": False, "files": entries, "tables": {}, "schema": {}, "skipped": []}
    manifest.update(manifest_over or {})
    raw = json.dumps(manifest).encode()
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo("manifest.json")
        info.size = len(raw)
        tar.addfile(info, io.BytesIO(raw))
        for name, body in files.items():
            info = tarfile.TarInfo("data/" + name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
        if extra:
            extra(tar)
    return path


# ---- 往復 ----

def test_roundtrip_all_tables_match_and_machine_files_stay(tmp_path, monkeypatch):
    """書き出し→別の置き場へ取り込み→照合が全表一致。hub.json は移さず、前のデータは退避、ログインの状態は持ち越さず、鍵は使える。"""
    use(tmp_path / "a", monkeypatch)
    populate()
    out = tmp_path / "x.tar.gz"
    manifest = migration.export_archive(out)
    assert {"auth.sqlite3", "news/news.sqlite3"} <= set(manifest["tables"]) and manifest["tables"]["news/news.sqlite3"]["news_items"]["rows"] == 1
    assert manifest["tables"]["auth.sqlite3"]["sessions"]["rows"] == 0 and manifest["tables"]["auth.sqlite3"]["users"]["rows"] == 1
    close_all()
    b = use(tmp_path / "b", monkeypatch)
    (b / "hub.json").write_text('{"host": "127.0.0.1", "port": 1111}')
    auth.create_admin("old-user", "x" * 12)
    (b / "news").mkdir(exist_ok=True)
    (b / "news" / "leftover.json").write_text("{}")
    close_all()
    info = migration.inspect(out)
    assert info["ok"] and {h["key"]: h["count"] for h in info["highlights"]}["articles"] == 1 and not (b / migration.WORK).exists()
    migration.stage(out)
    assert migration.pending_info()["result"]["ok"]
    result = migration.apply_pending()
    assert result["ok"] and (b / result["backup"] / "news" / "leftover.json").exists()
    assert json.loads((b / "hub.json").read_text())["port"] == 1111
    report = migration.verify(out, b)
    assert report["ok"], migration.format_verify(report)
    assert secretbox.get_secret("openrouter_key") == SECRET_VALUE
    assert not (b / migration.PENDING).exists() and migration.last_result()["ok"]
    with db.session() as s:
        assert s.query(NewsItem).count() == 1
    assert auth._db().execute("SELECT COUNT(*) FROM users WHERE username = 'old-user'").fetchone()[0] == 0   # noqa: SLF001
    assert (b / "artifacts" / "images" / ("a" * 64 + ".png")).read_bytes() == b"\x89PNG-test-bytes"


def test_verify_reports_mismatch(tmp_path, monkeypatch):
    """取り込んだ先の 1 行が違えば、その表だけ不一致と出て、ファイルが違えばそのファイルが出る。"""
    a = use(tmp_path / "a", monkeypatch)
    populate()
    out = tmp_path / "x.tar.gz"
    migration.export_archive(out)
    close_all()
    assert not migration.verify(out, a)["ok"]      # 元には sessions が残っている（写しからは消す）ので、そこだけ違う
    con = sqlite3.connect(a / "auth.sqlite3")
    con.execute("DELETE FROM sessions")
    con.commit()
    con.close()
    assert migration.verify(out, a)["ok"]
    con = sqlite3.connect(a / "news" / "news.sqlite3")
    con.execute("UPDATE entities SET name = 'GPU2'")
    con.commit()
    con.close()
    (a / "news" / "settings.json").write_text("{}")
    report = migration.verify(out, a)
    bad = {r["name"] for r in report["rows"] if not r["ok"]}
    assert bad == {"news/news.sqlite3:entities", "news/news.sqlite3:change_log", "news/news.sqlite3:repl_log", "news/settings.json"}, bad      # change_log・repl_log は表の更新の記録（トリガー）


def test_export_flushes_writer_and_does_not_touch_source(tmp_path, monkeypatch):
    """書き出しの前に Write Coordinator を保存する（利用者の操作＝お休みモード中も）。元のデータは変えない。"""
    a = use(tmp_path / "a", monkeypatch)
    populate()
    close_all()
    before = tree(a)
    calls = []
    real = writer.flush
    monkeypatch.setattr(writer, "flush", lambda reason="manual": calls.append(reason) or real(reason))
    migration.export_archive(tmp_path / "x.tar.gz")
    close_all()
    assert calls == ["manual"]
    after = tree(a)
    keep = lambda t: {k: v for k, v in t.items() if not k.startswith("news/news.sqlite3") and not k.endswith(("-shm", "-wal"))}  # noqa: E731
    assert keep(after) == keep(before)


def test_no_secrets_leaves_keys_and_tokens_out_and_keeps_destination_keys(tmp_path, monkeypatch):
    """鍵を含めない: secret.key・secrets.json・api_tokens が写しに無く、manifest に印。取り込んでも、この機械の鍵と秘密は残る。"""
    use(tmp_path / "a", monkeypatch)
    populate()
    out = tmp_path / "x.tar.gz"
    manifest = migration.export_archive(out, include_secrets=False)
    assert manifest["includes_secrets"] is False
    paths = {f["path"] for f in manifest["files"]}
    assert "secret.key" not in paths and "secrets.json" not in paths
    assert manifest["tables"]["auth.sqlite3"]["api_tokens"]["rows"] == 0 and manifest["tables"]["auth.sqlite3"]["users"]["rows"] == 1
    assert any(s["path"] == "secrets.json" for s in manifest["skipped"])
    with tarfile.open(out) as tar:
        assert SECRET_VALUE.encode() not in b"".join(tar.extractfile(m).read() for m in tar if m.isreg())
    close_all()
    b = use(tmp_path / "b", monkeypatch)
    secretbox.set_secret("mine", "kept")
    key = (b / "secret.key").read_bytes()
    close_all()
    migration.stage(out)
    assert migration.apply_pending()["ok"]
    assert (b / "secret.key").read_bytes() == key and secretbox.get_secret("mine") == "kept"
    assert migration.verify(out, b)["ok"]


# ---- 断る ----

@pytest.mark.parametrize("label", ["notgz", "truncated", "dotdot", "absolute", "backslash", "symlink", "hardlink", "device", "dir", "sha", "size", "newer_app",
                                   "newer_format", "hub_json", "extra_file", "not_in_manifest", "no_manifest", "top_file_news", "bad_kind", "sqlite_broken"])
def test_refuses_bad_archives(tmp_path, monkeypatch, label):
    use(tmp_path / "d", monkeypatch)
    out = tmp_path / "bad.tar.gz"
    good = {"news/settings.json": b"{}"}
    if label == "notgz":
        out.write_bytes(b"this is not a tar")
    elif label == "truncated":
        build(out, {"news/settings.json": os.urandom(100_000)})
        out.write_bytes(out.read_bytes()[:-5000])
    elif label in ("dotdot", "absolute", "backslash", "hub_json", "top_file_news"):
        name = {"dotdot": "news/../../evil", "absolute": "/etc/evil", "backslash": "news\\evil", "hub_json": "hub.json", "top_file_news": "news"}[label]
        build(out, {name: b"x"})
    elif label in ("symlink", "hardlink", "device", "dir"):
        def extra(tar):
            info = tarfile.TarInfo("data/news/x")
            info.type = {"symlink": tarfile.SYMTYPE, "hardlink": tarfile.LNKTYPE, "device": tarfile.CHRTYPE, "dir": tarfile.DIRTYPE}[label]
            info.linkname = "/etc/passwd"
            tar.addfile(info)
        build(out, good, extra=extra)
    elif label == "sha":
        build(out, good, manifest_over={"files": [{"path": "news/settings.json", "size": 2, "sha256": "0" * 64, "kind": "file"}]})
    elif label == "size":
        build(out, good, manifest_over={"files": [{"path": "news/settings.json", "size": 5, "sha256": hashlib.sha256(b"{}").hexdigest(), "kind": "file"}]})
    elif label == "newer_app":
        build(out, good, manifest_over={"app_version": "99.0.0"})
    elif label == "newer_format":
        build(out, good, manifest_over={"format": 99})
    elif label == "extra_file":
        build(out, good, extra=lambda tar: tar.addfile(_info("data/news/other.json", 2), io.BytesIO(b"{}")))
    elif label == "not_in_manifest":
        build(out, good, manifest_over={"files": []}, extra=None)
    elif label == "no_manifest":
        with tarfile.open(out, "w:gz") as tar:
            tar.addfile(_info("data/news/settings.json", 2), io.BytesIO(b"{}"))
    elif label == "bad_kind":
        build(out, good, manifest_over={"kind": "other"})
    elif label == "sqlite_broken":
        build(out, {"news/news.sqlite3": b"SQLite format 3\x00" + os.urandom(5000)}, kinds={"news/news.sqlite3": "sqlite"})
    with pytest.raises(migration.MigrationError):
        migration.inspect(out)
    with pytest.raises(migration.MigrationError):
        migration.stage(out)
    root = config.data_dir()
    assert not (root / migration.PENDING).exists() and not (root / (migration.PENDING + ".partial")).exists() and not (root / migration.WORK).exists()
    assert not (root.parent / "evil").exists() and not (root / "hub.json").exists()


def _info(name: str, size: int) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.size = size
    return info


def test_refuses_oversized_expansion(tmp_path, monkeypatch):
    """展開後の合計・1 ファイル・件数の上限を超えるものを断る（tar 爆弾）。manifest の大きさの申告を偽っても、実際に読んだ分で止める。"""
    use(tmp_path / "d", monkeypatch)
    out = build(tmp_path / "big.tar.gz", {"news/a.json": b"0" * 3000, "news/b.json": b"0" * 3000})
    with pytest.raises(migration.MigrationError, match="大きさ"):
        migration.inspect(out, max_total=5000)
    with pytest.raises(migration.MigrationError, match="大きすぎ"):
        migration.inspect(out, max_member=2000)
    with pytest.raises(migration.MigrationError, match="数"):
        migration.inspect(out, max_members=2)
    assert migration.inspect(out)["ok"]
    # 申告（manifest）は小さいが、実際は大きい
    body = b"0" * 100_000
    liar = build(tmp_path / "liar.tar.gz", {"news/a.json": body}, manifest_over={"files": [{"path": "news/a.json", "size": 10, "sha256": "0" * 64, "kind": "file"}]})
    with pytest.raises(migration.MigrationError):
        migration.inspect(liar, max_total=1000)


# ---- 適用の失敗 ----

def test_apply_failure_restores_original(tmp_path, monkeypatch):
    """適用の途中で失敗したら、今のデータを元へ戻し、結果に失敗を残し、予約は restore-failed へ（起動のたびに繰り返さない）。"""
    use(tmp_path / "a", monkeypatch)
    populate()
    out = tmp_path / "x.tar.gz"
    migration.export_archive(out)
    close_all()
    b = use(tmp_path / "b", monkeypatch)
    auth.create_admin("other", "y" * 12)
    secretbox.set_secret("mine", "kept")
    close_all()
    before = tree(b)
    migration.stage(out)
    real, count = os.replace, {"n": 0}

    def flaky(src, dst):
        if "/restore-pending/data/" in str(src):
            count["n"] += 1
            if count["n"] == 2:
                raise OSError("disk error")
        return real(src, dst)

    monkeypatch.setattr(migration.os, "replace", flaky)
    result = migration.apply_pending()
    assert result["ok"] is False and migration.last_result()["ok"] is False
    monkeypatch.undo()
    use(tmp_path / "b", monkeypatch)
    assert {k: v for k, v in tree(b).items() if not k.startswith(("restore", "news/news.sqlite3-")) and not k.endswith(("-shm", "-wal"))} == {k: v for k, v in before.items() if not k.startswith("news/news.sqlite3-") and not k.endswith(("-shm", "-wal"))}
    assert not list(b.glob("restore-backup-*")) and (b / result["failed"]).is_dir() and not (b / migration.PENDING).exists()
    assert migration.apply_pending() is None


def test_older_database_is_migrated_on_open(tmp_path, monkeypatch):
    """旧い版の DB（後から足した列が無い）を取り込んでも、起動の移行（db._open）で列が足され、行が残る。"""
    use(tmp_path / "a", monkeypatch)
    populate()
    with db.session() as s:
        s.add(db.EntityCard(entity_id=1, model="m", summary="x"))
        s.commit()
    out = tmp_path / "x.tar.gz"
    migration.export_archive(out)
    close_all()
    # 旧い版の書き出しに作り直す: 列を落とし、manifest を合わせる
    work = tmp_path / "old"
    with tarfile.open(out) as tar:
        tar.extractall(work, filter="data")
    path = work / "data" / "news" / "news.sqlite3"
    con = sqlite3.connect(path)
    con.execute("DROP INDEX IF EXISTS ix_news_items_cold") if False else None
    con.execute("ALTER TABLE entity_cards DROP COLUMN questions")
    con.commit()
    con.close()
    manifest = json.loads((work / "manifest.json").read_text())
    for f in manifest["files"]:
        if f["path"] == "news/news.sqlite3":
            f["size"], f["sha256"] = path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest()
    old = tmp_path / "old.tar.gz"
    with tarfile.open(old, "w:gz") as tar:
        raw = json.dumps(manifest).encode()
        tar.addfile(_info("manifest.json", len(raw)), io.BytesIO(raw))
        for f in manifest["files"]:
            tar.add(work / "data" / f["path"], arcname="data/" + f["path"], recursive=False)
    b = use(tmp_path / "b", monkeypatch)
    migration.stage(old)
    assert migration.apply_pending()["ok"]
    con = sqlite3.connect(b / "news" / "news.sqlite3")
    assert "questions" not in [r[1] for r in con.execute("PRAGMA table_info(entity_cards)")]
    con.close()
    with db.session() as s:      # 開くと移行が走る
        assert s.query(NewsItem).count() == 1
    con = sqlite3.connect(b / "news" / "news.sqlite3")
    assert "questions" in [r[1] for r in con.execute("PRAGMA table_info(entity_cards)")]
    con.close()


# ---- 表の網羅 ----

def test_every_data_dir_name_used_by_code_is_classified():
    """コードが data_dir() / "名前" として使う名前は、全部 TOP の表にある（新しいファイルを足したのに書き出しから漏れない）。"""
    src = Path(migration.__file__).parent
    names = set()
    for f in src.glob("*.py"):
        text = f.read_text(encoding="utf-8")
        names |= set(re.findall(r'data_dir\(\)\s*/\s*"([A-Za-z0-9._-]+)"', text))
        names |= set(re.findall(r'root\s*/\s*"([^"/]+)"', text)) if f.name in ("hubconf.py",) else set()
    names -= {"news"} | set()
    unknown = {n for n in names if migration.classify_top(n)[1].startswith("分類されていない")}
    assert not unknown, f"data_dir 直下の新しい名前を migration.TOP に足してください: {unknown}"


def test_docs_table_matches_top():
    """docs/ARCHITECTURE.md の「移すもの・移さないもの」の表が TOP と同じ名前を全部挙げている。"""
    text = (Path(migration.__file__).resolve().parents[2] / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    missing = [n for n in migration.TOP if f"`{n}" not in text]
    assert not missing, missing


def test_enumeration_has_no_unclassified(tmp_path, monkeypatch):
    use(tmp_path / "a", monkeypatch)
    populate()
    close_all()
    take, skipped = migration.enumerate_files()
    names = {r for r, _ in take}
    assert {"auth.sqlite3", "secret.key", "secrets.json", "news/news.sqlite3", "news/settings.json", "news/sources.json", f"artifacts/images/{'a' * 64}.png"} <= names
    assert "hub.json" not in names and any(s["path"] == "hub.json" for s in skipped)
    assert not [s for s in skipped if s["reason"].startswith("分類されていない")]


def test_max_per_list_is_1000():
    assert sources.MAX_PER_LIST == 1000


# ---- API ----

def test_api_requires_admin(anon_client):
    for method, url in (("get", "/api/v1/migration"), ("post", "/api/v1/migration/export"), ("post", "/api/v1/migration/upload"),
                        ("post", "/api/v1/migration/stage"), ("delete", "/api/v1/migration/pending")):
        assert getattr(anon_client, method)(url).status_code == 401, url


def test_api_token_cannot_use_migration(client):
    uid = user_id_of(ADMIN_NAME)
    token = auth.create_token(uid, "t", "read")["token"]
    client.cookies.clear()
    assert client.get("/api/v1/migration", headers={"Authorization": f"Bearer {token}"}).status_code == 403


def user_id_of(name: str) -> int:
    return auth._db().execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()[0]   # noqa: SLF001


def test_api_export_download_upload_stage_cancel(client, monkeypatch, tmp_path):
    h = CSRF_HEADERS
    made = client.post("/api/v1/migration/export", json={"include_secrets": False}, headers=h)
    assert made.status_code == 200, made.text
    got = client.get(f"/api/v1/migration/export/{made.json()['id']}")
    assert got.status_code == 200 and got.content[:2] == b"\x1f\x8b" and len(got.content) == made.json()["size"]
    assert client.get(f"/api/v1/migration/export/{made.json()['id']}").status_code == 404      # 渡したら消える
    root = config.data_dir()
    assert not list((root / migration.WORK).glob("export-*"))
    bad = client.post("/api/v1/migration/upload", content=b"not an archive", headers=h)
    assert bad.status_code == 422 and not list((root / migration.WORK).glob("upload-*"))
    up = client.post("/api/v1/migration/upload", content=got.content, headers=h)
    assert up.status_code == 200 and up.json()["inspect"]["includes_secrets"] is False
    staged = client.post("/api/v1/migration/stage", json={"id": up.json()["id"]}, headers=h)
    assert staged.status_code == 200 and staged.json()["pending"]["result"]["ok"]
    assert client.get("/api/v1/migration").json()["pending"] is not None
    assert client.delete("/api/v1/migration/pending", headers=h).json() == {"cancelled": True}
    assert client.get("/api/v1/migration").json()["pending"] is None
    monkeypatch.setattr(migration, "max_upload_bytes", lambda: 1000)
    big = client.post("/api/v1/migration/upload", content=b"0" * 5000, headers=h)
    assert big.status_code == 413 and not list((root / migration.WORK).glob("upload-*"))
    assert client.post("/api/v1/migration/stage", json={"id": "../x"}, headers=h).status_code == 404


def test_api_rejects_cross_origin_post(client):
    r = client.post("/api/v1/migration/export", json={}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


# ---- CLI ----

def test_cli_export_inspect_import_verify(tmp_path, monkeypatch, capsys):
    from noesis import cli

    use(tmp_path / "a", monkeypatch)
    populate()
    close_all()
    out = tmp_path / "x.tar.gz"
    assert cli.main(["backup-export", "--out", str(out), "--data-dir", str(tmp_path / "a")]) == 0
    assert cli.main(["backup-export", "--out", str(out)]) == 1      # 上書きしない
    assert cli.main(["backup-inspect", str(out)]) == 0
    assert "記事 1" in capsys.readouterr().out
    b = tmp_path / "b"
    monkeypatch.setattr(cli, "_hub_running", lambda: True)
    assert cli.main(["backup-import", str(out), "--data-dir", str(b), "--apply-now"]) == 1      # 動いていれば適用しない
    assert (b / migration.PENDING).is_dir()
    monkeypatch.setattr(cli, "_hub_running", lambda: False)
    assert cli.main(["backup-import", str(out), "--data-dir", str(b), "--apply-now"]) == 0
    assert cli.main(["backup-verify", str(out), "--data-dir", str(b)]) == 0
    (b / "news" / "settings.json").write_text("{}")
    assert cli.main(["backup-verify", str(out), "--data-dir", str(b)]) == 1
    assert "不一致" in capsys.readouterr().out
