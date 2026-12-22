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


def test_redirect_output_forced_for_background_service(tmp_path, monkeypatch):
    import io
    monkeypatch.setattr(sys, "stdout", io.StringIO())  # launchd 下 stdout 不是 None，但没人看得到
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    redirect_output(tmp_path, force=True)
    print("hello launchd")
    sys.stdout.flush()
    assert "hello launchd" in (tmp_path / "server.log").read_text("utf-8")
    sys.stdout.close()
