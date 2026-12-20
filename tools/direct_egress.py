#!/usr/bin/env python3
"""direct_egress — a local HTTP/CONNECT proxy that leaves through the physical NIC.

Why this exists: when a TUN-mode VPN client owns the default route with a
broken upstream node, every proxied destination fails at TLS while the
machine's real uplink is fine. This proxy accepts traffic on loopback and
opens its own sockets bound to a real interface (IP_BOUND_IF), resolving
names against a reachable DNS server, so it never touches the tun route.

Usage:
    python3 direct_egress.py --port 8899 --iface en0 --dns 223.5.5.5 &
    export HTTPS_PROXY=http://127.0.0.1:8899 HTTP_PROXY=http://127.0.0.1:8899
"""

from __future__ import annotations

import argparse
import select
import socket
import socketserver
import subprocess
import threading
import time

IP_BOUND_IF = 25

CACHE: dict[str, tuple[str, float]] = {}
CACHE_TTL = 120
CACHE_LOCK = threading.Lock()


def resolve(host: str, dns: str) -> str:
    try:
        socket.inet_aton(host)
        return host
    except OSError:
        pass
    now = time.time()
    with CACHE_LOCK:
        hit = CACHE.get(host)
        if hit and now - hit[1] < CACHE_TTL:
            return hit[0]
    out = subprocess.run(["dig", "+short", "+time=3", "+tries=1", host, f"@{dns}"],
                         capture_output=True, text=True, timeout=8).stdout.split()
    ips = [line for line in out if line.count(".") == 3 and not line.endswith(".")]
    if not ips:
        raise OSError(f"no A record for {host}")
    with CACHE_LOCK:
        CACHE[host] = (ips[0], now)
    return ips[0]


def dial(host: str, port: int, iface_idx: int, dns: str, timeout: float = 10.0) -> socket.socket:
    ip = resolve(host, dns)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.IPPROTO_IP, IP_BOUND_IF, iface_idx)
    sock.settimeout(timeout)
    sock.connect((ip, port))
    sock.settimeout(None)
    return sock


def pump(a: socket.socket, b: socket.socket) -> None:
    socks = [a, b]
    try:
        while True:
            readable, _, errored = select.select(socks, [], socks, 60)
            if errored:
                return
            if not readable:
                return
            for s in readable:
                other = b if s is a else a
                data = s.recv(65536)
                if not data:
                    return
                other.sendall(data)
    finally:
        for s in socks:
            try:
                s.close()
            except OSError:
                pass


class Handler(socketserver.StreamRequestHandler):
    iface_idx = 0
    dns = "223.5.5.5"
    stats: dict[str, int] = {"connect": 0, "http": 0, "fail": 0}

    def handle(self) -> None:
        try:
            self.request.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = self.request.recv(4096)
                if not chunk:
                    return
                head += chunk
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            method, target, _ = (line.split(" ") + ["", ""])[:3]
            if method.upper() == "CONNECT":
                host, _, port = target.rpartition(":")
                self._tunnel(host, int(port or 443))
            else:
                self._forward(head, target)
        except Exception as exc:  # noqa: BLE001 - a proxy must never crash the server
            Handler.stats["fail"] += 1
            try:
                self.wfile.write(f"HTTP/1.1 502 Bad Gateway\r\nX-Direct-Egress: {exc}\r\n"
                                 "Content-Length: 0\r\n\r\n".encode())
            except OSError:
                pass

    def _tunnel(self, host: str, port: int) -> None:
        upstream = dial(host, port, Handler.iface_idx, Handler.dns)
        Handler.stats["connect"] += 1
        self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        self.wfile.flush()
        pump(self.request, upstream)

    def _forward(self, head: bytes, target: str) -> None:
        assert target.startswith("http://"), "only http:// absolute URIs are forwarded"
        rest = target[len("http://"):]
        authority, _, path = rest.partition("/")
        host, _, port = authority.rpartition(":")
        upstream = dial(host, int(port or 80), Handler.iface_idx, Handler.dns)
        Handler.stats["http"] += 1
        lines = head.split(b"\r\n")
        lines[0] = f"{lines[0].split(b' ')[0].decode()} /{path} HTTP/1.1".encode()
        kept = [ln for ln in lines[1:] if ln and not ln.lower().startswith(b"proxy-")]
        upstream.sendall(b"\r\n".join([lines[0]] + kept) + b"\r\n\r\n")
        pump(self.request, upstream)


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--iface", default="en0")
    ap.add_argument("--dns", default="223.5.5.5")
    args = ap.parse_args()

    Handler.iface_idx = socket.if_nametoindex(args.iface)
    Handler.dns = args.dns
    with Server((args.bind, args.port), Handler) as srv:
        print(f"direct egress on {args.bind}:{args.port} via {args.iface} "
              f"(ifindex {Handler.iface_idx}), dns {args.dns}", flush=True)
        srv.serve_forever()


if __name__ == "__main__":
    main()
