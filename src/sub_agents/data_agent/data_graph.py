"""私有 Data 子图：fetch → analyze → summarize；持久化继承主图。"""

from langgraph.graph import END, START, StateGraph

from src.schemas.state import (
    DataAgentInput,
    DataAgentOutput,
    DataAgentState,
    DiagnosisState,
    DataRequest,
)
from src.utils.execution_store import invocation_id

from .data_nodes import analyze_node, fetch_node, summarize_node


def build_data_agent_graph():
    builder = StateGraph(DataAgentState, input_schema=DataAgentInput, output_schema=DataAgentOutput)
    builder.add_node("fetch", fetch_node)
    builder.add_node("analyze", analyze_node)
    builder.add_node("summarize", summarize_node)
    builder.add_edge(START, "fetch")
    builder.add_edge("fetch", "analyze")
    builder.add_edge("analyze", "summarize")
    builder.add_edge("summarize", END)
    return builder.compile(checkpointer=None)


data_agent_graph = build_data_agent_graph()


def run_data_agent(state: DiagnosisState) -> dict:
    ctx = state.context
    request = DataRequest(
        trace_id=ctx.trace_id,
        invocation_id=invocation_id(ctx.trace_id, "data"),
        device_id=ctx.device_id,
        start_time=ctx.start_time,
        end_time=ctx.end_time,
        telemetry_uri=ctx.telemetry_uri,
    )
    out = data_agent_graph.invoke({"request": request})
    result = DataAgentOutput.model_validate(out)
    return {"data": result.data}
