"""外部への接続の出口。**名前を解決 → 全アドレスを検査 → 検査した IP にそのまま接続** を 1 か所で行う。

検査の後で HTTP クライアントが別に名前解決すると、DNS rebinding で内部のアドレスへ届く
（CVE-2026-55391 と同型。docs/research-web-collector.md §3）。httpcore のネットワークバックエンドを差し替え、
接続そのものを検査済みの IP に固定する。TLS の SNI と Host は元の名前のまま（httpcore が上の層で付ける）。

ControlDeck の web_collector/egress.py から移した（オフライン調査の判定だけ外した）。
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpcore
import httpx

ALLOWED_PORTS = frozenset({80, 443})
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_BENCHMARK = ipaddress.ip_network("198.18.0.0/15")


class EgressRejected(Exception):
    """安全のため接続しなかった（内部のアドレス・許可されないポート・解決できない名前）。"""


@dataclass(frozen=True)
class Policy:
    ports: frozenset[int] = ALLOWED_PORTS
    # 設定した LAN の機器（ControlDeck のゲートウェイなど）へ行くための方針。任意のポートと、私的・ループバック・CGNAT のアドレスを許す。
    # リンクローカル（クラウドのメタデータ 169.254.169.254 を含む）・マルチキャスト・予約・未指定は、この方針でも通さない。
    private_ok: bool = False
    # 試験だけで使う: 名前 → 返すアドレス（実際の DNS を引かない）と、公開とみなす範囲（ローカルの試験サーバー）
    resolver_override: dict[str, list[str]] = field(default_factory=dict)
    allow_networks: tuple[str, ...] = ()


DEFAULT_POLICY = Policy()
# 設定した LAN のゲートウェイ専用（LLM の呼び出し）。宛先の URL は設定の値だけで、記事の中の URL からは決して呼ばない。
PRIVATE_OK_POLICY = Policy(private_ok=True)


def is_public(address: str) -> bool:
    """公開のアドレスか。内部・ループバック・リンクローカル（クラウドのメタデータ 169.254.169.254 を含む）・CGNAT などは False。"""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped or ip.sixtofour
        if mapped is not None:
            return is_public(str(mapped))
        if ip.teredo:
            return False
    if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
            or ip.is_unspecified or not ip.is_global):
        return False
    if isinstance(ip, ipaddress.IPv4Address) and (ip in _CGNAT or ip in _BENCHMARK):
        return False
    return True


def is_lan_ok(address: str) -> bool:
    """private_ok の方針で通すアドレスか。公開に加えて、私的・ループバック・CGNAT を通す。リンクローカル（メタデータ）・マルチキャスト・予約・未指定は通さない。"""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped or ip.sixtofour
        if mapped is not None:
            return is_lan_ok(str(mapped))
        if ip.teredo:
            return False
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or (ip.is_reserved and not ip.is_private):
        return False
    return True


def _literal_or_override(host: str, policy: Policy) -> list[str] | None:
    if host in policy.resolver_override:
        return list(policy.resolver_override[host])
    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        return None


def _check(host: str, port: int, policy: Policy, addresses: list[str]) -> list[str]:
    """解決した全アドレスの検査（同期・非同期で共通）。1 つでも内部なら拒否。"""
    if not addresses:
        raise EgressRejected(f"名前を解決できません: {host}")
    allowed = [ipaddress.ip_network(n) for n in policy.allow_networks]
    ok = is_lan_ok if policy.private_ok else is_public
    bad = [a for a in addresses if not ok(a) and not any(ipaddress.ip_address(a) in n for n in allowed)]
    if bad:
        raise EgressRejected(f"内部のアドレスへは接続しません（{host} → {bad[0]}）")
    return addresses


# 取得しない取得先（robots.txt が全面的に断る・利用規約が自動の取得を禁じる）。名前 → 理由。サブドメインも同じ。
# 2026-12-04 利用者「Google ニュースは外しておきたい」。news.google.com/robots.txt は User-agent: * に Disallow: /（/rss/search も）。
# 取得の入口（net・probe・gnews・画像）が全部ここを通るので、どの道からも Google ニュースへは行かない。
DENIED_HOSTS: dict[str, str] = {
    "news.google.com": "Google ニュースは取得しません（robots.txt が全面的に断り、利用規約も自動の取得を禁じるため）",
}


def denied_reason(host_or_url: str) -> str:
    """取得しない取得先なら、その理由。違えば空。URL でもホスト名でもよい。"""
    host = (urlsplit(host_or_url).hostname if "://" in host_or_url else host_or_url).strip("[]").lower() if host_or_url else ""
    for name, reason in DENIED_HOSTS.items():
        if host == name or host.endswith("." + name):
            return reason
    return ""


def _denied(host: str, policy: Policy) -> None:
    reason = "" if policy.private_ok else denied_reason(host)
    if reason:
        raise EgressRejected(reason)


def _port_ok(port: int, policy: Policy) -> None:
    if not policy.private_ok and port not in policy.ports:
        raise EgressRejected(f"ポート {port} への接続は許可していません")


async def resolve_public(host: str, port: int, policy: Policy = DEFAULT_POLICY) -> list[str]:
    """名前を解決し、**すべて**が公開のアドレスなら返す。1 つでも内部なら拒否（混ぜて返す DNS への備え）。
    policy.private_ok のときは、私的・ループバックも通す（リンクローカル・メタデータは通さない）。"""
    _port_ok(port, policy)
    host = host.strip("[]")
    _denied(host, policy)
    addresses = _literal_or_override(host, policy)
    if addresses is None:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise EgressRejected(f"名前を解決できません: {host}") from exc
        addresses = list(dict.fromkeys(info[4][0] for info in infos))
    return _check(host, port, policy, addresses)


def resolve_public_sync(host: str, port: int, policy: Policy = DEFAULT_POLICY) -> list[str]:
    """resolve_public の同期版（スレッドで動く処理用）。検査は同じ。"""
    _port_ok(port, policy)
    host = host.strip("[]")
    _denied(host, policy)
    addresses = _literal_or_override(host, policy)
    if addresses is None:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise EgressRejected(f"名前を解決できません: {host}") from exc
        addresses = list(dict.fromkeys(info[4][0] for info in infos))
    return _check(host, port, policy, addresses)


class GuardedBackend(httpcore.AsyncNetworkBackend):
    """httpcore の接続を、検査済みの IP へ固定する。"""

    def __init__(self, policy: Policy = DEFAULT_POLICY) -> None:
        self._inner = httpcore.AnyIOBackend()
        self._policy = policy

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        addresses = await resolve_public(host, int(port), self._policy)
        last: Exception | None = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(address, port, timeout=timeout, local_address=local_address,
                                                     socket_options=socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                last = exc
        raise httpcore.ConnectError(str(last) if last else "接続できません")

    async def connect_unix_socket(self, *args, **kwargs):  # noqa: D401 - 使わせない
        raise EgressRejected("UNIX ソケットへは接続しません")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class GuardedSyncBackend(httpcore.NetworkBackend):
    """同期版: httpcore の接続を、検査済みの IP へ固定する（スレッドで動く処理用）。"""

    def __init__(self, policy: Policy = DEFAULT_POLICY) -> None:
        self._inner = httpcore.SyncBackend()
        self._policy = policy

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        last: Exception | None = None
        for address in resolve_public_sync(host, int(port), self._policy):
            try:
                return self._inner.connect_tcp(address, port, timeout=timeout, local_address=local_address, socket_options=socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as exc:
                last = exc
        raise httpcore.ConnectError(str(last) if last else "接続できません")

    def connect_unix_socket(self, *args, **kwargs):  # noqa: D401 - 使わせない
        raise EgressRejected("UNIX ソケットへは接続しません")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def guarded_transport(policy: Policy = DEFAULT_POLICY) -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport(trust_env=False, retries=0)
    transport._pool = httpcore.AsyncConnectionPool(  # noqa: SLF001 - httpx は network_backend を受け取らない
        ssl_context=httpx.create_ssl_context(trust_env=False), max_connections=10, http1=True, http2=False,
        retries=0, network_backend=GuardedBackend(policy))
    return transport


def guarded_client(*, timeout: float | httpx.Timeout = 30, policy: Policy = DEFAULT_POLICY, headers: dict | None = None) -> httpx.AsyncClient:
    """外部の取得に使うクライアント。リダイレクトは自動で追わない（呼び出し側が各段の URL を検査して追う）。
    環境変数のプロキシは使わない（中継で検査を外されないため）。"""
    return httpx.AsyncClient(transport=guarded_transport(policy), timeout=timeout, follow_redirects=False,
                             trust_env=False, headers=headers or {})


async def open_guarded(host: str, port: int, policy: Policy = DEFAULT_POLICY, timeout: float = 15):
    """ブラウザの中継（CONNECT）用: 検査済みの IP への生の TCP 接続（asyncio のストリーム）。"""
    addresses = await resolve_public(host, port, policy)
    last: Exception | None = None
    for address in addresses:
        try:
            return await asyncio.wait_for(asyncio.open_connection(address, port), timeout)
        except (OSError, asyncio.TimeoutError) as exc:
            last = exc
    raise EgressRejected(f"接続できません: {host}:{port}（{last}）")


def lan_client(*, timeout: float | httpx.Timeout = 30, headers: dict | None = None) -> httpx.AsyncClient:
    """設定した LAN の機器（ControlDeck のゲートウェイ）へ行くクライアント。名前解決 → 検査 → 検査済みの IP へ接続は同じ。
    私的・ループバックは通すが、メタデータ（リンクローカル）は通さない。URL は設定の値だけを渡す（記事の中の URL は使わない）。"""
    return guarded_client(timeout=timeout, policy=PRIVATE_OK_POLICY, headers=headers)


def local_status(url: str, *, timeout: float = 1.5) -> int:
    """この機械（ループバック・自分の LAN のアドレス）の HTTP の状態だけを読む（CLI がハブの生き死にを見る）。公開のアドレス・名前は断る。"""
    import http.client
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    host = (parts.hostname or "").strip("[]")
    try:
        ip = ipaddress.ip_address(host)
        local = ip.is_loopback or (ip.is_private and is_lan_ok(host))
    except ValueError:
        local = host == "localhost"
    if parts.scheme != "http" or not local:
        raise EgressRejected("ループバック・私的なアドレス以外へは接続しません")
    conn = http.client.HTTPConnection(host, parts.port or 80, timeout=timeout)
    try:
        conn.request("GET", parts.path or "/")
        return conn.getresponse().status
    finally:
        conn.close()


def lan_sync_client(*, timeout: float | httpx.Timeout = 30, headers: dict | None = None, base_url: str = "") -> httpx.Client:
    """lan_client の同期版（Noesis 同士のデータリンクなど、スレッドで動く処理用）。設定した LAN の機器へ。検査・接続の固定・リダイレクトを追わない点は同じ。"""
    transport = httpx.HTTPTransport(trust_env=False, retries=0)
    transport._pool = httpcore.ConnectionPool(  # noqa: SLF001 - httpx は network_backend を受け取らない
        ssl_context=httpx.create_ssl_context(trust_env=False), max_connections=10, http1=True, http2=False,
        retries=0, network_backend=GuardedSyncBackend(PRIVATE_OK_POLICY))
    return httpx.Client(transport=transport, timeout=timeout, follow_redirects=False, trust_env=False, headers=headers or {}, base_url=base_url)
