"""ルートマップの妥当性検証（静的＋起動したアプリの経路。外へは通信しない）。`./hub.sh route-verify`。

目的: 地図（route_map.py）が「コードの実際と合っているか」と、「関所を通らない道が無いか」を機械で確かめる（ControlDeck の app/route_verify.py と同じ作り）。
  1. owner の実在（作成中 wip のルートは見ない）と、LLM の用途（llm.PURPOSES）の双方向の一致
  2. 守りの主張の裏付け: guards の各印について、owner のファイル（とそれが import する noesis のモジュール）に実装の目印が見つかること
  3. API: 登録された全ての経路（メソッド・パス）に認証の依存があること。無いものは PUBLIC_ROUTES に理由つきで載せたものだけ。
     API を持つファイルは、地図の api のルートの owner であること
  4. 外への通信の関所: 通信の呼び出し（httpx.Client・AsyncClient・urlopen・requests・aiohttp・socket への接続）は egress.py の中だけ。
     egress の関所（guarded_client・lan_client）を使うファイルは、地図の egress のルートの owner であること
  5. LLM の入口: llm.py の外から llm._post・_post_gateway・_complete_* を呼ばない・"/chat/completions" を持たない。
     llm.complete・llm_task.ask・llm.trial_complete を呼ぶファイルは、地図の llm のルートの owner であること
  6. 外部プロセス: subprocess・os.system・os.popen・asyncio.create_subprocess_* を使うのは proc.py だけ。shell=True はどこでも使わない
  7. 地図の calls（呼ばれる API）が実在する・背景の仕事の表（LOOPS）が main.py の起動と一致する

既知の不合格は KNOWN_GAPS に（理由と直す担当つきで）明示する。黙って許さない: 直ったのに残っている項目も不合格にする。
根拠: 2026-11-30 利用者「関所を通っていない道を直し、検査を入れる」（調査の「関所を通っていない道の候補 8 つ」）。
"""
from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from noesis import route_map

REPO = route_map.REPO
PKG = REPO / "backend" / "noesis"
SELF_FILES = {"route_verify.py", "route_map.py", "feature_map.py", "route_map_api.py"}

# ------------------------------------------------------------ 守りの印 → 実装の目印（owner の本文に探す）
GUARD_MARKERS: dict[str, tuple[str, ...]] = {
    "auth": ("current_user", "read_user", "link_user", "require_admin", "knowledge_writer", "get_current_user", "session_user", "token_user"),
    "admin": ("require_admin",),
    "link_token": ("link_user",),
    "read_token": ("read_user",),
    "same_origin": ("_same_origin",),
    "rate_limit": ("429", "attempts", "too many"),
    "ssrf_guard": ("guarded_client", "guarded_transport", "lan_client", "egress.", "net.get", "net.post", "net.get_json"),
    "lan_only": ("lan_client", "lan_sync_client"),
    "robots": ("robots", "robotparser", "Protego"),
    "budget": ("check_budget", "_reserve", "daily_limit", "daily_items", "MAX_PER_RUN", "MAX_BYTES", "minute_limit", "TRIAL_MAX_CALLS",
               "per_minute", "daily_mb", "max_bytes", "MAX_BYTES", "MAX_NUMBERS", "daily_max"),
    "vault": ("_refuse_vault", "vault_guard", "check_llm_payload", "Scope", "vault"),
    "no_secrets": ("secretbox", "redact", "0o600", "chmod", "sha256", "hash_password", "_hash"),
    "path_check": ("resolve(", "is_relative_to", "parents", "realpath", ".parent"),
    "signature": ("Ed25519", "verify(", "InvalidSignature"),
    "loopback": ("127.0.0.1", "is_loopback", "localhost"),
    "approval": ("enabled", "confirm", "pairing", "require_admin", "rest.active", "allowed_networks"),
}

# ------------------------------------------------------------ 外への通信の関所
NETWORK_CALLS = {"httpx.Client", "httpx.AsyncClient", "httpx.get", "httpx.post", "httpx.request", "httpx.stream", "urllib.request.urlopen", "urlopen",
                 "requests.get", "requests.post", "requests.put", "requests.delete", "requests.request", "requests.Session",
                 "aiohttp.ClientSession", "http.client.HTTPConnection", "http.client.HTTPSConnection", "socket.create_connection"}
# 関所の呼び出し（これを使うファイルは、地図の egress のルートの owner であること）
GUARD_CALLS = {"guarded_client", "guarded_transport", "lan_client", "lan_sync_client", "open_guarded"}
# 関所そのもの（通信の呼び出しの定義の側）
EGRESS_IMPLEMENTERS = {"backend/noesis/egress.py"}
# 関所を使わない通信のうち、理由があって許すもの（キーはファイル）。いまは無い（外へ出うるものは入れず KNOWN_GAPS に書く）
ALLOWED_EGRESS: dict[str, str] = {}

# LLM の入口
LLM_FILE = "backend/noesis/llm.py"
LLM_PRIVATE = {"_post", "_post_gateway", "_complete_once", "_complete_gateway", "_request_gateway"}
LLM_CALLS = {"llm.complete", "llm.analysis_complete", "llm_task.ask", "llm.trial_complete", "llm_task.complete"}

# 外部プロセス
SUBPROCESS_ALLOWED = {"backend/noesis/proc.py"}
SUBPROCESS_CALLS = {"subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_call", "subprocess.check_output", "os.system", "os.popen",
                    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell", "os.execv", "os.execvp"}

# 認証
AUTH_DEPS = {"current_user", "read_user", "link_user", "peer_user", "status_user", "require_admin", "knowledge_writer"}
# 認証の依存が無くてよい API（意図したもの。理由つき）。キーは "METHOD /path"
PUBLIC_ROUTES: dict[str, str] = {
    "GET /api/v1/health": "生きているかだけ（中身を出さない。ロードバランサー・ControlDeck の探索が使う）",
    "GET /api/v1/auth/status": "ログイン画面が、最初の管理者がいるか・ログイン中かを知るため（名前だけ。鍵・設定は返さない）",
    "POST /api/v1/auth/setup": "最初の管理者を作る（一回限りの番号が要る。管理者がいれば断る）",
    "POST /api/v1/auth/login": "ログイン（パスワード。総当たりの制限つき）",
    "POST /api/v1/link/pair": "ControlDeck をつなぐ番号の受け付け（番号は 6 桁・10 分・1 回だけ・間違い 5 回で無効・同じ IP は 10 分に 8 回で 429）",
    "GET /{path:path}": "画面（build した静的ファイル）の配信。/api は 404。置き場の外へは出ない",
}


# 画面を build していない環境（試験・worktree）では登録されない経路（古い指定とは見なさない）
PUBLIC_OPTIONAL = {"GET /{path:path}"}


@dataclass(frozen=True)
class Gap:
    reason: str
    issue: str   # 直す担当の課題
    risk: str    # 危険度（高・中・低）


# 既知の不合格。キーは (ルート id か ファイル, 検査の名前)。直ったら消す（残っていると不合格になる）。
KNOWN_GAPS: dict[tuple[str, str], Gap] = {}


@dataclass
class Finding:
    target: str
    check: str
    ok: bool
    detail: str
    evidence: str = ""
    known: bool = False
    gap: Gap | None = None


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _py_files(root: Path):
    for path in sorted((root / "backend" / "noesis").rglob("*.py")):
        if path.name not in SELF_FILES and "__pycache__" not in path.parts:
            yield path


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


@lru_cache(maxsize=None)
def _nodes(text: str) -> tuple[ast.AST, ...]:
    """構文木の全部の節。同じファイルを検査ごとに解析し直さない（1 回の verify で同じ中身は 1 回。verify の後で捨てる）。"""
    try:
        return tuple(ast.walk(ast.parse(text)))
    except SyntaxError:
        return ()


def find_marker(text: str, markers) -> tuple[str, int] | None:
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        for marker in markers:
            if marker in line:
                return marker, number
    return None


def _imported_files(text: str, root: Path) -> list[Path]:
    """owner のファイルが import する noesis のモジュールのファイル（1 段）。"""
    names: set[str] = set()
    for node in _nodes(text):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 and node.module.startswith("noesis"):
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            names.update(a.name for a in node.names if a.name.startswith("noesis"))
    files: list[Path] = []
    for name in sorted(names):
        base = root / "backend" / Path(*name.split("."))
        for candidate in (base.with_suffix(".py"), base / "__init__.py"):
            if candidate.is_file():
                files.append(candidate)
    return files


def _calls(path: Path):
    for node in _nodes(_read(path)):
        if isinstance(node, ast.Call):
            yield node


# ------------------------------------------------------------ 検査
def active(routes):
    return [r for r in routes if r.status == "active"]


def check_owners(routes, root: Path) -> list[Finding]:
    out: list[Finding] = []
    for route in routes:
        if route.status == "wip":
            out.append(Finding(route.id, "wip_route", True, "作成中のルート（owner・守りの検査の対象外。マージしたら active にする）"))
            continue
        for path in route.owner:
            ok = (root / path).is_file()
            out.append(Finding(route.id, "owner_exists", ok, f"owner: {path}" + ("" if ok else "（ファイルがありません）"), path if ok else ""))
    return out


def actual_purposes() -> set[str]:
    from noesis import llm

    return set(llm.PURPOSES)


def check_purposes(routes, real: set[str]) -> list[Finding]:
    mapped = {name: r.id for r in active(routes) for name in r.purposes}
    out = [Finding(rid, "llm_purpose_exists", name in real, name + ("" if name in real else "（コードに無い＝消えた用途が地図に残っている）")) for name, rid in sorted(mapped.items())]
    out += [Finding("(地図)", "llm_purpose_on_map", False, f"{name}（コードにあるが地図に無い）") for name in sorted(real - set(mapped))]
    return out


def check_guards(routes, root: Path) -> list[Finding]:
    out: list[Finding] = []
    for route in active(routes):
        texts: list[tuple[str, str]] = []
        for path in route.owner:
            text = _read(root / path)
            if not text:
                continue
            texts.append((path, text))
            texts += [(_rel(extra, root), _read(extra)) for extra in _imported_files(text, root)]
        for guard in route.guards:
            markers = GUARD_MARKERS.get(guard, ())
            hit = None
            for path, text in texts:
                found = find_marker(text, markers)
                if found:
                    hit = (path, *found)
                    break
            if hit:
                where = "" if hit[0] in route.owner else "（owner の import）"
                out.append(Finding(route.id, f"guard:{guard}", True, f"目印 {hit[1]}{where}", f"{hit[0]}:{hit[2]}"))
            else:
                out.append(Finding(route.id, f"guard:{guard}", False, f"主張が裏付けられない（owner とその import に {' / '.join(markers)} が無い）"))
    return out


def unguarded(routes) -> list[str]:
    return [route.id for route in routes if not route.guards]


# ---- API
def collect_api(app=None) -> list[dict]:
    """起動したアプリ（渡さなければ新しく作る）に登録された全ての経路。{method, path, file, deps}。deps は認証の依存の名前の集合。"""
    import inspect

    if app is None:
        from noesis.main import create_app

        app = create_app()
    rows: list[dict] = []

    def deps_of(dependant, acc: set[str]) -> set[str]:
        for sub in dependant.dependencies:
            acc.add(getattr(sub.call, "__name__", str(sub.call)))
            deps_of(sub, acc)
        return acc

    def walk(routes, prefix: str, extra: set[str]) -> None:
        for route in routes:
            if hasattr(route, "original_router"):
                ctx = route.include_context
                inner = extra | {getattr(d.dependency, "__name__", "?") for d in ctx.dependencies} \
                    | {getattr(d.dependency, "__name__", "?") for d in route.original_router.dependencies}
                walk(route.original_router.routes, prefix + (ctx.prefix or ""), inner)
            elif hasattr(route, "dependant"):
                try:
                    rel = Path(inspect.getsourcefile(route.endpoint) or "").resolve().relative_to(REPO).as_posix()
                except (ValueError, TypeError):
                    continue
                for method in sorted(route.methods or ()):
                    if method != "HEAD":
                        rows.append({"method": method, "path": prefix + route.path, "file": rel, "deps": deps_of(route.dependant, set()) | extra})
            elif hasattr(route, "routes"):
                walk(route.routes, prefix, extra)

    walk(app.routes, "", set())
    return rows


def check_api(routes, api: list[dict], public: dict[str, str] | None = None) -> list[Finding]:
    public = PUBLIC_ROUTES if public is None else public
    out: list[Finding] = []
    seen_public: set[str] = set()
    for row in api:
        key = f"{row['method']} {row['path']}"
        if AUTH_DEPS & set(row["deps"]):
            out.append(Finding(key, "api_auth", True, "認証の依存: " + "・".join(sorted(AUTH_DEPS & set(row["deps"])))))
        elif key in public:
            seen_public.add(key)
            if key in PUBLIC_OPTIONAL:
                continue      # 画面の配信は build があるときだけ登録される。数えると地図の件数が環境で 5↔6 と揺れた（2026-12-02）ので、検査の件数に入れない
            out.append(Finding(key, "api_auth_public", True, f"認証なしを許した: {public[key]}"))
        else:
            out.append(Finding(key, "api_auth", False, f"認証の依存が無い（意図した公開なら PUBLIC_ROUTES に理由つきで載せる）。実装 {row['file']}", row["file"]))
    for key in sorted(set(public) - seen_public - PUBLIC_OPTIONAL):
        out.append(Finding(key, "api_public_stale", False, "PUBLIC_ROUTES にあるが、そのような経路がもうありません（消す）"))
    owners = {p for r in active(routes) if r.channel in ("api", "file") for p in r.owner}
    for file in sorted({row["file"] for row in api}):
        if file not in owners:
            out.append(Finding(file, "api_file_on_map", False, "API を持つファイルが、地図の api・file のルートの owner にありません（ルートを足す）"))
    return out


def check_calls(routes, api: list[dict]) -> list[Finding]:
    """地図が「この道で呼ばれる」と書く API が、実際に登録されていること（消した経路が地図に残らない）。"""
    have = {f"{row['method']} {row['path'].removeprefix('/api/v1')}" for row in api}
    return [Finding(f"{r.id} {call}", "api_call", call in have, "登録された経路" if call in have else "地図に書かれた経路がありません（直すか消す）")
            for r in active(routes) for call in r.calls]


# ---- 背景の仕事
def _started(path: Path) -> dict[str, str]:
    """ファイルが起こしている仕事 {"モジュール.関数": 起こし方}。create_task(x(...))・Thread(target=self.x) を読む。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    here = path.stem
    imported = {a.asname or a.name: node.module.rsplit(".", 1)[-1] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module and node.module != "noesis"
                for a in node.names}
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func).rsplit(".", 1)[-1]
        if name == "create_task" and node.args and isinstance(node.args[0], ast.Call):
            target = _dotted(node.args[0].func)
        elif name == "Thread":
            target = next((_dotted(k.value) for k in node.keywords if k.arg == "target"), "")
        else:
            continue
        if not target:
            continue
        head, _, tail = target.rpartition(".")
        module = here if head in ("", "self") else head.rsplit(".", 1)[-1]
        out[f"{imported.get(target, module)}.{tail}"] = name
    return out


def check_loops(root: Path = REPO, loops=None) -> list[Finding]:
    """背景の仕事の表（route_map.LOOPS）と、起こす側のコードの突き合わせ: main.py が起こすのに表に無いもの・表にあるのに起こしていない／関数が無いもの。"""
    loops = route_map.LOOPS if loops is None else loops
    pkg = root / "backend" / "noesis"
    cache: dict[str, dict[str, str]] = {}

    def started(rel: str) -> dict[str, str]:
        if rel not in cache:
            cache[rel] = _started(pkg / rel) if (pkg / rel).is_file() else {}
        return cache[rel]

    out: list[Finding] = []
    for loop in loops:
        module, _, func = loop.func.partition(".")
        src = pkg / f"{module}.py"
        defined = src.is_file() and any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func for n in ast.walk(ast.parse(src.read_text(encoding="utf-8"))))
        ok = defined and loop.func in started(loop.started)
        out.append(Finding(loop.func, "loop", ok, f"{loop.started} が起こす" if ok else f"{'関数がありません' if not defined else loop.started + ' が起こしていません'}（route_map.LOOPS を直す）"))
    listed = {loop.func for loop in loops}
    out += [Finding(name, "loop_on_map", False, "main.py が起こす背景の仕事が route_map.LOOPS にありません") for name in sorted(set(started("main.py")) - listed)]
    return out


# ---- 外への通信
def network_calls(path: Path) -> list[tuple[int, str]]:
    return [(node.lineno, _dotted(node.func)) for node in _calls(path)
            if _dotted(node.func) in NETWORK_CALLS or _dotted(node.func).endswith(".urlopen")]


def check_egress(routes, root: Path, *, allowed: dict[str, str] | None = None) -> list[Finding]:
    allowed = ALLOWED_EGRESS if allowed is None else allowed
    egress_owners = {p for r in active(routes) if r.channel == "egress" for p in r.owner}
    out: list[Finding] = []
    for path in _py_files(root):
        rel = _rel(path, root)
        if rel in EGRESS_IMPLEMENTERS:
            continue
        raw = network_calls(path)
        if raw:
            line, name = raw[0]
            if rel in allowed:
                out.append(Finding(rel, "egress_raw_allowed", True, f"許可: {allowed[rel]}", f"{rel}:{line}"))
            else:
                out.append(Finding(rel, "egress_raw_call", False, f"{name} を直に呼んでいる（外へ出る通信は egress の関所 guarded_client・lan_client を通す）", f"{rel}:{line}"))
        used = [(n.lineno, _dotted(n.func)) for n in _calls(path) if _dotted(n.func).split(".")[-1] in GUARD_CALLS]
        if used and rel not in egress_owners:
            out.append(Finding(rel, "guard_user_is_egress_owner", False, "出口の関所を使うが、地図の egress ルートの owner でない（ルートを足す）", f"{rel}:{used[0][0]}"))
        elif used:
            out.append(Finding(rel, "egress_guarded", True, "出口の関所を使う（地図の egress の owner）", f"{rel}:{used[0][0]}"))
    return out


def check_egress_claims(routes) -> list[Finding]:
    return [Finding(r.id, "egress_without_claim", False, "egress だが guards に ssrf_guard も lan_only も無い")
            for r in active(routes) if r.channel == "egress" and not {"ssrf_guard", "lan_only"} & set(r.guards)]


# ---- LLM の入口
def check_llm(routes, root: Path) -> list[Finding]:
    llm_owners = {p for r in active(routes) if r.channel == "llm" for p in r.owner}
    out: list[Finding] = []
    for path in _py_files(root):
        rel = _rel(path, root)
        text = _read(path)
        if rel != LLM_FILE and "/chat/completions" in text:
            line = next(i for i, ln in enumerate(text.splitlines(), 1) if "/chat/completions" in ln)
            out.append(Finding(rel, "llm_endpoint_outside_llm", False, "llm.py の外に chat completions の宛先がある（LLM の入口は llm.py の 1 つ）", f"{rel}:{line}"))
        if rel == LLM_FILE:
            continue
        callers: list[int] = []
        for node in _calls(path):
            name = _dotted(node.func)
            parts = name.split(".")
            if len(parts) >= 2 and parts[-2] == "llm" and parts[-1] in LLM_PRIVATE:
                out.append(Finding(rel, "llm_private_call", False, f"{name} を直に呼んでいる（予算・金庫の検査を通る llm.complete か llm.trial_complete を使う）", f"{rel}:{node.lineno}"))
            if name in LLM_CALLS:
                callers.append(node.lineno)
        if callers and rel != "backend/noesis/llm_task.py":
            if rel in llm_owners:
                out.append(Finding(rel, "llm_caller_on_map", True, "LLM を呼ぶ（地図の llm ルートの owner）", f"{rel}:{callers[0]}"))
            else:
                out.append(Finding(rel, "llm_caller_on_map", False, "LLM を呼ぶが、地図の llm ルートの owner でない（ルートか owner に足す）", f"{rel}:{callers[0]}"))
    return out


# ---- 外部プロセス
def check_subprocess(routes, root: Path) -> list[Finding]:
    sub_owners = {p for r in active(routes) if r.channel == "subprocess" for p in r.owner}
    out: list[Finding] = []
    for path in _py_files(root):
        rel = _rel(path, root)
        for node in _calls(path):
            name = _dotted(node.func)
            shell = any(k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords)
            if shell:
                out.append(Finding(rel, "subprocess_shell_true", False, "shell=True は使わない（配列で渡す）", f"{rel}:{node.lineno}"))
            if name in SUBPROCESS_CALLS:
                if rel in SUBPROCESS_ALLOWED and rel in sub_owners:
                    out.append(Finding(rel, "subprocess_in_proc", True, "許した命令だけを起こす入口（proc.py）", f"{rel}:{node.lineno}"))
                else:
                    out.append(Finding(rel, "subprocess_outside_proc", False, f"{name}: 外部プロセスを起こすのは proc.py だけ（許した命令の関数へ寄せる）", f"{rel}:{node.lineno}"))
                break
    return out


def _apply_known(findings: list[Finding], known: dict[tuple[str, str], Gap]) -> list[Finding]:
    seen: set[tuple[str, str]] = set()
    for f in findings:
        key = (f.target, f.check)
        if not f.ok and key in known:
            f.known, f.gap = True, known[key]
            seen.add(key)
    for key in known:
        if key not in seen:
            findings.append(Finding(key[0], key[1], False, "KNOWN_GAPS に残っているが、もう不合格ではありません（直ったので KNOWN_GAPS から消してください）"))
    return findings


def verify(routes=None, root: Path = REPO, *, api=None, purposes=None, known=None, allowed=None, public=None) -> list[Finding]:
    routes = route_map.ROUTES if routes is None else routes
    findings = check_owners(routes, root)
    findings += check_purposes(routes, actual_purposes() if purposes is None else purposes)
    findings += check_guards(routes, root)
    api = collect_api() if api is None else api
    findings += check_api(routes, api, public)
    findings += check_calls(routes, api)
    findings += check_loops(root)
    findings += check_egress(routes, root, allowed=allowed)
    findings += check_egress_claims(routes)
    findings += check_llm(routes, root)
    findings += check_subprocess(routes, root)
    _nodes.cache_clear()
    return _apply_known(findings, KNOWN_GAPS if known is None else known)


def failures(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if not f.ok and not f.known]


def summary(findings: list[Finding], routes=None) -> dict:
    routes = route_map.ROUTES if routes is None else routes
    kinds: dict[str, list[int]] = {}
    for f in findings:
        row = kinds.setdefault(f.check.split(":")[0], [0, 0, 0])
        row[0 if f.ok else (1 if f.known else 2)] += 1
    return {"kinds": kinds, "unguarded": unguarded(routes),
            "known": sorted((f.target, f.check, f.gap.risk, f.gap.reason) for f in findings if f.known and f.gap)}


def render_summary(findings: list[Finding], routes=None) -> list[str]:
    """docs/ROUTE-MAP.md の先頭に出す要約（行の番号など動きやすいものは入れない）。"""
    data = summary(findings, routes)
    total = len(findings)
    bad = sum(v[2] for v in data["kinds"].values())
    known = sum(v[1] for v in data["kinds"].values())
    lines = ["## 検証の結果（`./hub.sh route-verify`）", "",
             f"- 検査 {total} 件: 合格 {total - bad - known}・既知の不合格 {known}・新しい不合格 {bad}",
             "- 守りなしのルート: " + (", ".join(f"`{i}`" for i in data["unguarded"]) or "なし"),
             "", "| 検査 | 合格 | 既知の不合格 | 新しい不合格 |", "|---|---|---|---|"]
    lines += [f"| `{name}` | {v[0]} | {v[1]} | {v[2]} |" for name, v in sorted(data["kinds"].items())]
    if data["known"]:
        lines += ["", "既知の不合格（`route_verify.KNOWN_GAPS`。直ったら消す）:", ""]
        lines += [f"- `{t}` {c}（危険度 {r}）: {why}" for t, c, r, why in data["known"]]
    return lines + [""]


def render_table(findings: list[Finding]) -> str:
    rows = ["| ルート/ファイル | 検査 | 合否 | 根拠 |", "|---|---|---|---|"]
    for f in findings:
        mark = "合格" if f.ok else ("既知の不合格" if f.known else "不合格")
        rows.append(f"| {f.target} | {f.check} | {mark} | {f.evidence or '-'} {f.detail} |")
    return "\n".join(rows)


def main(argv: list[str]) -> int:
    problems = route_map.validate()
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    findings = verify()
    shown = findings if "--all" in argv else [f for f in findings if not f.ok]
    print(render_table(shown) if shown else "（不合格なし）")
    print("")
    print("守りなしのルート（不合格にはしない）: " + (", ".join(unguarded(route_map.ROUTES)) or "なし"))
    fails = failures(findings)
    known = [f for f in findings if f.known]
    for f in known:
        print(f"既知 [{f.gap.risk}] {f.target} {f.check}: {f.gap.reason}（担当: {f.gap.issue}）")
    print(f"検査 {len(findings)} 件 / 既知の不合格 {len(known)} 件 / 新しい不合格 {len(fails)} 件")
    print("合格" if not fails else "不合格")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
