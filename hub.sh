#!/usr/bin/env bash
# Noesisの起動と試験の台本。
#   ./hub.sh setup          .venv を作って依存を入れる（版は backend/pyproject.toml で固定）
#   ./hub.sh test [args]    試験（pytest）
#   ./hub.sh tests run|report|failures|catalog …  試験の管理（台帳・囲い。testharness.toml）
#   ./hub.sh build          画面を build する（frontend で npm ci → tsc → vite build。できた frontend/dist をバックエンドが / 以下で配る）
#   ./hub.sh icons          アイコン（frontend/icons/*.svg → frontend/public/*.png・packaging/qpkg/icons/*.png）を作り直す。PLAYWRIGHT_BROWSERS_PATH のブラウザで描く
#   ./hub.sh e2e [args]     画面の E2E（Playwright）。一時の置き場でバックエンドを起こして流す（本物のデータには触れない）。
#                           ブラウザは PLAYWRIGHT_BROWSERS_PATH のものを使う（install はしない）。撮影は NOESIS_SHOTS_DIR にも写す
#   ./hub.sh qpkg           QNAP の QPKG（x86_64）を作る → dist/Noesis_<版>_x86_64.qpkg（packaging/qpkg/build.sh。podman と QDK を使う）
#   ./hub.sh release <版> [--prerelease] [--notes ノートのファイル] [--dry-run]
#                           版の書き換えの確認 → test → build → qpkg → 署名（packaging/release/sign.py。秘密鍵は NOESIS_SIGNING_KEY・既定 ~/.keys/qnapnewshub-release.pem）
#                           → gh release create。--dry-run は最後の gh release create を表示するだけ（docs/UPDATE.md）
#   ./hub.sh run            127.0.0.1:8790 で起動（NOESIS_HOST / NOESIS_PORT か設定の API で変える）
#   ./hub.sh install-service   systemd のユーザーの単位 noesis.service を ~/.config/systemd/user に書いて有効にする（root は使わない。停電のあと自動で起きる）
#   ./hub.sh uninstall-service 止めて、無効にして、単位を消す（データの置き場は消さない）
#   ./hub.sh print-service     単位の中身だけを表示する（何も書かない）
#   ./hub.sh create-admin   最初の管理者を作る（パスワードは対話で入力）
#   ./hub.sh set-openrouter-key  OpenRouter の鍵を暗号化して保存
#   ./hub.sh llm-try --provider gateway|openrouter --base <URL> --model <名前> --items <件数>
#                           取り出しを 1 回だけ流して、検査の結果・物と facts を表示する（評価用。記事は NOESIS_DATA の DB の新しい順。鍵は環境変数 NOESIS_LLM_TRY_KEY。何も書かない）
#   ./hub.sh numeric-try --provider gateway|openrouter --base <URL> --model <名前> --items <件数> [--bench]
#                           数値パス（numeric.py）を流して、候補の文のある記事・LLM が返した数値・検査を通った数値・条件の欄ごとの埋まり方を表示する（何も書かない。鍵は NOESIS_LLM_TRY_KEY か置き場の secretbox）
#   ./hub.sh eval-retrieval --data <評価用 DB の置き場（コピー）> --questions <json> --out <md> [--build]
#                           検索の評価の物差し（問いの集め・5 つの道・Recall/MRR/nDCG/文脈の密度/時間）。外へ通信しない・LLM は呼ばない。結果は公開しない（docs/DESIGN.md）
#   ./hub.sh eval-measure <sample|draft|verify-sheet|check-gold|score> ...
#                           抽出の独立した物差し（MEASUREMENT 5.1・5.2）。正解データの下書き・検証表・gold の検査・取り出しの採点。draft だけ環境変数 EVAL_MEASURE_LLM_URL・_MODEL・_KEY の LLM を呼ぶ。出力は評価の置き場へ（リポジトリに入れない）
#   ./hub.sh eval-extract --data <DB の置き場か news.sqlite3（読み取り専用で開く）> --gold <正解の置き場> --out <md> [--json <json>] [--check-gold] [--replies <raw の json>...]
#                           物・関係・主張の抽出の質の物差し（正解データと突き合わせ。物・関係の P・R・F1・種類・誤りの分類・記事数別・確かさの閾値ごとの表）。LLM は呼ばない・外へ通信しない。結果は公開しない。--replies は保存した LLM の返事（raw-*.json・full-*.json）を本番と同じ検査・後処理に通して採点する（前後・開発用/確認用）
#   ./hub.sh map-layout     知識の地図の配置（ForceAtlas2）と重要度を今すぐ計算して保存する（夜の仕事と同じ。NOESIS_DATA の DB に書く）
#   ./hub.sh map-bench [--sizes 1500,3000,...] [--no-browser] [--browser chromium|firefox|webkit] [--real 実データの写し] [--out 置き場]
#                           地図の点・線の上限の実測（サーバーの時間・応答の大きさ・メモリ・画面の描画と操作のフレーム）。結果は JSON と Markdown。本物のデータには触れない
#   ./hub.sh route-map     情報の伝達ルートの地図 docs/ROUTE-MAP.md を backend/noesis/route_map.py から作り直す（手で編集しない。--check で古さの検査）
#   ./hub.sh feature-map   機能の地図 docs/FEATURE-MAP.md を feature_map.py とコードから作り直す（手で編集しない。--check でずれの検査）
#   ./hub.sh route-verify  ルートマップの妥当性検証（地図がコードの実際と合っているか・関所を通らない道が無いか。既知の不合格は route_verify.KNOWN_GAPS。新しい不合格で終了コード 1）
#   ./hub.sh git-setup     生成物の docs（ROUTE-MAP・FEATURE-MAP）のぶつかりを自動で解く git の合流の設定（merge driver regen）を登録する（clone ごとに 1 回。worktree とは共有）
#   ./hub.sh check         関門（route-verify → route-map --check → feature-map --check → 試験）。どれか 1 つでも落ちたら終了コード 1。--fast は試験を飛ばす
#   ./hub.sh <cli のコマンド>  python -m noesis.cli へそのまま渡す
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$ROOT/.venv"
PY="$VENV/bin/python"

need_venv() {
  [ -x "$PY" ] || { echo "先に ./hub.sh setup を実行してください" >&2; exit 1; }
}

cmd="${1:-help}"
shift || true
case "$cmd" in
  setup)
    python3.12 -m venv "$VENV" 2>/dev/null || python3 -m venv "$VENV"
    "$PY" -m pip install --quiet --upgrade pip
    "$PY" -m pip install --quiet -e "$ROOT/backend[dev]"
    echo "準備ができました: $VENV"
    ;;
  test)
    need_venv
    cd "$ROOT/backend"
    exec "$PY" -m pytest "$@"
    ;;
  build)
    command -v npm >/dev/null || { echo "npm が要ります（Node.js 22）" >&2; exit 1; }
    cd "$ROOT/frontend"
    npm ci --no-audit --no-fund
    exec npm run build
    ;;
  tests)
    # 試験の管理（囲い・時間の上限・結果の台帳）。ControlDeck の tools/testharness を呼ぶだけ（道具は写さない）。
    # 道具の場所は TESTHARNESS_TOOL（既定: 常駐の ControlDeck の checkout）。例: ./hub.sh tests run --suite backend
    TOOL="${TESTHARNESS_TOOL:-/data1tb/ControlDeck/app-strata/tools/testharness}"
    [ -d "$TOOL" ] || { echo "試験の道具が見つかりません: $TOOL（TESTHARNESS_TOOL で指定）" >&2; exit 1; }
    cd "$ROOT"
    need_venv
    exec "$PY" "$TOOL" --config "$ROOT/testharness.toml" "$@"
    ;;
  qpkg)
    need_venv
    exec "$ROOT/packaging/qpkg/build.sh"
    ;;
  icons)
    cd "$ROOT/frontend"
    [ -d node_modules ] || npm ci --no-audit --no-fund
    exec node scripts/make-icons.mjs
    ;;
  e2e)
    need_venv
    command -v npm >/dev/null || { echo "npm が要ります（Node.js 22）" >&2; exit 1; }
    if [ -n "${NOESIS_E2E_NO_INSTALL:-}" ]; then
      # 試験の台帳（tests run）から流すとき: npm ci をしない（常駐の node_modules を空にしないため）。
      # 先に frontend/node_modules を cp -a の写しで用意しておく（symlink で借りない）
      [ -d "$ROOT/frontend/node_modules" ] || { echo "frontend/node_modules がありません（NOESIS_E2E_NO_INSTALL）。cp -a で写してください" >&2; exit 1; }
      (cd "$ROOT/frontend" && npm run build)
    else
      "$0" build
    fi
    cd "$ROOT/frontend"
    npx tsc -p tsconfig.e2e.json
    E2E_PORT="${NOESIS_E2E_PORT:-18787}"
    E2E_TMP="$(mktemp -d "${TMPDIR:-/tmp}/noesis-e2e-XXXXXX")"
    [ -n "$E2E_TMP" ] && [ -d "$E2E_TMP" ] || { echo "一時の置き場を作れませんでした" >&2; exit 1; }
    SERVER_PID=""
    cleanup() {
      if [ -n "$SERVER_PID" ]; then
        kill "$SERVER_PID" 2>/dev/null || true
        for _ in $(seq 1 20); do kill -0 "$SERVER_PID" 2>/dev/null || break; sleep 0.25; done
        kill -9 "$SERVER_PID" 2>/dev/null || true      # 止まらなければ強制（次の実行のポートを塞がない）
      fi
      rm -rf -- "${E2E_TMP:?}"
    }
    trap cleanup EXIT
    trap 'exit 130' INT TERM HUP PIPE      # 途中で切られても、起こしたバックエンドと一時の置き場を残さない
    if curl -fsS "http://127.0.0.1:$E2E_PORT/api/v1/health" >/dev/null 2>&1; then
      echo "ポート $E2E_PORT はすでに使われています（NOESIS_E2E_PORT で変えられます）" >&2
      exit 1
    fi
    # 本番とは別の置き場・別のポートで起こす（外への取得の見張りは動かさない）
    export NOESIS_DATA="$E2E_TMP/data" NOESIS_AUTO=0 NOESIS_HOST=127.0.0.1 NOESIS_PORT="$E2E_PORT"
    (cd "$ROOT/backend" && "$PY" "$ROOT/frontend/e2e/seed_backend.py")
    cd "$ROOT/backend"
    "$PY" -m noesis.cli run >"$E2E_TMP/server.log" 2>&1 &
    SERVER_PID=$!
    cd "$ROOT/frontend"
    for _ in $(seq 1 60); do
      curl -fsS "http://127.0.0.1:$E2E_PORT/api/v1/health" >/dev/null 2>&1 && break
      sleep 0.5
    done
    curl -fsS "http://127.0.0.1:$E2E_PORT/api/v1/health" >/dev/null || { echo "試験用のバックエンドが起きませんでした" >&2; cat "$E2E_TMP/server.log" >&2; exit 1; }
    set +e
    NOESIS_E2E_URL="http://127.0.0.1:$E2E_PORT" npx playwright test "$@"
    status=$?
    set -e
    exit $status
    ;;
  release)
    need_venv
    VER="${1:-}"; shift || true
    [ -n "$VER" ] || { echo "使い方: ./hub.sh release <版> [--prerelease] [--notes ファイル] [--dry-run]" >&2; exit 1; }
    echo "$VER" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$' || { echo "版の形が正しくありません（例 0.1.1・0.2.0-rc1）: $VER" >&2; exit 1; }
    PRE=""; NOTES=""; DRY=0
    while [ $# -gt 0 ]; do
      case "$1" in
        --prerelease) PRE="--prerelease"; shift ;;
        --notes) NOTES="${2:-}"; [ -f "$NOTES" ] || { echo "ノートのファイルがありません: $NOTES" >&2; exit 1; }; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        *) echo "知らない引数です: $1" >&2; exit 1 ;;
      esac
    done
    # 1. 版の書き換えの確認（コード・パッケージ・画面の版がそろっていること。QPKG の版は build が __version__ から作る）
    CODE_VER="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/backend/noesis/__init__.py")"
    PROJ_VER="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/backend/pyproject.toml" | head -n 1)"
    WEB_VER="$(sed -n 's/^  "version": "\(.*\)",/\1/p' "$ROOT/frontend/package.json" | head -n 1)"
    for v in "$CODE_VER" "$PROJ_VER" "$WEB_VER"; do
      [ "$v" = "$VER" ] || { echo "版が合いません: 指定 $VER・__init__.py $CODE_VER・pyproject.toml $PROJ_VER・package.json $WEB_VER（先に書き換えてコミットする）" >&2; exit 1; }
    done
    [ -z "$(git -C "$ROOT" status --porcelain)" ] || { echo "コミットされていない変更があります。コミットしてから Release を作ってください" >&2; exit 1; }
    # 2. 試験（不合格なら止まる）→ 3. build → qpkg → 4. 署名
    "$0" test
    "$0" build
    "$0" qpkg
    Q="$ROOT/dist/Noesis_${VER}_x86_64.qpkg"
    [ -f "$Q" ] || { echo ".qpkg ができていません: $Q" >&2; exit 1; }
    "$PY" "$ROOT/packaging/release/sign.py" "$Q"
    # 5. Release（ノートは日本語・更新の方法と戻し方・確かめていないこと）
    ARGS=(release create "v$VER" "$Q" "$Q.sha256" "$Q.manifest.json" "$Q.manifest.sig" -R souten-yd/Noesis --title "Noesis $VER")
    [ -z "$PRE" ] || ARGS+=("$PRE")
    if [ -n "$NOTES" ]; then ARGS+=(--notes-file "$NOTES"); else ARGS+=(--notes "Noesis $VER"); fi
    if [ "$DRY" = 1 ]; then echo "（dry-run）gh ${ARGS[*]}"; exit 0; fi
    command -v gh >/dev/null || { echo "gh が要ります" >&2; exit 1; }
    exec gh "${ARGS[@]}"
    ;;
  eval-retrieval)
    need_venv
    cd "$ROOT/backend"
    exec "$PY" -W ignore -m tools.eval_retrieval "$@"
    ;;
  map-bench)
    need_venv
    cd "$ROOT/backend"
    exec "$PY" -W ignore -m tools.map_bench "$@"
    ;;
  eval-measure)
    need_venv
    cd "$ROOT/backend"
    exec "$PY" -W ignore -m tools.eval_measure "$@"
    ;;
  eval-extract)
    need_venv
    cd "$ROOT/backend"
    exec "$PY" -W ignore -m tools.eval_extract "$@"
    ;;
  run)
    need_venv
    cd "$ROOT/backend"
    exec "$PY" -m noesis.cli run
    ;;
  route-map)
    need_venv
    cd "$ROOT/backend"
    exec "$PY" -W ignore -m noesis.route_map "$@"
    ;;
  feature-map)
    need_venv
    cd "$ROOT/backend"
    exec "$PY" -W ignore -m noesis.feature_map "$@"
    ;;
  route-verify)
    need_venv
    cd "$ROOT/backend"
    exec "$PY" -W ignore -m noesis.route_verify "$@"
    ;;
  git-setup)
    # 3 方向の合流を試し、ぶつかったら自分側（rebase では main 側）を取る。生成物は合流の後に作り直す（hub.sh check が古さを見つける）
    git -C "$ROOT" config merge.regen.name "generated docs: 3-way merge, on conflict keep our side (regenerate afterwards)"
    git -C "$ROOT" config merge.regen.driver 'cp %A %A.keep && { git merge-file -q %A %O %B || cp %A.keep %A; }; rm -f %A.keep; true'
    echo "登録しました: merge.regen.driver（解いた後は ./hub.sh route-map・feature-map で作り直す）"
    ;;
  check)
    # 関門: 1 つでも不合格なら止まる（`| tail && …` のように最後の行だけ見て進めない。終了コードで判断する）
    need_venv
    cd "$ROOT/backend"
    echo "== route-verify"; "$PY" -W ignore -m noesis.route_verify || { echo "不合格: route-verify" >&2; exit 1; }
    echo "== route-map --check"; "$PY" -W ignore -m noesis.route_map --check || { echo "不合格: route-map" >&2; exit 1; }
    echo "== feature-map --check"; "$PY" -W ignore -m noesis.feature_map --check || { echo "不合格: feature-map" >&2; exit 1; }
    if [ "${1:-}" != "--fast" ]; then
      echo "== test"; "$PY" -m pytest -q || { echo "不合格: 試験" >&2; exit 1; }
    fi
    echo "合格"
    ;;
  print-service|install-service|uninstall-service)
    UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    UNIT="$UNIT_DIR/noesis.service"
    unit_text() {
      # 停止の合図（SIGTERM）でバッファを書き切る時間を TimeoutStopSec に取る。ログは journal へ（標準出力は捨てる）
      cat <<UNIT_EOF
[Unit]
Description=Noesis
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$ROOT/backend
ExecStart=$PY -m noesis.cli run
Environment=${NOESIS_DATA:+"NOESIS_DATA=$NOESIS_DATA"}
Environment=MALLOC_ARENA_MAX=${NOESIS_MALLOC_ARENA_MAX:-2}
Environment=MALLOC_TRIM_THRESHOLD_=${NOESIS_MALLOC_TRIM_THRESHOLD:-262144}
Environment=MALLOC_MMAP_THRESHOLD_=${NOESIS_MALLOC_MMAP_THRESHOLD:-262144}
Restart=on-failure
RestartSec=10
KillSignal=SIGTERM
TimeoutStopSec=120
StandardOutput=null
StandardError=journal
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=default.target
UNIT_EOF
    }
    case "$cmd" in
      print-service) unit_text | sed '/^Environment=$/d' ;;
      install-service)
        need_venv
        command -v systemctl >/dev/null || { echo "systemd が見つかりません" >&2; exit 1; }
        [ "$(id -u)" -ne 0 ] || { echo "root では入れません（ふつうの利用者で実行してください）" >&2; exit 1; }
        mkdir -p "$UNIT_DIR"
        unit_text | sed '/^Environment=$/d' > "$UNIT"
        systemctl --user daemon-reload
        systemctl --user enable --now noesis.service
        echo "入れました: $UNIT"
        echo "ログイン前から動かすには: loginctl enable-linger \$USER（あとで利用者が実行）。状態: systemctl --user status noesis.service"
        ;;
      uninstall-service)
        systemctl --user disable --now noesis.service 2>/dev/null || true
        rm -f -- "$UNIT"
        systemctl --user daemon-reload 2>/dev/null || true
        echo "外しました（データの置き場は残しています）"
        ;;
    esac
    ;;
  help|-h|--help)
    sed -n '2,40p' "${BASH_SOURCE[0]}"
    ;;
  *)
    need_venv
    cd "$ROOT/backend"
    exec "$PY" -m noesis.cli "$cmd" "$@"
    ;;
esac
