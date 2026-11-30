"""启动无头平行外部现场接口模拟器（默认监听 127.0.0.1:8769，无网页界面）。

用法：
    .venv/Scripts/python.exe scripts/dev_workbench.py
    .venv/Scripts/python.exe scripts/dev_workbench.py --port 8769 --speed 1.0
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动 CentriPump-PHM 无头平行外部现场模拟器")
    parser.add_argument("--port", type=int, default=int(os.getenv("PHM_DEV_PORT", "8769")))
    parser.add_argument("--target", default="http://127.0.0.1:8765", help="目标 PHM 网关地址（仅在手工开启推流时使用）")
    parser.add_argument("--key", default="", help="目标网关 X-PHM-Key")
    parser.add_argument("--speed", type=float, default=1.0, help="仿真演进倍率，默认 1.0 (1秒/帧)，设为 0 暂停")
    parser.add_argument("--push", action="store_true", help="启动时即开启向生产网关推流（默认关闭，保持双域隔离）")
    args = parser.parse_args(argv)

    import uvicorn
    from src.devtools.server import create_devtools_app

    api_key = args.key.strip() or os.getenv("PHM_LAN_KEY", "").strip()
    if not api_key:
        key_file = ROOT / "data" / ".lan_key"
        if key_file.is_file():
            api_key = key_file.read_text(encoding="utf-8").strip()

    app = create_devtools_app(
        target_url=args.target,
        api_key=api_key,
        gateway_push_enabled=args.push,
        auto_start=args.speed > 0,
        anchor_time_iso="NOW",
    )
    if args.speed > 0 and args.speed != 1.0:
        app.state.simulator.set_speed(args.speed)

    print(f"CentriPump 无头外部现场模拟器已启动：http://127.0.0.1:{args.port}/", flush=True)
    print(f"  独立历史库 : {app.state.simulator.historian_db_path} (表 scada_telemetry)", flush=True)
    print("  控制台自动发现端点 : GET /api/sim/ping （使用文档见 docs/simulator.md）", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
