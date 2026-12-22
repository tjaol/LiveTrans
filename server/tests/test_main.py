import socket
import sys

from livetrans.__main__ import port_owner, redirect_output


def test_port_owner_free_and_other():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert port_owner(port) is None
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        assert port_owner(s.getsockname()[1]) == "other"  # 不回 HTTP 的程序


def test_redirect_output_when_windowless(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    redirect_output(tmp_path)
    print("hello log")
    sys.stdout.flush()
    assert "hello log" in (tmp_path / "server.log").read_text("utf-8")
    sys.stdout.close()
