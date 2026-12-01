"""外部のプロセスを起こす入口（subprocess を使う場所は、このファイルだけ）。

- 起こせるのは ALLOWED の命令だけ（インストーラーの台本・Linux の自動更新の見張りの台本）と、`run_allowed` の表（git・pip・npm の決まった形だけ）。先頭の 3 つ（/bin/sh・-c・台本）が一致しなければ断る。
  台本は固定の文字列で、利用者の入力・取得した文字列は引数（$1〜$7）としてだけ渡す（shell=True は使わない。配列で渡す）。
- 新しいセッションの子として流す（サーバーの停止で一緒に止まらない）。標準入出力は捨てる。
- 根拠: AGENTS.md「道は関所に集める」。route_verify が、ここ以外での subprocess・os.system の使用を落とす（2026-11-30）。
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

# QPKG のインストーラーを流す台本。$1 = 取得した .qpkg・$2 = ログ・$3 = 結果の json・$4〜$6 = 種類・元の版・先の版・$7 = QPKG の置き場（あれば起動の確認）
# 自動更新（docs/UPDATE.md）: QPKG の入れ替えのあと、新しい版が health に出るかを待ち、出なければ前の版（$8）を入れ直す。結果は $3 の json（kind=update・rc=90 が「起動を確かめられず戻した」）。
# $8 が空なら待たない（前の版が手元に無い）。$9 = health の URL・$10 = 待つ秒数。curl が無ければ確かめを省く。
INSTALLER_SCRIPT = (
    'sh "$1" >"$2" 2>&1; rc=$?; '
    'if [ "$rc" = 0 -o "$rc" = 10 ] && [ -n "$8" ] && [ -n "$7" ] && [ -x "$7/Noesis.sh" ] && command -v curl >/dev/null 2>&1; then '
    '"$7/Noesis.sh" status >/dev/null 2>&1 || "$7/Noesis.sh" start >/dev/null 2>&1; '
    'i=0; ok=0; while [ "$i" -lt "${10:-120}" ]; do curl -fsS -m 3 "$9" 2>/dev/null | grep -q "\\"version\\": *\\"$6\\"" && { ok=1; break; }; sleep 3; i=$((i+3)); done; '
    'if [ "$ok" != 1 ]; then echo "起動を確かめられず、前の版を入れ直します" >>"$2"; sh "$8" >>"$2" 2>&1; rc=90; fi; '
    'fi; '
    'printf \'{"kind":"%s","from":"%s","to":"%s","rc":%s,"at":"%s"}\\n\' "$4" "$5" "$6" "$rc" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$3.tmp" && mv "$3.tmp" "$3"; '
    'if [ -n "$7" ] && [ -x "$7/Noesis.sh" ]; then "$7/Noesis.sh" status >/dev/null 2>&1 || "$7/Noesis.sh" start >/dev/null 2>&1; fi'
)
# Linux（git の checkout）の自動更新の見張り: 再起動 → health で版を確かめる → だめなら前の commit へ戻して build・再起動。結果は $5 の json（rc=90 が戻した）。
# $1 = checkout・$2 = 前の commit・$3 = 先の版・$4 = health の URL・$5 = 結果の json・$6 = python・$7 = npm・$8 = 待つ秒数・$9 = 元の版
LINUX_WATCH_SCRIPT = (
    'cd "$1" || exit 1; systemctl --user restart noesis.service; rc=$?; ok=0; i=0; '
    'if [ "$rc" = 0 ]; then while [ "$i" -lt "$8" ]; do '
    '"$6" -I -c \'import sys,json,urllib.request as u; sys.exit(0 if json.load(u.urlopen(sys.argv[1],timeout=3))["version"]==sys.argv[2] else 1)\' "$4" "$3" >/dev/null 2>&1 && { ok=1; break; }; sleep 3; i=$((i+3)); done; fi; '
    'if [ "$ok" = 1 ]; then st=0; else '
    'git checkout --detach "$2" >/dev/null 2>&1 && "$6" -m pip install -e backend --no-deps --no-build-isolation --no-index >/dev/null 2>&1; '
    '(cd frontend && "$7" run build >/dev/null 2>&1); systemctl --user restart noesis.service; st=90; fi; '
    'printf \'{"kind":"linux","from":"%s","to":"%s","rc":%s,"at":"%s"}\\n\' "$9" "$3" "$st" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$5.tmp" && mv "$5.tmp" "$5"'
)
ALLOWED: dict[str, tuple[str, ...]] = {"installer": ("/bin/sh", "-c", INSTALLER_SCRIPT)}
_WATCH_HEAD = ("systemd-run", "--user", "--collect", "--quiet")


class CommandRefused(ValueError):
    """許した命令ではない。"""


def spawn_detached(cmd: list[str], env: dict, cwd: Path) -> None:
    """許した命令（ALLOWED の先頭と一致するもの）だけを、新しいセッションの子として起こす。"""
    if not any(tuple(cmd[:len(head)]) == head for head in ALLOWED.values()):
        raise CommandRefused("許していない命令です")
    subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,  # noqa: S603
                     start_new_session=True, close_fds=True)


# ---- 決まった形の命令を、結果を待って流す（git・pip・npm・systemd-run）。自動更新の Linux の手順だけが使う ----

_ARG = re.compile(r"^[A-Za-z0-9._/:^{}@~+=,-]{1,300}$")
_GIT_BAD = ("--upload-pack", "--receive-pack", "--exec", "--config", "--output", "--git-dir", "--work-tree")
_GIT_SUBS = {"fetch", "status", "rev-parse", "symbolic-ref", "describe", "checkout", "branch", "show", "cat-file", "merge-base"}


def _allowed_form(argv: list[str]) -> bool:
    exe = Path(argv[0]).name if argv else ""
    rest = argv[1:]
    if exe == "git":
        return bool(rest) and rest[0] in _GIT_SUBS and all(_ARG.match(a) and not a.startswith(_GIT_BAD) and a != "-c" for a in rest) \
            and (rest[0] != "checkout" or (len(rest) == 3 and rest[1] == "--detach")) and (rest[0] != "fetch" or rest == ["fetch", "--tags", "--quiet", "origin"])
    if exe.startswith("python"):
        return rest == ["-m", "pip", "install", "-e", "backend", "--no-deps", "--no-build-isolation", "--no-index"]
    if exe == "npm":
        return rest == ["run", "build"]
    if exe == "systemd-run":
        return tuple(argv[:4]) == _WATCH_HEAD and len(argv) >= 12 and argv[4].startswith("--unit=noesis-autoupdate-") and argv[5].startswith("--setenv=") and argv[6].startswith("--setenv=") \
            and tuple(argv[7:10]) == ("/bin/sh", "-c", LINUX_WATCH_SCRIPT) and argv[10] == "sh"
    return False


def run_allowed(argv: list[str], cwd: Path, *, env: dict | None = None, timeout: float = 600.0) -> tuple[int, str]:
    """決まった形の命令だけを流して（shell=True ではない）、終了コードと出力の終わりの部分を返す。形が違えば CommandRefused。"""
    if not _allowed_form(argv):
        raise CommandRefused("許していない命令です")
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, check=False)  # noqa: S603
    except subprocess.TimeoutExpired:
        return 124, "時間切れ"
    except OSError as exc:
        return 127, f"起こせません（{type(exc).__name__}）"
    return done.returncode, done.stdout.decode("utf-8", "replace")[-4000:]
