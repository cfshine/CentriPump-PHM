"""合成轴承退化案例：CSV → SQLite → 智能诊断主图（时序 + 视觉 + 向量 RAG + 逻辑链绑定 + 安全提醒与复审）→ JSON 存档。

从项目根运行：.venv/Scripts/python.exe scripts/run_demo.py
"""

import argparse
import csv
from datetime import datetime, timedelta
import math
import os
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def create_case() -> Path:
    csv_path = ROOT / "data/sample_inputs/demo_bearing.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    start = datetime(2026, 11, 17, 0, 0, 0)
    fields = [
        "device_id", "timestamp", "flow_rate", "press_out", "press_in",
        "temp_de", "temp_nde", "vib_rms_de", "vib_rms_nde", "motor_current",
        "operating_state", "alarm_code",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for i in range(361):
            minute = i / 12
            temp = 48 + max(0, minute - 5) * 1.5
            vib = 1.5 + max(0, minute - 5) * 0.15
            writer.writerow(
                dict(
                    device_id="PUMP-DEMO-BEARING-01",
                    timestamp=(start + timedelta(seconds=i * 5)).isoformat(),
                    flow_rate=round(100 + math.sin(i / 10) * 0.5, 3),
                    press_out=0.312,
                    press_in=0.02,
                    temp_de=round(temp, 3),
                    temp_nde=45,
                    vib_rms_de=round(vib, 3),
                    vib_rms_nde=1.4,
                    motor_current=22.5,
                    operating_state="NORMAL" if minute < 5 else "DEGRADING",
                    alarm_code="TAHH-101" if temp >= 80 else "",
                )
            )
    return csv_path


def seed_sqlite(csv_path: Path) -> None:
    """只替换演示设备在本案例时间窗口内的数据，保留其他设备及窗口。"""
    from sqlalchemy import delete
    from src.sub_agents.data_agent.repository import ScadaTelemetry
    from src.utils.database import get_db_session, initialize_database

    initialize_database()
    with csv_path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    with get_db_session() as session:
        session.execute(
            delete(ScadaTelemetry).where(
                ScadaTelemetry.device_id == "PUMP-DEMO-BEARING-01",
                ScadaTelemetry.timestamp >= datetime(2026, 11, 17, 0, 0),
                ScadaTelemetry.timestamp <= datetime(2026, 11, 17, 0, 30),
            )
        )
        for row in rows:
            row["timestamp"] = datetime.fromisoformat(row["timestamp"])
            for key in (
                "flow_rate", "press_out", "press_in", "temp_de", "temp_nde",
                "vib_rms_de", "vib_rms_nde", "motor_current",
            ):
                row[key] = float(row[key])
            session.add(ScadaTelemetry(**row))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(ROOT / "data/frontend_jobs/demo_bearing_archive.json"))
    parser.add_argument("--source", choices=["sqlite", "csv"], default="sqlite")
    parser.add_argument("--image", type=Path, action="append", default=[], help="附加现场演示图片，可重复")
    args = parser.parse_args()

    os.environ.setdefault("DATABASE_PATH", str(ROOT / "data/demo_scada.db"))
    os.environ.setdefault("PHM_CHECKPOINT_DB", str(ROOT / "data/demo_checkpoints.db"))
    os.environ.setdefault("HF_HOME", str(ROOT / ".venv/cache/huggingface"))
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
    if (ROOT / ".venv/cache/huggingface/hub").exists():
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

    from src.orchestrator.runner import run_diagnosis
    from src.schemas.state import DiagnosisState, ImageRef, create_initial_state

    csv_path = create_case()
    if args.source == "sqlite":
        seed_sqlite(csv_path)
    state = create_initial_state(
        trace_id=f"demo-bearing-{uuid4().hex[:12]}",
        device_id="PUMP-DEMO-BEARING-01",
        start_time="2026-11-17T00:00:00",
        end_time="2026-11-17T00:30:00",
        user_query="驱动端轴承逐渐发热并伴随振动升高，请排查。"
        + ("附演示图片，供多模态证据分析。" if args.image else ""),
        image_refs=[
            ImageRef(image_id=f"demo-image-{i}", uri=str(path.resolve()), source="repository-demo")
            for i, path in enumerate(args.image)
        ],
        telemetry_uri=str(csv_path) if args.source == "csv" else "",
    )
    final = DiagnosisState.model_validate(run_diagnosis(state, archive_path=args.output))
    latest = final.session.turns[-1] if final.session.turns else None
    clean_text = bool(
        latest
        and not any(tok in latest.assistant_reply for tok in ("metric:", "manual:", "flag:", "vision:", "turn:"))
    )
    checks = {
        "时序计算成功": final.data.quality.status == "OK" and final.data.quality.total_points == 361,
        "命中温度和振动停机线": {"BEARING_TEMP_DE_TRIP", "VIB_DE_TRIP"}.issubset(final.data.threshold_flags),
        "向量检索与提炼成功": final.manual.status == "HIT" and bool(final.manual.evidences) and final.manual.generation_status == "OK",
        "大模型归因成功": not final.reasoning.error and final.reasoning.proposal is not None,
        "视觉输入状态正确": (
            final.vision.status in ("DEFECT_FOUND", "NO_DEFECT") and not final.vision.failed_images
            if args.image
            else final.vision.status == "NO_IMAGE" and not final.vision.findings
        ),
        "触发高危红色弹窗提醒": final.alert.severity == "DANGER" and final.alert.popup_required,
        "完成逻辑链绑定答复与独立规则复审": bool(
            latest
            and latest.logic_chain
            and any(n.bindings for n in latest.logic_chain)
            and "assistant_reply" not in final.workflow.degraded_steps
            and clean_text
            and latest.rule_review.status in ("ALIGNED", "CONFLICT_NOTED")
        ),
        "生成会话结构化存档": bool(final.archive.archive_sha256 and final.archive.traceability),
    }
    for name, passed in checks.items():
        print(f"{'PASS' if passed else 'FAIL'}: {name}")
    if not all(checks.values()):
        raise RuntimeError("案例验收未通过；请检查存档及日志")
    print(f"会话存档：{Path(args.output).with_suffix('.json').resolve()}")


if __name__ == "__main__":
    main()
