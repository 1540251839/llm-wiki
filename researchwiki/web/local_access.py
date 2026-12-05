"""Restricted local Docker publication, not a public authentication system.

The launcher supplies the actual IPv4 default bridge gateway, and disables
Uvicorn proxy header processing. Do not enable this for a reverse proxy,
shared container network, host-network deployment or public listener.
"""
from __future__ import annotations

import ipaddress
import re
from pathlib import Path

from starlette.datastructures import Headers
from starlette.responses import JSONResponse


_PRIVATE = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_LOOPBACK = {"127.0.0.1", "::1"}


def bridge_peer(value):
    address = ipaddress.IPv4Address(value)
    if not any(address in network for network in _PRIVATE):
        raise ValueError("Docker local mode needs a private IPv4 bridge gateway.")
    return str(address)


def default_bridge_peer(path=Path("/proc/net/route")):
    """Use the kernel route, never user-controlled forwarded HTTP headers."""
    gateways = set()
    for line in path.read_text(encoding="ascii").splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 8 and fields[1] == fields[7] == "00000000" and int(fields[3], 16) & 3 == 3:
            address = str(ipaddress.IPv4Address(bytes.fromhex(fields[2])[::-1]))
            gateways.add(bridge_peer(address))
    if len(gateways) != 1:
        raise ValueError("Docker local mode requires one private IPv4 default gateway.")
    return gateways.pop()


def local_peer(client, gateway=None):
    return client in _LOOPBACK or bool(gateway and client == gateway)


class DockerLocalAccess:
    """Accept only loopback or the specific bridge peer and a localhost Host."""

    def __init__(self, app, gateway):
        self.app = app
        self.gateway = bridge_peer(gateway)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        client = (scope.get("client") or ("", 0))[0]
        host = headers.get("host", "")
        same_host = (len(headers.getlist("host")) == 1
                     and re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", host, re.I))
        if not local_peer(client, self.gateway) or not same_host:
            response = JSONResponse({"detail": "Docker workbench accepts only local published access."}, status_code=403)
            return await response(scope, receive, send)
        if scope.get("method") not in {"GET", "HEAD", "OPTIONS"}:
            origin = headers.get("origin")
            if (headers.get("sec-fetch-site", "").lower() == "cross-site"
                    or (origin is not None and origin.lower() != "http://" + host.lower())
                    or len(headers.getlist("origin")) > 1):
                response = JSONResponse({"detail": "Cross-origin workspace changes are forbidden."}, status_code=403)
                return await response(scope, receive, send)
        return await self.app(scope, receive, send)
