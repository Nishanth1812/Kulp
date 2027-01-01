import json
import subprocess
import sys

import pytest

from kulp.models import Decision
from kulp.services import store
from kulp.services.store import Store, dumps
from tests.fixtures.fakes import MemoryStore

APPROVE = Decision(action="approve", comment="c")


class FakeConnection:
    """Records what was asked of the database."""

    def __init__(self):
        self.sql, self.params, self.opened, self.closed = "", (), None, 0
        self.rowcount, self.row = 1, None
        self.asked: list[str] = []

    def connect(self, url, **options):
        self.opened = (url, options)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.closed += 1

    def execute(self, sql, params=()):
        self.sql, self.params = " ".join(sql.split()), params
        self.asked.append(self.sql)
        return self

    def fetchone(self):
        return self.row

    def transaction(self):
        self.transactions = getattr(self, "transactions", 0) + 1
        return self


@pytest.fixture
def db(monkeypatch):
    connection = FakeConnection()
    monkeypatch.setattr(store.psycopg, "connect", connection.connect)
    return connection


def test_each_call_has_its_own_connection_that_a_pooler_can_serve(db):
    Store("postgres://x").mark("r", "posted")
    url, options = db.opened
    assert url == "postgres://x" and db.closed == 1
    assert options["autocommit"] is True and options["prepare_threshold"] is None and options["connect_timeout"] == 10


@pytest.mark.parametrize("action,status", [("approve", "approved"), ("reject", "rejected")])
def test_decide_is_guarded_by_status(db, action, status):
    assert Store("u").decide("r", Decision(action=action, comment="c")) is True
    assert "WHERE id = %s AND status = 'awaiting_approval'" in db.sql
    assert db.params[0] == status and db.params[1].obj["action"] == action and db.params[2] == "r"


def test_a_second_decision_is_refused(db):
    db.rowcount = 0  # the guard matched nothing
    assert Store("u").decide("r", APPROVE) is False


@pytest.mark.parametrize("rowcount", [1, 0])
def test_a_comment_is_saved_only_while_waiting(db, rowcount):
    db.rowcount = rowcount
    assert Store("u").save_comment("r", "hello") is bool(rowcount)
    assert "status = 'awaiting_approval'" in db.sql and db.params[0].obj == "hello" and db.params[1] == "r"


def test_publish_does_not_overwrite(db):
    Store("u").publish("r", {"a": 1})
    assert "ON CONFLICT (id) DO NOTHING" in db.sql and "'awaiting_approval'" in db.sql
    assert db.params[0] == "r" and db.params[1].obj == {"a": 1}


def test_get_hands_back_the_row_or_nothing(db):
    assert Store("u").get("r") is None and db.params == ("r",)
    db.row = {"id": "r", "status": "posted"}
    assert Store("u").get("r") == db.row


def test_a_posted_run_is_never_reopened(db):
    Store("u").reopen("r")
    assert "status = 'approved'" in db.sql and "decision = NULL" in db.sql  # nor a rejected one


def test_reopening_keeps_why(db):
    Store("u").reopen("r", f"GitHub is down{chr(0)}")
    assert "jsonb_set(payload, '{problem}', %s)" in db.sql and db.params[1] == "r"
    assert db.params[0].dumps(db.params[0].obj) == '"GitHub is down"'


def test_mark_sets_the_status_and_the_address(db):
    Store("u").mark("r", "posted", "https://x/1")
    assert "status = 'approved'" in db.sql
    assert db.params == ("posted", "https://x/1", "r")


def test_the_tables_can_be_created_twice(db):
    Store("u").create_schema()
    assert [sql.partition(" (")[0] for sql in db.asked] == [
        "CREATE TABLE IF NOT EXISTS kulp_runs",
        "CREATE TABLE IF NOT EXISTS kulp_sign_ins",
        "ALTER TABLE kulp_runs DROP CONSTRAINT IF EXISTS kulp_runs_status, ADD CONSTRAINT kulp_runs_status CHECK",
    ]


def test_a_sign_in_is_counted_in_one_statement(db):
    db.row = {"tries": 3}
    assert Store("u").sign_in_tries("203.0.113.9") == 3
    # one statement, so that guesses sent all at once are still each counted
    assert len(db.asked) == 2 and "DELETE FROM kulp_sign_ins" in db.asked[0]
    assert "ON CONFLICT (address) DO UPDATE" in db.sql and db.sql.endswith("RETURNING tries")
    assert "interval '15 minutes'" in db.sql and db.params == ("203.0.113.9",)


def test_forgetting_an_address_also_clears_the_old_ones(db):
    Store("u").forget_sign_ins("203.0.113.9")
    assert db.sql.startswith("DELETE FROM kulp_sign_ins WHERE address = %s OR since < ")
    assert db.params == ("203.0.113.9",)


def test_a_database_that_cannot_be_reached_is_an_error(monkeypatch):
    def refuse(url, **options):
        raise store.psycopg.OperationalError("connection refused")

    monkeypatch.setattr(store.psycopg, "connect", refuse)
    with pytest.raises(store.psycopg.OperationalError):
        Store("u").get("r")


def test_text_postgres_would_refuse_is_cleaned():
    half = chr(0xDCFF)  # half of a surrogate pair
    value = {f"k{chr(0)}": [f"a{chr(0)}b", half, ("é", 1, None, True, 1.5)]}
    assert json.loads(dumps(value)) == {"k": ["ab", "?", ["é", 1, None, True, 1.5]]}


def test_the_store_needs_nothing_from_the_agent_extra():
    code = (
        "import sys, kulp.services.store\n"
        "print([m for m in ('langgraph', 'openai', 'mcp', 'langfuse', 'psycopg_pool') if m in sys.modules])"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"


def test_the_memory_store_keeps_the_same_rules():
    memory, payload = MemoryStore(), {"comment": "draft"}
    memory.publish("r", payload)
    memory.publish("r", {"comment": "other"})
    payload["comment"] = "changed afterwards"
    assert memory.get("r") == {
        "id": "r", "status": "awaiting_approval", "payload": {"comment": "draft"}, "decision": None, "url": ""
    }  # fmt: skip
    assert memory.save_comment("r", "edited") and memory.decide("r", APPROVE)
    assert not memory.decide("r", APPROVE) and not memory.save_comment("r", "late")
    row = memory.get("r")
    assert (row["status"], row["payload"]["comment"], row["decision"]["action"]) == ("approved", "edited", "approve")
    memory.reopen("r")
    assert (memory.get("r")["status"], memory.get("r")["decision"]) == ("awaiting_approval", None)
    memory.decide("r", APPROVE)
    memory.mark("r", "posted", "https://x/1")
    memory.reopen("r")
    assert (memory.get("r")["status"], memory.get("r")["url"]) == ("posted", "https://x/1")
    assert memory.get("missing") is None and not memory.decide("missing", APPROVE)


def test_only_one_holds_a_database_lock_until_its_block_ends(db):
    with Store("u").only_one("r"):
        # a lock that ends with the transaction works behind a connection pooler too
        assert db.sql == "SELECT pg_advisory_xact_lock(hashtext(%s))" and db.params == ("r",)
        assert db.transactions == 1 and db.closed == 0
    assert db.closed >= 1
