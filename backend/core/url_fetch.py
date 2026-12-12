"""Safe outbound fetching of user-supplied URLs.

`POST /document/url` lets anyone (guests included) make the server fetch a URL.
Without guards that is a server-side request forgery (SSRF) hole: the server
would happily fetch `http://localhost:…`, the Docker network
(`http://backend:9099/…`) or a cloud metadata endpoint (`169.254.169.254`) and
hand the response back through the document panel. It is also a memory/cost
hole: an unbounded response is read fully into RAM and then embedded.

`fetch_public_url` closes both:

* only `http`/`https` on the default ports (80/443), no `user:pass@` URLs;
* the hostname is resolved once and EVERY returned address must be public
  (globally routable) — loopback, private, link-local, CGNAT, multicast,
  reserved and IPv4-mapped/NAT64 forms of those are refused;
* the connection is pinned to the address that was checked (the request goes
  to the IP, with the original Host header and TLS SNI/certificate hostname),
  so a DNS answer cannot change between the check and the connect
  (DNS rebinding);
* redirects are followed manually, re-validating every hop;
* the body is streamed and aborted as soon as it exceeds `max_bytes`;
* proxy environment variables are ignored, so the check cannot be bypassed by
  an HTTP(S)_PROXY that would resolve the name itself.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass

import httpx

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_PORTS = {80, 443}
MAX_REDIRECTS = 5
USER_AGENT = "Talktofile/1.0 (+https://talktofile.ai)"


class UnsafeURLError(ValueError):
    """The URL points somewhere the server must not fetch (private/internal address, bad scheme…)."""


class ResponseTooLargeError(ValueError):
    """The response body exceeded the configured byte limit."""


class FetchError(ValueError):
    """The URL could not be fetched (network error, timeout, too many redirects)."""


@dataclass
class FetchResult:
    url: str
    status_code: int
    content_type: str
    text: str


def is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True only for globally routable unicast addresses."""
    if isinstance(ip, ipaddress.IPv6Address):
        # ::ffff:127.0.0.1 and friends — judge the embedded IPv4 address.
        if ip.ipv4_mapped is not None:
            return is_public_ip(ip.ipv4_mapped)
        # NAT64 (64:ff9b::/96) can translate to internal IPv4 targets.
        if ip in ipaddress.ip_network("64:ff9b::/96"):
            return is_public_ip(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return ip.is_global and not ip.is_multicast


async def _resolve(host: str, port: int) -> list[str]:
    """Resolve a hostname to its IP addresses (async, via the event loop's resolver)."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise FetchError("Could not resolve that address.") from exc
    # Preserve resolver order, drop duplicates.
    return list(dict.fromkeys(info[4][0] for info in infos))


async def validate_url(url: str) -> tuple[httpx.URL, str]:
    """Validate a URL and resolve it to a single, checked public IP.

    Returns (parsed_url, ip_to_connect_to). Raises UnsafeURLError if the URL
    must not be fetched.
    """
    try:
        parsed = httpx.URL(url)
    except Exception as exc:  # httpx.InvalidURL and friends
        raise UnsafeURLError("That doesn't look like a valid web address.") from exc

    if parsed.scheme not in ALLOWED_SCHEMES:
        raise UnsafeURLError("Only http:// and https:// links are supported.")
    if parsed.userinfo:
        raise UnsafeURLError("Links containing a username or password are not supported.")
    host = parsed.host
    if not host:
        raise UnsafeURLError("That doesn't look like a valid web address.")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise UnsafeURLError("Only links on the standard web ports (80 and 443) are supported.")

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        addresses = [str(literal)]
    else:
        addresses = await _resolve(host, port)
        if not addresses:
            raise FetchError("Could not resolve that address.")

    # Every address must be public: a name that resolves to a mix of public and
    # private addresses is refused rather than "picking the safe one".
    for addr in addresses:
        if not is_public_ip(ipaddress.ip_address(addr.split("%", 1)[0])):
            raise UnsafeURLError("That link points to a private or internal address and can't be fetched.")
    return parsed, addresses[0]


async def fetch_public_url(
    url: str,
    *,
    max_bytes: int,
    timeout: float = 20.0,
    max_redirects: int = MAX_REDIRECTS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchResult:
    """GET a user-supplied URL safely. See the module docstring for the guarantees."""
    current = url
    async with httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,  # never route through env proxies (they'd resolve the name themselves)
        timeout=timeout,
        transport=transport,
    ) as client:
        for _ in range(max_redirects + 1):
            parsed, ip = await validate_url(current)
            host = parsed.host
            default_port = 443 if parsed.scheme == "https" else 80
            netloc_host = f"[{host}]" if ":" in host else host
            host_header = netloc_host if parsed.port in (None, default_port) else f"{netloc_host}:{parsed.port}"

            pinned = parsed.copy_with(host=ip)
            extensions = {"sni_hostname": host} if parsed.scheme == "https" else {}
            request = client.build_request(
                "GET",
                pinned,
                headers={"Host": host_header, "User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9,*/*;q=0.1"},
                extensions=extensions,
            )
            try:
                response = await client.send(request, stream=True)
            except httpx.TimeoutException as exc:
                raise FetchError("That page took too long to respond.") from exc
            except httpx.RequestError as exc:
                raise FetchError("Could not reach that URL. Check the address and try again.") from exc

            try:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise FetchError("The page redirected without a destination.")
                    # Resolve relative redirects against the ORIGINAL (hostname) URL.
                    current = str(parsed.join(location))
                    continue

                declared = response.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise ResponseTooLargeError(_too_large_message(max_bytes))

                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise ResponseTooLargeError(_too_large_message(max_bytes))
            except httpx.TimeoutException as exc:
                raise FetchError("That page took too long to respond.") from exc
            except httpx.RequestError as exc:
                raise FetchError("Could not reach that URL. Check the address and try again.") from exc
            finally:
                await response.aclose()

            # aiter_bytes() already decoded Content-Encoding (e.g. gzip).
            # Keep only Content-Type for charset handling, or httpx would try
            # to decompress the already-decoded body a second time.
            decoded = httpx.Response(
                response.status_code,
                headers={"content-type": response.headers.get("content-type", "")},
                content=bytes(body),
            )
            return FetchResult(
                url=str(parsed),
                status_code=response.status_code,
                content_type=response.headers.get("content-type", ""),
                text=decoded.text,
            )

    raise FetchError("That link redirected too many times.")


def _too_large_message(max_bytes: int) -> str:
    mb = max_bytes / (1024 * 1024)
    return f"That page is larger than the {mb:g}MB limit. Try a smaller page, or save it and upload the file."
