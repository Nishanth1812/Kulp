"""Join the steps into one run."""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from uuid import uuid4

from langfuse import get_client, observe, propagate_attributes
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from psycopg.types.json import set_json_dumps
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

from kulp import models
from kulp.deps import Deps
from kulp.models import RunState
from kulp.nodes.approve import approve, decided, publish_review
from kulp.nodes.culprit import find_culprit
from kulp.nodes.fix import explain_fix
from kulp.nodes.intake import intake
from kulp.nodes.post import post
from kulp.nodes.reproduce import reproduce
from kulp.services.store import CONNECTION, dumps

# The types a saved run may be read back into. Anything else in the database stays plain data.
SERDE = JsonPlusSerializer(
    allowed_msgpack_modules=[
        (models.__name__, name)
        for name, value in vars(models).items()
        if isinstance(value, type) and issubclass(value, BaseModel)
    ]
)


@contextmanager
def open_checkpointer(database_url: str) -> Iterator[PostgresSaver]:
    """Saves a run after every step, so that it can wait for a person and carry on later."""
    with ConnectionPool(
        database_url,
        min_size=1,
        max_size=4,
        open=False,  # the `with` opens it
        kwargs=CONNECTION,
        check=ConnectionPool.check_connection,  # a run is long enough for the host to drop an idle connection
        configure=lambda connection: set_json_dumps(dumps, connection),
    ) as pool:
        yield PostgresSaver(pool, serde=SERDE)


def build_graph(deps: Deps, checkpointer=None):
    graph = StateGraph(RunState)
    graph.add_node("intake", partial(intake, deps=deps))
    graph.add_node("reproduce", partial(reproduce, deps=deps))
    graph.add_node("culprit", partial(find_culprit, deps=deps))
    graph.add_node("explain_fix", partial(explain_fix, deps=deps))
    graph.add_node("publish_review", partial(publish_review, deps=deps))
    graph.add_node("approve", approve)
    graph.add_node("post", partial(post, deps=deps))
    graph.add_edge(START, "intake")
    graph.add_edge("intake", "reproduce")
    # Only a reproduced bug has a test to search with.
    graph.add_conditional_edges("reproduce", lambda state: "culprit" if state.status == "reproduced" else END)
    review = "publish_review" if deps.store else END
    # A fix needs a culprit, but a maintainer can still be shown a test without one.
    graph.add_conditional_edges("culprit", lambda state: "explain_fix" if state.status == "culprit_found" else review)
    graph.add_edge("explain_fix", review)
    graph.add_edge("publish_review", "approve")
    graph.add_conditional_edges("approve", lambda state: "post" if state.status == "approved" else END)
    graph.add_edge("post", END)
    return graph.compile(checkpointer=checkpointer)


def run(issue_url: str, deps: Deps, ref: str | None = None, checkpointer=None) -> RunState:
    state = RunState(run_id=uuid4().hex, issue_url=issue_url, ref=ref)

    # Takes no arguments on purpose: a traced function's arguments are recorded, and deps holds the keys.
    @observe(name="kulp-run")
    def traced() -> RunState:
        with propagate_attributes(session_id=state.run_id):
            config = {"configurable": {"thread_id": state.run_id}}
            return RunState(**build_graph(deps, checkpointer).invoke(state, config))

    try:
        return traced()
    finally:
        get_client().flush()


def resume(run_id: str, deps: Deps, checkpointer) -> RunState:
    """Carry on a run that was waiting. The decision is read from the store, never taken from the caller."""
    app = build_graph(deps, checkpointer)
    config = {"configurable": {"thread_id": run_id}}
    saved = app.get_state(config)
    if not saved.values:
        raise ValueError(f"there is no run {run_id}")
    if not saved.next:  # already finished
        return RunState(**saved.values)
    row = deps.store.get(run_id)
    if not row or not row["decision"]:
        raise ValueError(f"run {run_id} is not approved yet")
    step = None
    if saved.next == ("approve",):
        step = Command(resume=row["decision"])
    else:  # posting stopped part way, and the maintainer may have changed their mind since
        app.update_state(config, decided(row["decision"]), as_node="approve")
    return RunState(**app.invoke(step, config))
