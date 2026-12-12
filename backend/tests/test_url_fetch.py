"""SSRF and size guards for user-supplied URLs (core/url_fetch.py).

No real network: DNS is stubbed and HTTP goes through httpx.MockTransport.
"""

import asyncio
import gzip
import ipaddress
import sys
import zlib
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import url_fetch
from core.url_fetch import (
    FetchError, ResponseTooLargeError, UnsafeURLError, fetch_public_url, is_public_ip, validate_url,
)

PUBLIC_IP = "93.184.216.34"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def dns(monkeypatch):
    """Map hostnames to fixed answers; unknown names fail to resolve."""
    table = {"example.com": [PUBLIC_IP], "other.example": ["151.101.1.69"]}

    async def fake_resolve(host, port):
        if host not in table:
            raise FetchError("Could not resolve that address.")
        return table[host]

    monkeypatch.setattr(url_fetch, "_resolve", fake_resolve)
    return table


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "10.0.0.5", "172.16.3.4", "192.168.1.1", "169.254.169.254", "100.64.0.1",
    "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1",
    "::ffff:10.0.0.1", "64:ff9b::7f00:1", "198.18.0.1",
])
def test_internal_addresses_are_not_public(ip):
    assert not is_public_ip(ipaddress.ip_address(ip))


@pytest.mark.parametrize("ip", ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.8.8"])
def test_public_addresses_are_public(ip):
    assert is_public_ip(ipaddress.ip_address(ip))


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/admin", "http://169.254.169.254/latest/meta-data/",
    "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://10.1.2.3/", "http://0.0.0.0/",
    "http://2130706433/",  # 127.0.0.1 as a decimal integer
])
def test_internal_targets_are_refused(url, monkeypatch):
    async def fake_resolve(host, port):
        return {"localhost": ["127.0.0.1"], "2130706433": ["127.0.0.1"]}.get(host, [PUBLIC_IP])
    monkeypatch.setattr(url_fetch, "_resolve", fake_resolve)
    with pytest.raises(UnsafeURLError):
        run(validate_url(url))


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/", "gopher://example.com/", "http://user:pw@example.com/",
    "http://example.com:8080/", "https://example.com:9099/", "http://", "not a url",
])
def test_bad_schemes_ports_and_credentials_are_refused(url, dns):
    with pytest.raises(UnsafeURLError):
        run(validate_url(url))


def test_name_with_any_private_answer_is_refused(dns):
    dns["mixed.example"] = [PUBLIC_IP, "10.0.0.7"]
    with pytest.raises(UnsafeURLError):
        run(validate_url("https://mixed.example/"))


def test_public_name_resolves_to_checked_ip(dns):
    parsed, ip = run(validate_url("https://example.com/page"))
    assert parsed.host == "example.com" and ip == PUBLIC_IP


def _transport(handler, seen):
    def wrapped(request: httpx.Request):
        seen.append(request)
        return handler(request)
    return httpx.MockTransport(wrapped)


def test_fetch_connects_to_pinned_ip_with_original_host_and_sni(dns):
    seen = []
    transport = _transport(lambda r: httpx.Response(
        200, headers={"content-type": "text/html; charset=utf-8"}, content="<p>Café</p>".encode()), seen)
    result = run(fetch_public_url("https://example.com/a?b=1", max_bytes=1000, transport=transport))
    req = seen[0]
    assert req.url.host == PUBLIC_IP  # no second DNS lookup at connect time (anti-rebinding)
    assert req.headers["host"] == "example.com"
    assert req.extensions["sni_hostname"] == "example.com"  # TLS cert is still checked for the name
    assert req.url.path == "/a" and req.url.query == b"b=1"
    assert result.text == "<p>Café</p>" and result.url == "https://example.com/a?b=1"


@pytest.mark.parametrize("encoding,compress", [("gzip", gzip.compress), ("deflate", zlib.compress)])
def test_compressed_pages_are_decoded_once_with_the_original_charset(dns, encoding, compress):
    body = "<p>Café</p>".encode("iso-8859-1")
    wire_body = compress(body)

    class CompressedBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield wire_body

    transport = httpx.MockTransport(lambda r: httpx.Response(
        200,
        headers={"content-type": "text/html; charset=iso-8859-1", "content-encoding": encoding},
        stream=CompressedBody(),
    ))
    result = run(fetch_public_url("https://example.com/", max_bytes=1000, transport=transport))
    assert result.text == "<p>Café</p>"


def test_compressed_page_limit_applies_to_the_decoded_body(dns):
    wire_body = gzip.compress(b"x" * 5000)
    assert len(wire_body) < 1000

    class CompressedBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield wire_body

    transport = httpx.MockTransport(lambda r: httpx.Response(
        200,
        headers={"content-type": "text/html", "content-encoding": "gzip", "content-length": str(len(wire_body))},
        stream=CompressedBody(),
    ))
    with pytest.raises(ResponseTooLargeError):
        run(fetch_public_url("https://example.com/", max_bytes=1000, transport=transport))


def test_redirect_to_internal_address_is_refused(dns):
    seen = []
    transport = _transport(lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/latest/"}), seen)
    with pytest.raises(UnsafeURLError):
        run(fetch_public_url("https://example.com/", max_bytes=1000, transport=transport))
    assert len(seen) == 1  # the internal hop was never requested


def test_relative_and_cross_host_redirects_are_revalidated(dns):
    seen = []

    def handler(r):
        if r.headers["host"] == "example.com":
            return httpx.Response(301, headers={"location": "https://other.example/final"})
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"ok")

    result = run(fetch_public_url("https://example.com/start", max_bytes=1000, transport=_transport(handler, seen)))
    assert [r.url.host for r in seen] == [PUBLIC_IP, "151.101.1.69"]
    assert result.text == "ok" and result.url == "https://other.example/final"


def test_redirect_loop_stops(dns):
    transport = _transport(lambda r: httpx.Response(302, headers={"location": "/again"}), [])
    with pytest.raises(FetchError):
        run(fetch_public_url("https://example.com/", max_bytes=1000, transport=transport))


def test_declared_oversize_body_is_refused(dns):
    transport = _transport(lambda r: httpx.Response(
        200, headers={"content-type": "text/html", "content-length": "999999"}, content=b"x"), [])
    with pytest.raises(ResponseTooLargeError):
        run(fetch_public_url("https://example.com/", max_bytes=1000, transport=transport))


def test_streamed_oversize_body_is_aborted(dns):
    class Endless(httpx.AsyncByteStream):
        def __init__(self):
            self.sent = 0

        async def __aiter__(self):
            while True:  # no content-length; would grow forever without the cap
                self.sent += 512
                yield b"y" * 512

    stream = Endless()
    transport = _transport(lambda r: httpx.Response(200, headers={"content-type": "text/html"}, stream=stream), [])
    with pytest.raises(ResponseTooLargeError):
        run(fetch_public_url("https://example.com/", max_bytes=4096, transport=transport))
    assert stream.sent <= 4096 + 512


def test_network_errors_become_fetch_errors(dns):
    def boom(r):
        raise httpx.ConnectError("refused")
    with pytest.raises(FetchError):
        run(fetch_public_url("https://example.com/", max_bytes=1000, transport=_transport(boom, [])))
