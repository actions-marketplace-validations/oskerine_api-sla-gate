"""HTTP probing with the standard library."""

from __future__ import annotations

import http.client
import socket
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from .assertions import Response


@dataclass
class Probe:
    """Result of one request: the response and its wall-clock duration."""

    response: Response
    duration_ms: float


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _describe_error(exc: BaseException, timeout_s: float) -> str:
    if isinstance(exc, TimeoutError | socket.timeout):
        return f"timeout after {timeout_s * 1000:.0f} ms"
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, TimeoutError | socket.timeout):
            return f"timeout after {timeout_s * 1000:.0f} ms"
        if isinstance(reason, ssl.SSLError):
            return f"TLS error: {reason.reason or reason}"
        return f"connection error: {reason}"
    if isinstance(exc, http.client.HTTPException):
        return f"HTTP protocol error: {exc}"
    return f"{type(exc).__name__}: {exc}"


def send(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout_ms: float,
) -> Probe:
    """Send one request. Never raises for HTTP or transport errors; they end up in the Probe.

    Redirects are not followed, so the status of the requested URL is what gets checked.
    The duration covers sending the request and reading the whole response body.
    """
    timeout_s = timeout_ms / 1000.0
    request = urllib.request.Request(url, data=body, method=method)
    request.add_header("User-Agent", request.get_header("User-agent") or "api-sla-gate")
    for name, value in headers.items():
        request.add_header(name, value)
    start = time.perf_counter()
    try:
        with _opener.open(request, timeout=timeout_s) as resp:
            data = resp.read()
            elapsed = (time.perf_counter() - start) * 1000.0
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return Probe(Response(resp.status, hdrs, data), elapsed)
    except urllib.error.HTTPError as exc:
        try:
            data = exc.read()
        except Exception:
            data = b""
        elapsed = (time.perf_counter() - start) * 1000.0
        hdrs = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        return Probe(Response(exc.code, hdrs, data), elapsed)
    except Exception as exc:
        elapsed = (time.perf_counter() - start) * 1000.0
        return Probe(Response(None, {}, b"", _describe_error(exc, timeout_s)), elapsed)
