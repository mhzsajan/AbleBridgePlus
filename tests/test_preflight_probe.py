"""Socket-level tests for the preflight endpoint probe.

No real sockets: ``socket.getaddrinfo`` and ``socket.socket`` are replaced with
fakes, so these tests are fully offline and deterministic. They pin the honest
verdict mapping: a TCP accept is proof of life, an ICMP port-unreachable is
proof of death, and everything else is ``unknown``.
"""

import errno
import socket

import pytest

from MCP_Server.tools import preflight


class FakeSocket:
    """Just enough socket to drive ``_probe_endpoint`` without a network."""

    def __init__(self, kind, tcp, udp):
        self.kind = kind
        self.tcp = tcp
        self.udp = udp
        self.timeouts = []
        self.sent = []
        self.closed = False

    @property
    def behaviour(self):
        return self.tcp if self.kind == "tcp" else self.udp

    def settimeout(self, value):
        self.timeouts.append(value)

    def connect(self, sockaddr):
        behaviour = self.behaviour
        if behaviour == "refuse":
            raise ConnectionRefusedError(errno.ECONNREFUSED, "connection refused")
        if behaviour == "timeout" and self.kind == "tcp":
            raise socket.timeout("timed out")
        if behaviour == "host-unreachable":
            raise OSError(errno.EHOSTUNREACH, "no route to host")
        if behaviour == "net-unreachable":
            raise OSError(errno.ENETUNREACH, "network is unreachable")
        if behaviour == "would-block":
            raise BlockingIOError(errno.EAGAIN, "resource temporarily unavailable")
        if behaviour == "denied":
            raise PermissionError(errno.EACCES, "operation not permitted")
        self.sockaddr = sockaddr

    def send(self, data):
        behaviour = self.behaviour
        if behaviour == "broken-pipe":
            # What a connected UDP socket raises after an ICMP unreachable.
            raise BrokenPipeError(errno.EPIPE, "broken pipe")
        if behaviour == "would-block":
            raise BlockingIOError(errno.EAGAIN, "resource temporarily unavailable")
        self.sent.append(data)
        return len(data)

    def recv(self, size):
        behaviour = self.behaviour
        if behaviour == "reply":
            return b"/pong"
        if behaviour == "refuse":
            raise ConnectionRefusedError(errno.ECONNREFUSED, "connection refused")
        raise socket.timeout("timed out")

    def close(self):
        self.closed = True


def _install_fake_socket(monkeypatch, tcp="ok", udp="timeout", sinks=None):
    sinks = sinks if sinks is not None else []

    def fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if host == "nx.invalid":
            raise socket.gaierror(-2, "Name or service not known")
        socktype = type or socket.SOCK_STREAM
        return [(socket.AF_INET, socktype, 0, "", ("10.1.2.3", port))]

    def fake_socket(family, socktype, proto=0):
        kind = "tcp" if socktype == socket.SOCK_STREAM else "udp"
        sock = FakeSocket(kind, tcp, udp)
        sinks.append(sock)
        return sock

    monkeypatch.setattr(preflight.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(preflight.socket, "socket", fake_socket)
    return sinks


def test_tcp_accept_is_reachable(monkeypatch):
    sinks = _install_fake_socket(monkeypatch, tcp="ok")

    state, reason = preflight._probe_endpoint("192.168.1.3", 2223, timeout=0.25)

    assert state == preflight.REACHABLE
    assert "tcp connect accepted" in reason
    assert sinks and all(sock.closed for sock in sinks)


def test_refused_tcp_and_icmp_unreachable_is_unreachable(monkeypatch):
    _install_fake_socket(monkeypatch, tcp="refuse", udp="refuse")

    state, reason = preflight._probe_endpoint("192.168.1.3", 2223, timeout=0.25)

    assert state == preflight.UNREACHABLE
    assert "tcp refused" in reason
    assert "udp icmp port unreachable" in reason


def test_silent_udp_service_is_unknown_not_reachable(monkeypatch):
    _install_fake_socket(monkeypatch, tcp="timeout", udp="timeout")

    state, reason = preflight._probe_endpoint("192.168.1.3", 2223, timeout=0.25)

    assert state == preflight.UNKNOWN
    assert "no reply expected" in reason
    assert preflight.UNREACHABLE not in state


def test_udp_only_service_is_not_called_unreachable_for_refusing_tcp(monkeypatch):
    """A healthy UDP OSC/NDI service normally has no TCP listener.

    TCP ECONNREFUSED only proves no TCP listener; silence to an unknown UDP
    /ping proves nothing, so the verdict must be unknown, not unreachable.
    """
    _install_fake_socket(monkeypatch, tcp="refuse", udp="timeout")

    state, reason = preflight._probe_endpoint("192.168.1.3", 2223, timeout=0.25)

    assert state == preflight.UNKNOWN
    assert "tcp refused" in reason
    assert "no reply expected" in reason
    assert state != preflight.UNREACHABLE


def test_udp_reply_is_reachable(monkeypatch):
    sinks = _install_fake_socket(monkeypatch, tcp="refuse", udp="reply")

    state, reason = preflight._probe_endpoint("osc.local", 9000, timeout=0.25)

    assert state == preflight.REACHABLE
    assert "udp reply received" in reason
    # The probe sends a single tiny OSC /ping, nothing else.
    udp_socks = [s for s in sinks if s.kind == "udp"]
    assert udp_socks and udp_socks[0].sent == [preflight._OSC_PING]
    assert preflight._OSC_PING.startswith(b"/ping")


def test_dns_failure_degrades_to_unknown(monkeypatch):
    _install_fake_socket(monkeypatch)

    state, reason = preflight._probe_endpoint("nx.invalid", 2223, timeout=0.25)

    assert state == preflight.UNKNOWN
    assert "dns lookup failed" in reason


def test_permission_error_degrades_to_unknown(monkeypatch):
    _install_fake_socket(monkeypatch, tcp="denied", udp="timeout")

    state, reason = preflight._probe_endpoint("192.168.1.3", 2223, timeout=0.25)

    assert state == preflight.UNKNOWN
    assert "tcp error" in reason


def test_host_unreachable_errno_is_unreachable(monkeypatch):
    _install_fake_socket(monkeypatch, tcp="host-unreachable", udp="timeout")

    state, reason = preflight._probe_endpoint("192.168.1.3", 2223, timeout=0.25)

    assert state == preflight.UNREACHABLE
    assert "host unreachable" in reason


def test_network_unreachable_errno_is_unreachable(monkeypatch):
    _install_fake_socket(monkeypatch, tcp="net-unreachable", udp="timeout")

    state, reason = preflight._probe_endpoint("10.9.9.9", 7000, timeout=0.25)

    assert state == preflight.UNREACHABLE
    assert "network unreachable" in reason


def test_broken_pipe_on_connected_udp_is_unreachable(monkeypatch):
    _install_fake_socket(monkeypatch, tcp="refuse", udp="broken-pipe")

    state, reason = preflight._probe_endpoint("192.168.1.3", 2223, timeout=0.25)

    assert state == preflight.UNREACHABLE
    assert "broken pipe" in reason


def test_would_block_timeout_errno_stays_unknown(monkeypatch):
    _install_fake_socket(monkeypatch, tcp="would-block", udp="would-block")

    state, reason = preflight._probe_endpoint("192.168.1.3", 2223, timeout=0.25)

    assert state == preflight.UNKNOWN
    assert "udp error" in reason


def test_real_world_no_route_plus_broken_pipe_warns(monkeypatch):
    """The exact failure seen on the live show set must now warn, not shrug."""
    _install_fake_socket(monkeypatch, tcp="host-unreachable", udp="broken-pipe")

    state, reason = preflight._probe_endpoint("192.168.1.3", 2223, timeout=0.25)
    assert state == preflight.UNREACHABLE
    assert "host unreachable" in reason and "broken pipe" in reason

    check = preflight._check_endpoint_reachability({
        "tracks": [{"name": "FX DELAY +OSC [192.168.1.3:2223]"}],
    })
    assert check["status"] == "warn"
    assert "192.168.1.3:2223" in check["detail"]
    assert "unreachable" in check["detail"]


def test_probe_never_uses_a_long_timeout(monkeypatch):
    sinks = _install_fake_socket(monkeypatch, tcp="timeout", udp="timeout")

    preflight._probe_endpoint("192.168.1.3", 2223, timeout=0.25)

    assert sinks
    for sock in sinks:
        for timeout in sock.timeouts:
            assert 0 < timeout <= 0.25


# ---------------------------------------------------------------------------
# Endpoint parsing
# ---------------------------------------------------------------------------

def test_bracketed_and_bare_endpoints_are_deduplicated():
    session = {"tracks": [
        {"name": "FX DELAY +OSC [192.168.1.3:2223]"},
        {"name": "VIDEO [192.168.1.3:2223]"},
        {"name": "Extra 10.0.0.7:9000"},
        {"name": "Remote videosync.local:8000"},
    ]}

    found = preflight._declared_endpoints(session)

    assert [(host, port) for host, port, _track in found] == [
        ("192.168.1.3", 2223),
        ("10.0.0.7", 9000),
        ("videosync.local", 8000),
    ]
    # First declaring track wins, for the operator-facing detail.
    assert found[0][2] == "FX DELAY +OSC [192.168.1.3:2223]"


def test_unambiguous_bare_hosts_are_not_mistaken_for_endpoints():
    session = {"tracks": [
        {"name": "DELAY 1:2"},
        {"name": "MIDI CC:3"},
        {"name": "Percussions"},
        {"name": "BROKEN 999.1.1.1:70000"},  # port out of range
        {"name": "NOT-A-HOST:1234"},        # non-dotted host, no implied address
    ]}

    assert preflight._declared_endpoints(session) == []


def test_malformed_tracks_do_not_raise():
    session = {"tracks": [None, "nope", {"name": None}, {"name": 42}]}

    assert preflight._declared_endpoints(session) == []
