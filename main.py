"""诊断与连续排障存档 CLI；支持导出主图拓扑。"""

from pathlib import Path

from src.orchestrator.graph import build_diagnosis_graph

DIAGNOSIS_GRAPH_PATH = Path("docs") / "diagnosis_graph.png"


def export_graph_png(output_path: Path = DIAGNOSIS_GRAPH_PATH) -> Path:
    """使用 LangGraph 自带的 Mermaid 渲染导出流程图。"""
    graph = build_diagnosis_graph()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    graph.get_graph().draw_mermaid_png(
        output_file_path=str(output_path),
    )
    return output_path


def main():
    import argparse
    from src.orchestrator.runner import resume_diagnosis, run_diagnosis
    from src.schemas.state import DiagnosisState

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, help="包含 DiagnosisState 的输入 JSON")
    parser.add_argument("--archive-out", type=Path, default=None, help="可选：写入结构化 JSON 会话存档路径")
    parser.add_argument("--export-graph", action="store_true")
    parser.add_argument("--resume", help="恢复未完成任务的 trace_id")
    parser.add_argument("--approval", help="interrupt 恢复值，以 JSON 表示，例如 true")
    parser.add_argument("--inspect", help="查看任务执行记录和证据目录")
    args = parser.parse_args()
    if sum(bool(value) for value in (args.export_graph, args.state, args.resume, args.inspect)) != 1:
        parser.error("--state、--resume、--inspect、--export-graph 必须选择且只能选择一项")
    if args.approval is not None and not args.resume:
        parser.error("--approval 只能与 --resume 配合使用")
    if args.export_graph:
        print(export_graph_png())
    elif args.inspect:
        import json
        from src.utils.execution_store import artifact_index, execution_history

        print(
            json.dumps(
                {
                    "executions": execution_history(args.inspect),
                    "artifacts": artifact_index(args.inspect),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.resume:
        import json

        if args.approval is None:
            resume_diagnosis(args.resume, archive_path=args.archive_out)
        else:
            try:
                approval = json.loads(args.approval)
            except json.JSONDecodeError:
                parser.error("--approval 需要合法 JSON")
            resume_diagnosis(args.resume, resume_value=approval, archive_path=args.archive_out)
    elif args.state:
        state = DiagnosisState.model_validate_json(args.state.read_text(encoding="utf-8"))
        run_diagnosis(state, archive_path=args.archive_out)
        if args.archive_out is not None:
            print(Path(args.archive_out).with_suffix(".json").resolve())
        else:
            print(state.context.trace_id)
    else:
        parser.error("请指定 --state 输入文件，或使用 --export-graph")


if __name__ == "__main__":
    main()
