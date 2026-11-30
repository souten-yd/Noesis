#!/bin/sh
# QnapNewsHub の実行の環境（Python・依存・サーバー・画面）をメモリ（tmpfs）へ展開する（docs/QPKG.md「メモリ上の実行」）。
# QNAP のディスクは、起動のときに 1 回だけ読む。動いている間の import・.so の読み込み・一時ファイルは、メモリの上で済む。
# QnapNewsHub.sh から `. ram-stage.sh` で読み込み、ram_stage を呼ぶ。結果は変数 RUN_ROOT（実行する置き場）と RUN_TMP（一時ファイルの置き場）。
# 展開できなかったとき（領域が足りない・コピーの食い違い・起動の確認に失敗）は、ディスクのまま動く（RUN_ROOT = QPKG の置き場）。展開の失敗でアプリを止めない。
#
# 環境（試験・模擬で差し替える）:
#   QNH_RAM=0            メモリへ展開しない
#   QNH_RAM_DIR          展開の置き場（既定 /dev/shm/qnapnewshub）
#   QNH_RAM_MOUNT=1      置き場が tmpfs でなければ mount -t tmpfs する（QTS の root の起動のとき。Linux の試験では要らない）
#   QNH_RAM_SIZE_MB      mount するときの大きさ（既定 768）
#   QNH_DF               df の代わり（試験用）
RAM_PARTS="python site app web"

ram_log() { echo "[ram-stage] $*"; }

ram_kb_used() {      # $1 の下の使用量（KB）
    du -sk "$1" 2>/dev/null | awk '{print $1}'
}

ram_kb_avail() {      # $1 を含むファイルシステムの空き（KB）
    ${QNH_DF:-df} -Pk "$1" 2>/dev/null | awk 'NR==2 {print $4}'
}

ram_count() {      # $1 の下のファイルとリンクの数
    find "$1" \( -type f -o -type l \) 2>/dev/null | wc -l | tr -d ' '
}

ram_stage() {      # $1 = QPKG の置き場  $2 = 版  $3 = python の実行ファイルの相対の道（既定 python/bin/python3）
    src="$1"; ver="$2"; pyrel="${3:-python/bin/python3}"
    RUN_ROOT="$src"; RUN_TMP=""
    [ "${QNH_RAM:-1}" = "0" ] && { ram_log "メモリへの展開は切です（QNH_RAM=0）。ディスクのまま動かします"; return 0; }
    base="${QNH_RAM_DIR:-/dev/shm/qnapnewshub}"
    mkdir -p "$base" 2>/dev/null || { ram_log "置き場 $base を作れません。ディスクのまま動かします"; return 0; }
    chmod 700 "$base" 2>/dev/null
    if [ "${QNH_RAM_MOUNT:-0}" = "1" ] && ! grep -q " $base tmpfs " /proc/mounts 2>/dev/null; then
        mount -t tmpfs -o "size=${QNH_RAM_SIZE_MB:-768}m,mode=0700" tmpfs "$base" 2>/dev/null || { ram_log "tmpfs を mount できません。ディスクのまま動かします"; return 0; }
    fi
    dst="$base/run-$ver"
    if [ -f "$dst/.complete" ]; then      # 同じ版が展開済み（アプリだけの再起動）。コピーし直さない
        RUN_ROOT="$dst"; RUN_TMP="$base/tmp"; mkdir -p "$RUN_TMP"; ram_log "展開済みを使います: $dst"; return 0
    fi
    need=0
    for p in $RAM_PARTS; do
        [ -d "$src/$p" ] || { ram_log "$src/$p がありません。ディスクのまま動かします"; return 0; }
        need=$((need + $(ram_kb_used "$src/$p")))
    done
    have=$(ram_kb_avail "$base")
    # 古い版の展開と、途中で止まった展開を先に消す（空きに数える）
    rm -rf "$base"/run-* "$base"/stage.* 2>/dev/null
    have=$(ram_kb_avail "$base")
    want=$((need + need / 8 + 32768))      # コピーする量 ＋ 1 割強 ＋ 32MB（一時ファイルの余裕）
    if [ -z "$have" ] || [ "$have" -lt "$want" ]; then
        ram_log "メモリの空きが足りません（要る ${want}KB・空き ${have:-?}KB）。ディスクのまま動かします"; return 0
    fi
    work="$base/stage.$$"
    mkdir -p "$work"
    for p in $RAM_PARTS; do
        cp -a "$src/$p" "$work/$p" || { ram_log "$p のコピーに失敗しました。ディスクのまま動かします"; rm -rf "$work"; return 0; }
    done
    for p in $RAM_PARTS; do      # コピーの食い違い（ファイルの数）を確かめる
        [ "$(ram_count "$src/$p")" = "$(ram_count "$work/$p")" ] || { ram_log "$p のコピーが食い違っています。ディスクのまま動かします"; rm -rf "$work"; return 0; }
    done
    # 起動の確認: メモリの上の Python で、メモリの上のサーバーが import できること
    if ! PYTHONPATH="$work/app:$work/site" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 "$work/$pyrel" -c "import qnapnewshub" >/dev/null 2>&1; then
        ram_log "メモリの上の Python が起動できません。ディスクのまま動かします"; rm -rf "$work"; return 0
    fi
    : > "$work/.complete"
    mv "$work" "$dst" || { ram_log "展開の置き換えに失敗しました。ディスクのまま動かします"; rm -rf "$work"; return 0; }
    mkdir -p "$base/tmp"; chmod 700 "$base/tmp"
    RUN_ROOT="$dst"; RUN_TMP="$base/tmp"
    ram_log "メモリへ展開しました: $dst（約 $((need / 1024))MB）"
    return 0
}

ram_clean() {      # アンインストールのとき: 展開を消し、mount していれば外す
    base="${QNH_RAM_DIR:-/dev/shm/qnapnewshub}"
    [ -d "$base" ] || return 0
    rm -rf "$base"/run-* "$base"/stage.* "$base"/tmp 2>/dev/null
    if [ "${QNH_RAM_MOUNT:-0}" = "1" ] && grep -q " $base tmpfs " /proc/mounts 2>/dev/null; then umount "$base" 2>/dev/null; fi
    rmdir "$base" 2>/dev/null
    return 0
}
