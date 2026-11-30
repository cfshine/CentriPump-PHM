"""一键启动 CentriPump-PHM PC 桌面控制台；若后台服务尚未启动则自动拉起。"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _server_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/lan/ping", timeout=0.8) as resp:
            return resp.status == 200
    except Exception:
        return False


def main() -> int:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    from scripts.lan_server import _launch_lan_window, main as run_lan_server
    from src.frontend.lan import DEFAULT_LAN_PORT

    lan_port = int(os.getenv("PHM_LAN_PORT", str(DEFAULT_LAN_PORT)))
    console_url = f"http://127.0.0.1:{lan_port}/console/"
    ping_url = f"http://127.0.0.1:{lan_port}/api/lan/ping"

    if _server_running(lan_port):
        _launch_lan_window(
            console_url,
            ping_url,
            window_size="1360,860",
            profile_name="console-profile",
        )
        print(f"检测到服务已在运行，已弹出 PC 控制台：{console_url}", flush=True)
        return 0

    return run_lan_server(["--console"])


if __name__ == "__main__":
    raise SystemExit(main())
