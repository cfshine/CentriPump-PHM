"""批量运行 6 个离心泵典型诊断测试案例并验证逻辑链绑定工具、安全提醒、规则复审与 JSON 会话存档。

默认使用隔离的演示 checkpoint（data/demo_checkpoints.db）与本地缓存向量模型，
不污染 Git 跟踪的 data/checkpoints.db。

用法（在项目根执行）：
    .venv/Scripts/python.exe scripts/run_typical_cases.py
    .venv/Scripts/python.exe scripts/run_typical_cases.py --source csv
    .venv/Scripts/python.exe scripts/run_typical_cases.py --case case_03
    .venv/Scripts/python.exe scripts/run_typical_cases.py --multimodal
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CASES_DIR = ROOT / "data" / "sample_inputs" / "cases"
DEFAULT_OUT_DIR = ROOT / "docs" / "cases"


def _expectations(stem: str, *, multimodal: bool) -> dict:
    if stem.startswith("case_01"):
        return {
            "severity": {"NONE", "NOTICE"},
            "popup_required": {False},
            "failure_mode": {"NORMAL"},
            "require_guide": True,
        }
    if stem.startswith("case_02"):
        return {
            "severity": {"NOTICE", "DANGER"},
            "failure_mode": {"CAVITATION"},
            "require_guide": True,
        }
    if stem.startswith("case_03"):
        return {
            "severity": {"DANGER"},
            "popup_required": {True},
            "failure_mode": {"BEARING_DEGRADATION"},
            "require_guide": True,
        }
    if stem.startswith("case_04"):
        return {
            "severity": {"DANGER"},
            "popup_required": {True},
            "failure_mode": {"MOTOR_OVERLOAD"},
            "require_guide": True,
        }
    if stem.startswith("case_05"):
        if multimodal:
            return {
                "severity": {"NOTICE", "DANGER"},
                "failure_mode": {"SEAL_LEAK", "HYDRAULIC_IMBALANCE"},
                "require_guide": True,
            }
        return {
            "severity": {"NOTICE", "DANGER"},
            "failure_mode": {"NORMAL", "HYDRAULIC_IMBALANCE", "SEAL_LEAK"},
            "require_guide": True,
        }
    if stem.startswith("case_06"):
        return {
            "severity": {"NONE", "NOTICE"},
            "popup_required": {False},
            "failure_mode": {"INSUFFICIENT_EVIDENCE"},
            "require_guide": True,
        }
    return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="批量执行 6 个典型离心泵智能诊断案例")
    parser.add_argument(
        "--source",
        choices=["sqlite", "csv"],
        default="sqlite",
        help="时序数据源：sqlite 读取 data/scada.db，csv 读取输入 JSON 声明的 telemetry_uri",
    )
    parser.add_argument("--multimodal", action="store_true", help="为案例 05 自动挂载现场密封渗漏照片")
    parser.add_argument("--case", default="", help="只运行文件名包含该子串的案例，例如 case_03")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="JSON 会话存档输出目录（默认 docs/cases）")
    args = parser.parse_args(argv)

    os.environ.setdefault("PHM_CHECKPOINT_DB", str(ROOT / "data" / "demo_checkpoints.db"))
    os.environ.setdefault("HF_HOME", str(ROOT / ".venv" / "cache" / "huggingface"))
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
    if (ROOT / ".venv" / "cache" / "huggingface" / "hub").exists():
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

    if args.source == "sqlite" and not os.getenv("DATABASE_PATH"):
        bench_db = ROOT / "data" / "scada_benchmark.db"
        if not bench_db.is_file():
            os.environ["DATABASE_PATH"] = str(bench_db)
            import csv
            from datetime import datetime
            from src.sub_agents.data_agent.repository import OperatingState, ScadaTelemetry
            from src.utils.database import get_db_session, initialize_database

            seed_csv = ROOT / "data" / "sample_inputs" / "full_day_2026-09-15_scada.csv"
            initialize_database()
            with seed_csv.open(encoding="utf-8-sig", newline="") as stream, get_db_session() as db:
                for row in csv.DictReader(stream):
                    raw_ts = (row.get("timestamp") or "").strip()
                    if not raw_ts:
                        continue
                    norm_ts = raw_ts.replace(" ", "T")
                    if len(norm_ts) <= 8:
                        norm_ts = f"2026-09-15T{norm_ts}"
                    db.add(
                        ScadaTelemetry(
                            device_id=row["device_id"].strip(),
                            timestamp=datetime.fromisoformat(norm_ts),
                            flow_rate=float(row["flow_rate"]),
                            press_out=float(row["press_out"]),
                            press_in=float(row["press_in"]),
                            temp_de=float(row["temp_de"]),
                            temp_nde=float(row["temp_nde"]),
                            vib_rms_de=float(row["vib_rms_de"]),
                            vib_rms_nde=float(row["vib_rms_nde"]),
                            motor_current=float(row["motor_current"]),
                            operating_state=OperatingState((row.get("operating_state") or "NORMAL").strip()),
                            alarm_code=(row.get("alarm_code") or "NONE").strip() or "NONE",
                        )
                    )
        else:
            os.environ["DATABASE_PATH"] = str(bench_db)

    from src.orchestrator.runner import run_diagnosis
    from src.schemas.state import DiagnosisState, ImageRef

    case_files = sorted(CASES_DIR.glob("case_*.json"))
    if args.case:
        case_files = [p for p in case_files if args.case in p.stem]
    if not case_files:
        print(f"未找到匹配的案例文件：{CASES_DIR}", file=sys.stderr)
        return 2

    args.out_dir.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []

    print(f"开始执行 {len(case_files)} 个典型案例 | source={args.source}")
    print("-" * 108)

    for case_path in case_files:
        state = DiagnosisState.model_validate_json(case_path.read_text(encoding="utf-8"))
        trace_id = f"{case_path.stem}-{uuid4().hex[:8]}"
        ctx_updates: dict = {"trace_id": trace_id}
        if args.source == "sqlite":
            ctx_updates["telemetry_uri"] = ""
        if args.multimodal and case_path.stem.startswith("case_05"):
            leak_img = ROOT / "data" / "sample_inputs" / "vision" / "leak_close.png"
            ctx_updates["image_refs"] = [
                ImageRef(image_id="seal-leak-close", uri=str(leak_img.resolve()), source="repository-sample")
            ]

        state = state.model_copy(update={"context": state.context.model_copy(update=ctx_updates)})
        archive_json = args.out_dir / f"{case_path.stem}_archive.json"
        final = DiagnosisState.model_validate(run_diagnosis(state, archive_path=str(archive_json)))

        alert = final.alert
        severity = alert.severity.value
        failure_mode = final.reasoning.failure_mode.value if final.reasoning.failure_mode else "NONE"
        latest_turn = final.session.turns[-1] if final.session.turns else None
        review_status = latest_turn.rule_review.status if latest_turn else "SKIPPED"
        guide_hit = any("industrial_centrifugal_pump_guide" in (e.locator or "") for e in final.manual.evidences)
        node_count = len(latest_turn.logic_chain) if latest_turn else 0
        binding_count = sum(len(n.bindings) for n in latest_turn.logic_chain) if latest_turn else 0
        clean_text = bool(
            latest_turn
            and not any(
                tok in latest_turn.assistant_reply
                for tok in ("metric:", "manual:", "flag:", "vision:", "turn:", "segment:", "alarm:")
            )
        )

        exp = _expectations(case_path.stem, multimodal=args.multimodal)
        checks = []
        if exp:
            checks.append(("severity", severity in exp["severity"], f"{severity} in {sorted(exp['severity'])}"))
            if "popup_required" in exp:
                checks.append(
                    (
                        "popup",
                        alert.popup_required in exp["popup_required"],
                        f"popup={alert.popup_required} in {sorted(exp['popup_required'])}",
                    )
                )
            checks.append(
                (
                    "mode",
                    failure_mode in exp["failure_mode"],
                    f"{failure_mode} in {sorted(exp['failure_mode'])}",
                )
            )
            checks.append(("manual_hit", final.manual.status == "HIT", f"manual.status={final.manual.status}"))
            checks.append(("logic_chain", node_count >= 1, f"logic_nodes={node_count}"))
            checks.append(("logic_bindings", binding_count >= 1, f"bindings={binding_count}"))
            checks.append(("no_assistant_degrade", "assistant_reply" not in final.workflow.degraded_steps, f"degraded={final.workflow.degraded_steps}"))
            checks.append(("clean_text", clean_text, "assistant_reply must not leak internal source_ids"))
            checks.append(
                (
                    "rule_review",
                    review_status in ("ALIGNED", "CONFLICT_NOTED"),
                    f"review_status={review_status}",
                )
            )
            checks.append(("archive_sha", bool(final.archive.archive_sha256), "missing archive_sha256"))
            if exp.get("require_guide"):
                checks.append(("guide_hit", guide_hit, f"guide_hit={guide_hit}"))

        ok = all(item[1] for item in checks)
        status_mark = "PASS" if ok else "FAIL"
        print(
            f"[{status_mark}] {case_path.stem:34s} | {severity:6s} | popup={str(alert.popup_required):5s} | "
            f"{failure_mode:21s} | nodes={node_count:2d}(bind={binding_count:2d}) | review={review_status:14s} | "
            f"pts={final.data.quality.total_points:4d} | guide={guide_hit}"
        )
        if not ok:
            failed_details = "; ".join(msg for _, passed, msg in checks if not passed)
            failures.append(f"{case_path.stem}: {failed_details}")
            print(f"       校验未通过: {failed_details}")

    print("-" * 108)
    print(f"存档目录: {args.out_dir.resolve()}")
    if failures:
        print("失败列表:")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("全部典型案例验收通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
