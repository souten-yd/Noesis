"""外部のプロセスを起こす入口（subprocess を使う場所は、このファイルだけ）。

- 起こせるのは ALLOWED の命令だけ（いまはインストーラーの台本 1 つ）。先頭の 3 つ（/bin/sh・-c・台本）が一致しなければ断る。
  台本は固定の文字列で、利用者の入力・取得した文字列は引数（$1〜$7）としてだけ渡す（shell=True は使わない。配列で渡す）。
- 新しいセッションの子として流す（サーバーの停止で一緒に止まらない）。標準入出力は捨てる。
- 根拠: AGENTS.md「道は関所に集める」。route_verify が、ここ以外での subprocess・os.system の使用を落とす（2026-11-30）。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

# QPKG のインストーラーを流す台本。$1 = 取得した .qpkg・$2 = ログ・$3 = 結果の json・$4〜$6 = 種類・元の版・先の版・$7 = QPKG の置き場（あれば起動の確認）
INSTALLER_SCRIPT = (
    'sh "$1" >"$2" 2>&1; rc=$?; '
    'printf \'{"kind":"%s","from":"%s","to":"%s","rc":%s,"at":"%s"}\\n\' "$4" "$5" "$6" "$rc" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$3.tmp" && mv "$3.tmp" "$3"; '
    'if [ -n "$7" ] && [ -x "$7/QnapNewsHub.sh" ]; then "$7/QnapNewsHub.sh" status >/dev/null 2>&1 || "$7/QnapNewsHub.sh" start >/dev/null 2>&1; fi'
)
ALLOWED: dict[str, tuple[str, ...]] = {"installer": ("/bin/sh", "-c", INSTALLER_SCRIPT)}


class CommandRefused(ValueError):
    """許した命令ではない。"""


def spawn_detached(cmd: list[str], env: dict, cwd: Path) -> None:
    """許した命令（ALLOWED の先頭と一致するもの）だけを、新しいセッションの子として起こす。"""
    if not any(tuple(cmd[:len(head)]) == head for head in ALLOWED.values()):
        raise CommandRefused("許していない命令です")
    subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,  # noqa: S603
                     start_new_session=True, close_fds=True)
