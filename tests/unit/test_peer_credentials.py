"""Unit tests for Unix-socket peer credentials (pounce#334)."""

import logging
import os
import socket
import struct
import sys

import pytest

from pounce.asgi import connection_peer, reset_connection_peer, set_connection_peer
from pounce.asgi._scope import build_base_scope
from pounce.config import ServerConfig
from pounce.net import listener
from pounce.net.listener import (
    PeerCredentials,
    admit_unix_peer,
    peer_credentials_supported,
    read_peer_credentials,
)
from pounce.protocols._base import RequestReceived

# Platforms with a peer-credential API (Linux SO_PEERCRED, macOS getpeereid +
# LOCAL_PEERPID). Elsewhere Pounce leaves scope["extensions"]["pounce.peer"]
# absent, so tests that need a real peer read skip with this marker.
requires_peercred = pytest.mark.skipif(
    not (hasattr(socket, "AF_UNIX") and peer_credentials_supported()),
    reason="platform has no Unix-socket peer-credential API (Linux and macOS only)",
)


@pytest.fixture
def unix_pair():
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    yield a, b
    a.close()
    b.close()


@requires_peercred
class TestReadPeerCredentials:
    def test_reports_own_uid_gid_pid(self, unix_pair) -> None:
        server_end, _client_end = unix_pair
        peer = read_peer_credentials(server_end)
        assert peer is not None
        assert peer.uid == os.geteuid()
        assert peer.gid == os.getegid()
        # pid is an int or None, never a guess.
        assert peer.pid is None or peer.pid == os.getpid()

    def test_pid_reported_on_linux_and_macos(self, unix_pair) -> None:
        # Both supported kernels report the pid for a same-namespace peer.
        peer = read_peer_credentials(unix_pair[0])
        assert peer is not None
        assert peer.pid == os.getpid()

    def test_closed_socket_returns_none(self) -> None:
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        b.close()
        a.close()
        assert read_peer_credentials(a) is None


def test_unsupported_platform_returns_none(unix_pair, monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "freebsd14")
    assert not peer_credentials_supported()
    assert read_peer_credentials(unix_pair[0]) is None


class _FakeLinuxSock:
    def __init__(self, pid: int, uid: int, gid: int) -> None:
        self._raw = struct.pack("3i", pid, uid, gid)

    def getsockopt(self, level: int, opt: int, size: int) -> bytes:
        assert level == socket.SOL_SOCKET
        assert opt == listener._LINUX_SO_PEERCRED
        assert size == 12
        return self._raw


class TestLinuxUcredParsing:
    """SO_PEERCRED struct layout, exercised on any OS."""

    def test_parses_pid_uid_gid(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        peer = read_peer_credentials(_FakeLinuxSock(4321, 501, 20))  # type: ignore[arg-type]
        assert peer == PeerCredentials(uid=501, gid=20, pid=4321)

    def test_pid_zero_from_other_namespace_is_none(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        peer = read_peer_credentials(_FakeLinuxSock(0, 501, 20))  # type: ignore[arg-type]
        assert peer == PeerCredentials(uid=501, gid=20, pid=None)


@requires_peercred
class TestAdmitUnixPeer:
    def test_no_allowlist_admits_and_reports(self, unix_pair) -> None:
        config = ServerConfig(uds="/tmp/pounce-peer-unit.sock")
        admitted, peer = admit_unix_peer(unix_pair[0], config)
        assert admitted
        assert peer is not None
        assert peer.uid == os.geteuid()

    def test_allowlist_with_own_uid_admits(self, unix_pair) -> None:
        config = ServerConfig(
            uds="/tmp/pounce-peer-unit.sock", uds_allowed_uids=frozenset({os.geteuid()})
        )
        admitted, peer = admit_unix_peer(unix_pair[0], config)
        assert admitted
        assert peer is not None

    def test_allowlist_without_own_uid_rejects_and_logs(self, unix_pair, caplog) -> None:
        other = os.geteuid() + 1
        config = ServerConfig(uds="/tmp/pounce-peer-unit.sock", uds_allowed_uids=frozenset({other}))
        with caplog.at_level(logging.WARNING, logger="pounce.net"):
            admitted, peer = admit_unix_peer(unix_pair[0], config)
        assert not admitted
        assert peer is not None
        assert peer.uid == os.geteuid()
        assert "uid not in uds_allowed_uids" in caplog.text
        assert f"uid={os.geteuid()}" in caplog.text


def test_allowlist_fails_closed_when_credentials_unavailable(
    unix_pair, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(listener, "read_peer_credentials", lambda _sock: None)
    config = ServerConfig(uds="/tmp/pounce-peer-unit.sock", uds_allowed_uids=frozenset({0}))
    with caplog.at_level(logging.WARNING, logger="pounce.net"):
        admitted, peer = admit_unix_peer(unix_pair[0], config)
    assert not admitted
    assert peer is None
    assert "peer credentials unavailable" in caplog.text


def test_no_allowlist_admits_when_credentials_unavailable(unix_pair, monkeypatch) -> None:
    monkeypatch.setattr(listener, "read_peer_credentials", lambda _sock: None)
    config = ServerConfig(uds="/tmp/pounce-peer-unit.sock")
    assert admit_unix_peer(unix_pair[0], config) == (True, None)


class TestConfigValidation:
    def test_default_is_none(self) -> None:
        assert ServerConfig().uds_allowed_uids is None

    def test_normalizes_to_frozenset(self) -> None:
        config = ServerConfig(uds="/tmp/x.sock", uds_allowed_uids=[501, 502])  # type: ignore[arg-type]
        assert config.uds_allowed_uids == frozenset({501, 502})

    def test_requires_uds(self) -> None:
        with pytest.raises(ValueError, match="requires uds"):
            ServerConfig(uds_allowed_uids=frozenset({501}))

    def test_rejects_empty(self) -> None:
        with pytest.raises(ValueError, match="non-empty"):
            ServerConfig(uds="/tmp/x.sock", uds_allowed_uids=frozenset())

    @pytest.mark.parametrize("bad", [frozenset({-1}), frozenset({"501"}), frozenset({True})])
    def test_rejects_non_uid_values(self, bad) -> None:
        with pytest.raises(ValueError, match="non-negative integer"):
            ServerConfig(uds="/tmp/x.sock", uds_allowed_uids=bad)

    def test_rejects_scalar(self) -> None:
        with pytest.raises(ValueError, match="collection"):
            ServerConfig(uds="/tmp/x.sock", uds_allowed_uids=501)  # type: ignore[arg-type]


class TestScopeExtension:
    _REQ = RequestReceived(method=b"GET", target=b"/", http_version="1.1", headers=())

    def _scope(self, **kw):
        return build_base_scope(
            self._REQ,
            scope_type="http",
            http_version="1.1",
            scheme="http",
            server=("/tmp/x.sock", 0),
            client=("unix", 0),
            root_path="",
            **kw,
        )

    def test_absent_without_connection_peer(self) -> None:
        assert connection_peer() is None
        assert "extensions" not in self._scope()

    def test_present_and_client_untouched(self) -> None:
        token = set_connection_peer(PeerCredentials(uid=501, gid=20, pid=None).as_scope())
        try:
            scope = self._scope(extensions={"other": {}})
        finally:
            reset_connection_peer(token)
        assert scope["extensions"]["pounce.peer"] == {"uid": 501, "gid": 20, "pid": None}
        assert scope["extensions"]["other"] == {}
        assert scope["client"] == ("unix", 0)
        assert connection_peer() is None
