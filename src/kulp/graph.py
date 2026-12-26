"""Join the steps into one run."""

from functools import partial
from uuid import uuid4

from langfuse import get_client, observe, propagate_attributes
from langgraph.graph import END, START, StateGraph

from kulp.deps import Deps
from kulp.models import RunState
from kulp.nodes.culprit import find_culprit
from kulp.nodes.intake import intake
from kulp.nodes.reproduce import reproduce


def build_graph(deps: Deps, checkpointer=None):
    graph = StateGraph(RunState)
    graph.add_node("intake", partial(intake, deps=deps))
    graph.add_node("reproduce", partial(reproduce, deps=deps))
    graph.add_node("culprit", partial(find_culprit, deps=deps))
    graph.add_edge(START, "intake")
    graph.add_edge("intake", "reproduce")
    # Only a reproduced bug has a test to search with.
    graph.add_conditional_edges("reproduce", lambda state: "culprit" if state.status == "reproduced" else END)
    graph.add_edge("culprit", END)
    return graph.compile(checkpointer=checkpointer)


def run(issue_url: str, deps: Deps, ref: str | None = None) -> RunState:
    state = RunState(run_id=uuid4().hex, issue_url=issue_url, ref=ref)

    # Takes no arguments on purpose: a traced function's arguments are recorded, and deps holds the keys.
    @observe(name="kulp-run")
    def traced() -> RunState:
        with propagate_attributes(session_id=state.run_id):
            return RunState(**build_graph(deps).invoke(state))

    try:
        return traced()
    finally:
        get_client().flush()
