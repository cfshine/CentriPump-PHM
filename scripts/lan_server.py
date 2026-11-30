"""启动 CentriPump-PHM 局域网智能诊断服务端（固定端口 + 密钥保护 + 局域网自动发现）。

用法：
    .venv/Scripts/python.exe scripts/lan_server.py
    .venv/Scripts/python.exe scripts/lan_server.py --window
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _find_chromium_binary() -> str | None:
    candidates = [
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    ]
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        candidates.append(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe")
        candidates.append(Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe")

    for path in candidates:
        if path.is_file():
            return str(path)
    for cmd in ("chrome", "msedge", "chromium"):
        found = shutil.which(cmd)
        if found:
            return found
    return None


def _launch_lan_window(
    target_url: str,
    ping_url: str,
    *,
    window_size: str = "412,915",
    profile_name: str = "preview-profile",
) -> None:
    for _ in range(60):
        try:
            with urllib.request.urlopen(ping_url, timeout=1.0) as resp:
                if resp.status == 200:
                    break
        except Exception:
            time.sleep(0.15)

    binary = _find_chromium_binary()
    if not binary:
        return
    profile_dir = ROOT / ".venv" / profile_name
    profile_dir.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(
        [
            binary,
            f"--app={target_url}",
            f"--window-size={window_size}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="启动 CentriPump-PHM 局域网服务与自动发现守护")
    parser.add_argument("--window", action="store_true", help="同步在本机弹出 412×915 局域网免输配对窗口")
    parser.add_argument("--console", action="store_true", help="同步在本机弹出 1360×860 PC 桌面控制台窗口")
    args = parser.parse_args(argv)

    os.environ.setdefault("PHM_CHECKPOINT_DB", str(ROOT / "data" / "checkpoints.db"))
    os.environ.setdefault("HF_HOME", str(ROOT / ".venv" / "cache" / "huggingface"))
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
    if (ROOT / ".venv" / "cache" / "huggingface" / "hub").exists():
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

    import uvicorn
    from src.centripump_phm import __version__
    from src.core.logger import LOG_FILE, get_logger, setup_logging
    from src.frontend.api import create_app
    from src.frontend.lan import (
        DEFAULT_DISCOVERY_PORT,
        DEFAULT_LAN_PORT,
        LanDiscoveryResponder,
        detect_lan_ip,
        load_or_create_lan_key,
    )

    setup_logging()
    logger = get_logger(__name__)

    lan_port = int(os.getenv("PHM_LAN_PORT", str(DEFAULT_LAN_PORT)))
    discovery_port = int(os.getenv("PHM_DISCOVERY_PORT", str(DEFAULT_DISCOVERY_PORT)))
    secret_key = load_or_create_lan_key(ROOT)
    lan_ip = detect_lan_ip()
    lan_url = f"http://{lan_ip}:{lan_port}"
    pair_url = f"{lan_url}/#k={urllib.parse.quote(secret_key, safe='')}"
    console_url = f"http://127.0.0.1:{lan_port}/console/"

    responder = LanDiscoveryResponder(
        secret_key=secret_key,
        lan_port=lan_port,
        discovery_port=discovery_port,
        version=__version__,
    )
    try:
        responder.start()
    except OSError as exc:
        logger.warning("UDP 自动发现端口 %d 绑定失败，仅继续运行 HTTP 服务：%s", discovery_port, exc)
        responder = None

    app = create_app(
        lan_key=secret_key,
        lan_port=lan_port,
        discovery_port=discovery_port,
        discovery_responder=responder,
    )
    if args.window:
        threading.Thread(
            target=_launch_lan_window,
            args=(pair_url, f"http://127.0.0.1:{lan_port}/api/lan/ping"),
            kwargs={"window_size": "412,915", "profile_name": "preview-profile"},
            daemon=True,
        ).start()
    if args.console:
        threading.Thread(
            target=_launch_lan_window,
            args=(console_url, f"http://127.0.0.1:{lan_port}/api/lan/ping"),
            kwargs={"window_size": "1360,860", "profile_name": "console-profile"},
            daemon=True,
        ).start()

    print(f"CentriPump-PHM v{__version__} 生产监控与诊断服务已启动", flush=True)
    print(f"  局域网地址 : {lan_url}  (固定端口 {lan_port}，UDP 自动发现端口 {discovery_port})", flush=True)
    print(f"  PC 控制台  : {console_url}", flush=True)
    print(f"  SCADA 接入 : POST {lan_url}/api/scada/ingest", flush=True)
    print(f"  监管接入   : POST {lan_url}/api/incidents/ingest", flush=True)
    print(f"  日志文件   : {LOG_FILE}", flush=True)
    print(f"  访问密钥   : {secret_key}", flush=True)
    print(f"  免输配对链接: {pair_url}", flush=True)

    try:
        uvicorn.run(app, host="0.0.0.0", port=lan_port, log_level="warning")
    finally:
        if responder is not None:
            responder.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
