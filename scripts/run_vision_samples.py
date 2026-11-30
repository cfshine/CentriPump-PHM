#!/usr/bin/env python3
"""视觉节点样例图跑批工具（调用真实 OCR 质量判定与在线视觉模型）。

用法（在项目根执行）：
    .venv/Scripts/python.exe -m scripts.run_vision_samples --dir data/sample_inputs/vision
    .venv/Scripts/python.exe -m scripts.run_vision_samples --limit 2 --json data/frontend_jobs/vision_batch.json

退出码：0 = 全部成功；1 = 存在图片失败；2 = 缺少 DEEPSEEK_API_KEY 或目标目录无图片。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
DEFAULT_DIR = PROJECT_ROOT / "data" / "sample_inputs"


def _display(path: Path) -> str:
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def _ocr_status() -> str:
    try:
        import pytesseract
    except ImportError:
        return "未安装 pytesseract，直接走视觉模型"
    try:
        version = pytesseract.get_tesseract_version()
        langs = ", ".join(pytesseract.get_languages(config="")) or "无"
        return f"可用（tesseract {version}；字库 {langs}）"
    except Exception as exc:  # noqa: BLE001
        return f"tesseract 不可用（{type(exc).__name__}: {exc}）"


def _collect_images(root: Path, limit: int | None) -> list[Path]:
    files = sorted(
        p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
    )
    return files[:limit] if limit else files


def _print_ocr_verdict(ref: Path) -> None:
    from src.sub_agents.vision_agent.image_io import read_image_bytes, resize_for_api
    from src.sub_agents.vision_agent.ocr_quality import assess_ocr

    try:
        verdict = assess_ocr(resize_for_api(read_image_bytes(str(ref))))
    except Exception as exc:  # noqa: BLE001
        print(f"  OCR 评估: 失败（{type(exc).__name__}: {exc}）")
        return
    mark = "可信提示词" if verdict.credible else "丢弃噪声"
    detail = (
        f"{verdict.chars} 字 / {verdict.digits} 数字 / "
        f"单位 {len(verdict.units)} / 位号 {len(verdict.tags)} / 字段 {len(verdict.keys)}"
    )
    print(f"  OCR 评估: {mark} | {detail}")


def _state_for(ref: Path, args: argparse.Namespace):
    from src.schemas.state import ImageRef, create_initial_state

    return create_initial_state(
        trace_id=f"vision-sample-{ref.name}",
        device_id=args.device_id,
        start_time="",
        end_time="",
        alarm_code=args.alarm_code,
        image_refs=[ImageRef(image_id=ref.name, uri=str(ref))],
    )


def _vision_of(out: dict):
    from src.schemas.state import VisionState

    value = out.get("vision")
    return value if isinstance(value, VisionState) else VisionState.model_validate(value)


def _print_findings(vision) -> None:
    print(f"  status={vision.status} | 缺陷 {len(vision.findings)} 条")
    for idx, finding in enumerate(vision.findings, 1):
        print(
            f"    [{idx}] {finding.image_id} {finding.defect_type} {finding.severity} "
            f"conf={finding.confidence.value} — {finding.location}"
        )
        print(f"        依据: {finding.evidence}")


def _print_description(text: str) -> None:
    if not text.strip():
        print("  摘要: （空）")
        return
    for line in text.splitlines():
        print(f"  {line}")


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env")

    parser = argparse.ArgumentParser(description="视觉节点样例图跑批")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR, help=f"图片目录，默认 {DEFAULT_DIR}")
    parser.add_argument("--device-id", default="PUMP-IS100-80-160-01")
    parser.add_argument("--alarm-code", default="FAL-104")
    parser.add_argument("--limit", type=int, default=None, help="仅运行前 N 张")
    parser.add_argument("--json", type=Path, default=None, help="导出完整 JSON 路径")
    parser.add_argument("--fail-fast", action="store_true", help="首张失败立即退出")
    args = parser.parse_args(argv)

    if not os.environ.get("DEEPSEEK_API_KEY"):
        print("未检测到 DEEPSEEK_API_KEY，请在项目根 .env 或当前环境变量中配置。")
        return 2

    if not args.dir.is_dir():
        print(f"目录不存在：{args.dir}")
        return 2

    images = _collect_images(args.dir, args.limit)
    if not images:
        print(f"{args.dir} 下未找到支持的图片（{', '.join(sorted(IMAGE_SUFFIXES))}）")
        return 2

    print("=" * 78)
    print(f"视觉节点跑批 | {len(images)} 张 | 目录 {args.dir}")
    print(f"设备 {args.device_id} | 告警码 {args.alarm_code} | OCR: {_ocr_status()}")
    print("=" * 78)

    from src.orchestrator.nodes import vision_node

    report: list[dict] = []
    failed = 0
    for idx, ref in enumerate(images, 1):
        print(f"\n[{idx}/{len(images)}] {_display(ref)}")
        _print_ocr_verdict(ref)
        started = time.time()
        try:
            out = vision_node(_state_for(ref, args))
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  失败: {type(exc).__name__}: {exc}")
            report.append({"image": str(ref), "ok": False, "error": f"{type(exc).__name__}: {exc}"})
            if args.fail_fast:
                break
            continue

        elapsed = time.time() - started
        vision = _vision_of(out)
        text = vision.summary or ""

        if not text.strip() or vision.status == "FAILED":
            failed += 1
            reason = "空 summary" if not text.strip() else "FAILED"
            print(f"  失败 ({elapsed:.1f}s): {reason}")
            report.append({"image": str(ref), "ok": False, "error": reason, "result": vision.model_dump()})
            if args.fail_fast:
                break
            continue

        print(f"  完成 ({elapsed:.1f}s)")
        _print_findings(vision)
        _print_description(text)
        report.append({
            "image": str(ref),
            "ok": True,
            "seconds": round(elapsed, 1),
            "status": vision.status,
            "summary": text,
            "findings": [f.model_dump() for f in vision.findings],
        })

    ok = [r for r in report if r["ok"]]
    print("\n" + "=" * 78)
    print(f"汇总：成功 {len(ok)} / 失败 {failed}")
    for row, ref in zip(report, images):
        if not row["ok"]:
            print(f"  {ref.name:36} ERROR  {row['error'][:40]}")
        else:
            print(f"  {ref.name:36} {row['status']:13} 缺陷={len(row['findings'])} 字数={len(row['summary'])}")
    print("=" * 78)

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已导出 JSON：{args.json}")

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
