"""Test profile: no test can reach the network — in particular, no exchange.

The suite promises zero network, zero keys, zero funds. This turns the promise into a
property: resolving or connecting to anything that is not loopback raises NetworkBlocked, and
the attempt is recorded so the test FAILS at teardown even if the code under test swallowed the
error (the real transport turns OSError into an INDETERMINATE (0, {}); run_autonomous catches
everything per coin). A test that accidentally builds a real transport can never place an order.
"""

from __future__ import annotations

import ipaddress
import socket

import pytest

_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CONNECT = socket.socket.connect


class NetworkBlocked(RuntimeError):
    """Deliberately not an OSError: network-error handlers in the code must not swallow it."""


def _is_local(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode()
    if host in (None, "", "localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def network_attempts(monkeypatch):
    attempts: list[str] = []

    def getaddrinfo(host, *args, **kwargs):
        if not _is_local(host):
            attempts.append(f"resolve {host}")
            raise NetworkBlocked(f"test profile: no network (tried to resolve {host!r})")
        return _REAL_GETADDRINFO(host, *args, **kwargs)

    def connect(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_local(address[0]):
            attempts.append(f"connect {address[0]}")
            raise NetworkBlocked(f"test profile: no network (tried to connect to {address[0]!r})")
        return _REAL_CONNECT(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)
    yield attempts
    assert attempts == [], f"a test tried to reach the network: {attempts}"
