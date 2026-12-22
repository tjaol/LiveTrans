"""python -m livetrans [--port 8765] [--reset-pairing]"""
from __future__ import annotations

import argparse
import socket
import sys
import urllib.request
from pathlib import Path

from .config import Settings, default_home

LOG_MAX = 1_000_000


def port_owner(port: int) -> str | None:
    """端口空闲返回 None；被 LiveTrans 占用返回 "livetrans"；被别的程序占用返回 "other"。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return None
        except OSError:
            pass
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
            return "livetrans" if "LiveTrans" in r.read(2000).decode("utf-8", "replace") else "other"
    except Exception:
        return "other"


def redirect_output(home: Path, force: bool = False) -> None:
    """日志改写到数据目录的 server.log。

    Windows 上 pythonw（开机自启、无窗口）的 stdout/stderr 是 None，写日志会崩，自动改写；
    macOS 的 launchd 后台服务用 --background（force=True）强制改写，否则日志没人看得到。"""
    if not force and sys.stdout is not None and sys.stderr is not None:
        return
    home.mkdir(parents=True, exist_ok=True)
    log = home / "server.log"
    if log.exists() and log.stat().st_size > LOG_MAX:
        log.replace(home / "server.log.1")
    f = open(log, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 进程存活期间一直使用
    sys.stdout = f if force else sys.stdout or f
    sys.stderr = f if force else sys.stderr or f


def main() -> None:
    p = argparse.ArgumentParser(prog="livetrans", description="LiveTrans 本地翻译/校验服务")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--home", help="数据目录（默认 " + str(default_home()).replace("%", "%%") + "）")
    p.add_argument("--background", action="store_true", help="后台运行：输出写进数据目录的 server.log（开机自启用）")
    p.add_argument("--reset-pairing", action="store_true", help="清除已绑定的扩展 ID（重装扩展后用）")
    args = p.parse_args()

    home = Path(args.home) if args.home else default_home()
    redirect_output(home, force=args.background)
    if args.reset_pairing:
        Settings(home).set_internal("extension_id", "")
        print("已清除扩展配对；下一个连接的扩展会被绑定。")

    owner = port_owner(args.port)
    if owner == "livetrans":
        print(f"LiveTrans 服务已经在运行（http://127.0.0.1:{args.port}），无需重复启动。")
        if args.reset_pairing:
            print("注意：配对清除要在服务重启后才生效，请先关掉正在运行的服务。")
        return
    if owner == "other":
        print(f"端口 {args.port} 被其他程序占用。可以用 --port 换一个端口，并在扩展设置里改服务地址。")
        sys.exit(1)

    import uvicorn

    from .app import create_app

    print(f"LiveTrans 数据目录：{home}")
    print(f"监听 http://127.0.0.1:{args.port}  （Ctrl+C 退出）")
    uvicorn.run(create_app(home, desktop=True), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
