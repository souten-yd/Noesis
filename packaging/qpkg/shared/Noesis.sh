#!/bin/sh
# Noesis の起動・停止（QTS の App Center と /etc/init.d から呼ばれる）。
# データの置き場は qpkg.conf の Data_Dir（既定 .qpkg/Noesis-data。QPKG を更新・削除しても残る）。
CONF=${QNH_QPKG_CONF:-/etc/config/qpkg.conf}
GETCFG=${QNH_GETCFG:-/sbin/getcfg}
LOG_TOOL=${QNH_LOG_TOOL:-/sbin/log_tool}
RUN_DIR=${QNH_RUN_DIR:-/var/run}
QPKG_NAME=Noesis
QPKG_ROOT=$($GETCFG $QPKG_NAME Install_Path -f "$CONF")
DATA=$($GETCFG $QPKG_NAME Data_Dir -d "" -f "$CONF")
[ -n "$DATA" ] || DATA="${QPKG_ROOT%/*}/Noesis-data"
PORT=$($GETCFG $QPKG_NAME Web_Port -d 8790 -f "$CONF")
PIDFILE="$RUN_DIR/noesis.pid"
TOKEN_NOTED="$RUN_DIR/noesis.token-noted"
PY="$QPKG_ROOT/python/bin/python3"
export QNAP_QPKG=$QPKG_NAME
# Python・依存・サーバー・画面は、起動のときにメモリ（tmpfs）へ展開して、その上で動かす（読み書きを最小にする。docs/QPKG.md「メモリ上の実行」）
[ -f "$QPKG_ROOT/ram-stage.sh" ] && . "$QPKG_ROOT/ram-stage.sh"

running() {
    [ -f "$PIDFILE" ] || return 1
    pid=$(cat "$PIDFILE" 2>/dev/null)
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

port_busy() {
    # サーバーと同じ形（待ち受けの番地・SO_REUSEADDR）で試しに bind して、取れなければふさがっている。
    # 別のアプリが同じ番号を使っていると、サーバーは起きてすぐ終わる（2026-12-01 の実機: 127.0.0.1:8788 を別の node が使っていた。それ以降、既定は 8790 に固定）
    "$QPKG_ROOT/python/bin/python3" -I -c 'import socket,sys
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try: s.bind((sys.argv[1], int(sys.argv[2])))
except OSError: sys.exit(0)
sys.exit(1)' "${QNH_HOST:-0.0.0.0}" "$PORT" 2>/dev/null
}

warn_log() {
    echo "$1"
    [ -x "$LOG_TOOL" ] && "$LOG_TOOL" -t 2 -a "$1"
}

poke_status() {
    # サーバーの auth/status を 1 回読む（番号のファイルが無ければ、サーバーが用意する）。終了コード: 0 = 管理者がまだいない・1 = いる・2 = まだ答えない
    "$PY" -I -c 'import json,sys,urllib.request
try: d=json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://127.0.0.1:%s/api/v1/auth/status" % sys.argv[1], timeout=5))
except Exception: sys.exit(2)
sys.exit(0 if d.get("setup_needed") else 1)' "$PORT" 2>/dev/null
}

note_setup_token() {
    # 管理者がまだいなければ、一回限りの番号を QTS のシステムのログ（管理者だけが見られる）に出す。1 つの番号につき 1 回だけ。
    # 待ちは最大 QNH_TOKEN_WAIT 秒（既定 180。Celeron では import と DB を開くのに 30 秒を超えることがある。2026-12-20 に 30 秒を見直した）。
    # サーバーが答えるようになったら auth/status を読んで、番号のファイルが無ければサーバーに作らせる（置き場が動いている間に消えた場合も）。
    i=0
    while [ $i -lt "${QNH_TOKEN_WAIT:-180}" ]; do
        [ -f "$DATA/setup-token.txt" ] && break
        running || return 0
        if [ $((i % 3)) -eq 0 ]; then
            poke_status
            [ $? -eq 1 ] && return 0      # 管理者がいる。番号は要らない
        fi
        sleep 1; i=$((i + 1))
    done
    [ -f "$DATA/setup-token.txt" ] || return 0
    token=$(head -n 1 "$DATA/setup-token.txt")
    [ -f "$TOKEN_NOTED" ] && [ "$(cat "$TOKEN_NOTED")" = "$token" ] && return 0
    if [ -x "$LOG_TOOL" ]; then
        "$LOG_TOOL" -t 0 -a "[Noesis] 最初の管理者を作る一回限りの番号: $token （http://<NAS の IP>:$PORT/ を開いて入力）"
    fi
    echo "$token" > "$TOKEN_NOTED"
}

case "$1" in
  start)
    ENABLED=$($GETCFG $QPKG_NAME Enable -u -d FALSE -f "$CONF")
    if [ "$ENABLED" != "TRUE" ]; then
        echo "$QPKG_NAME is disabled."
        exit 1
    fi
    if running; then
        echo "$QPKG_NAME is already running."
        exit 0
    fi
    mkdir -p "$DATA" && chmod 700 "$DATA"
    if port_busy; then
        warn_log "[Noesis] ポート $PORT を別のプログラムが使っているため起動できません。Noesis の番号は 8790 に固定です。8790 を使っているプログラムを止めてください（sudo netstat -tlnp | grep :$PORT で分かります）"
        exit 1
    fi
    RUN_ROOT="$QPKG_ROOT"; RUN_TMP=""
    type ram_stage >/dev/null 2>&1 && ram_stage "$QPKG_ROOT" "$($GETCFG $QPKG_NAME Version -d 0 -f "$CONF")"
    PY="$RUN_ROOT/python/bin/python3"
    # 待ち受けは LAN（0.0.0.0）。最初の管理者は一回限りの番号を知っている人だけが作れる（NOESIS_SETUP_TOKEN=1）
    # glibc の arena（スレッドごとの 64MB の heap）の保持を絞る。5 時間の実測で常駐 1254→481MB（評価書 2026-12-02 QNAP 軽量化）。QNH_MALLOC_ARENA_MAX などで変えられる
    # .pyc は build のときに作ってある。動いている間に QPKG の置き場へ書かない（PYTHONDONTWRITEBYTECODE）
    # サーバーの出力は、終わったときの最後の 32KB だけを $DATA/last-start.log に書く（tail は終わるまで溜めるので、動いている間は書かない）
    rm -f "$PIDFILE"
    { env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$DATA" LANG=C.UTF-8 TZ="${TZ:-}" \
        NOESIS_DATA="$DATA" NOESIS_HOST="${QNH_HOST:-0.0.0.0}" NOESIS_PORT="$PORT" NOESIS_WEB="$RUN_ROOT/web" \
        NOESIS_DISCOVERY_PORT="$PORT" NOESIS_SETUP_TOKEN=1 PYTHONPATH="$RUN_ROOT/app:$RUN_ROOT/site" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 ${RUN_TMP:+TMPDIR="$RUN_TMP" SQLITE_TMPDIR="$RUN_TMP"} \
        SSL_CERT_FILE="$RUN_ROOT/site/certifi/cacert.pem" \
        MALLOC_ARENA_MAX="${QNH_MALLOC_ARENA_MAX:-2}" MALLOC_TRIM_THRESHOLD_="${QNH_MALLOC_TRIM_THRESHOLD:-262144}" MALLOC_MMAP_THRESHOLD_="${QNH_MALLOC_MMAP_THRESHOLD:-262144}" \
        NOESIS_INSTALL="${QNH_INSTALL:-qpkg}" NOESIS_QPKG_ROOT="$QPKG_ROOT" QNAP_QPKG="$QPKG_NAME" \
        NOESIS_UPDATE_TEST_FEED="${QNH_UPDATE_TEST_FEED:-}" NOESIS_UPDATE_TEST_PUBKEY="${QNH_UPDATE_TEST_PUBKEY:-}" \
        "$PY" -m noesis.cli run 2>&1 &
      echo $! > "$PIDFILE"; wait; } | tail -c 32768 > "$DATA/last-start.log" &
    i=0; while [ ! -s "$PIDFILE" ] && [ $i -lt 50 ]; do sleep 0.1 2>/dev/null || sleep 1; i=$((i + 1)); done
    # 起きてすぐ終わったら（番号の取り合い・データの作り替えの失敗など）、システムのログに知らせる
    ( sleep 15; running || [ ! -f "$PIDFILE" ] || warn_log "[Noesis] サーバーが起動の直後に終わりました。詳しくは $DATA/last-start.log を見てください" ) &
    note_setup_token &
    ;;

  stop)
    if running; then
        pid=$(cat "$PIDFILE")
        kill -TERM "$pid" 2>/dev/null
        # メモリに溜めた記事を書き切るのを待つ（最大 100 秒。超えたら強制終了）
        i=0
        while kill -0 "$pid" 2>/dev/null && [ $i -lt 100 ]; do sleep 1; i=$((i + 1)); done
        kill -0 "$pid" 2>/dev/null && kill -KILL "$pid" 2>/dev/null
    fi
    rm -f "$PIDFILE"
    ;;

  token)
    # 動いているサーバーが「最初の管理者を作る」状態のとき、一回限りの番号を出す（なければサーバーに作らせる）。QTS のログにも 1 度だけ出す。SSH で: sh /etc/init.d/Noesis.sh token
    running || { echo "$QPKG_NAME is not running."; exit 1; }
    poke_status
    case $? in
      1) echo "管理者はすでにいます。番号は要りません。"; exit 0 ;;
      2) echo "サーバーがまだ答えません。しばらくして、もう一度実行してください。"; exit 1 ;;
    esac
    note_setup_token
    if [ -f "$DATA/setup-token.txt" ]; then head -n 1 "$DATA/setup-token.txt"; exit 0; fi
    echo "番号を用意できませんでした（NOESIS_SETUP_TOKEN が有効か確かめてください）。"; exit 1
    ;;

  restart)
    $0 stop
    $0 start
    ;;

  status)
    if running; then echo "running"; exit 0; else echo "stopped"; exit 1; fi
    ;;

  remove)
    type ram_clean >/dev/null 2>&1 && ram_clean
    ;;

  *)
    echo "Usage: $0 {start|stop|restart|status|token|remove}"
    exit 1
esac

exit 0
