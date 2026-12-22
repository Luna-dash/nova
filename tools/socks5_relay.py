"""SOCKS5 stdio relay for OpenSSH ProxyCommand when direct routes stall.

Usage:
    ssh -o "ProxyCommand=python C:/projects/nova/tools/socks5_relay.py %h %p" <host>
    ssh -o "ProxyCommand=python C:/projects/nova/tools/socks5_relay.py --proxy 127.0.0.1:10808 %h %p" <host>

Combines TCP_NODELAY + cleared post-handshake socket timeout with full SOCKS5
ATYP reply parsing (IPv4, domain, IPv6) so relayed streams never desync or time
out on idle sessions.
"""
from __future__ import annotations

import argparse
import os
import socket
import struct
import sys
import threading


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        chunk = sock.recv(count - len(chunks))
        if not chunk:
            raise EOFError(f'unexpected EOF after {len(chunks)}/{count} bytes')
        chunks.extend(chunk)
    return bytes(chunks)


def _parse_proxy(value: str) -> tuple[str, int]:
    host, sep, port_text = value.rpartition(':')
    if not sep or not host:
        raise ValueError(f'invalid proxy address: {value!r}')
    if host.startswith('[') and host.endswith(']'):
        host = host[1:-1]
    return host, int(port_text)


def socks5_connect(proxy_host: str, proxy_port: int, dst_host: str, dst_port: int,
                   *, timeout: float = 20.0) -> socket.socket:
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.sendall(b'\x05\x01\x00')
        greeting = _recv_exact(sock, 2)
        if greeting != b'\x05\x00':
            raise OSError(f'SOCKS5 greeting failed: {greeting!r}')

        host_bytes = dst_host.encode('idna')
        if len(host_bytes) > 255:
            raise ValueError('destination host exceeds 255 bytes')
        request = b'\x05\x01\x00\x03' + bytes([len(host_bytes)]) + host_bytes + struct.pack('>H', dst_port)
        sock.sendall(request)

        header = _recv_exact(sock, 4)
        if header[0] != 5 or header[1] != 0:
            raise OSError(f'SOCKS5 connect failed: reply={header!r}')
        atyp = header[3]
        if atyp == 1:
            _recv_exact(sock, 6)  # IPv4 (4) + port (2)
        elif atyp == 3:
            domain_len = _recv_exact(sock, 1)[0]
            _recv_exact(sock, domain_len + 2)
        elif atyp == 4:
            _recv_exact(sock, 18)  # IPv6 (16) + port (2)
        else:
            raise OSError(f'unsupported SOCKS5 ATYP: {atyp}')

        # Clear connect timeout so idle SSH sessions are not dropped.
        sock.settimeout(None)
        return sock
    except BaseException:
        sock.close()
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='SOCKS5 stdio relay for OpenSSH ProxyCommand')
    parser.add_argument('host', help='Target host (%h)')
    parser.add_argument('port', type=int, help='Target port (%p)')
    parser.add_argument('--proxy', default='127.0.0.1:10808', help='Local SOCKS5 host:port (default 127.0.0.1:10808)')
    parser.add_argument('--timeout', type=float, default=20.0, help='SOCKS5 handshake timeout in seconds')
    args = parser.parse_args(argv)

    proxy_host, proxy_port = _parse_proxy(args.proxy)
    try:
        sock = socks5_connect(proxy_host, proxy_port, args.host, args.port, timeout=args.timeout)
    except Exception as exc:
        sys.stderr.write(f'socks5_relay: {exc}\n')
        return 1

    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    def pump_stdin() -> None:
        try:
            while True:
                data = stdin.read1(65536) if hasattr(stdin, 'read1') else os.read(0, 65536)
                if not data:
                    break
                sock.sendall(data)
        except Exception:
            pass
        finally:
            try:
                sock.shutdown(socket.SHUT_WR)
            except Exception:
                pass

    threading.Thread(target=pump_stdin, daemon=True).start()
    try:
        while True:
            data = sock.recv(65536)
            if not data:
                break
            stdout.write(data)
            stdout.flush()
    except Exception:
        pass
    finally:
        sock.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
