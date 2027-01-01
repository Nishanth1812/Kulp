"""The table of runs waiting for, or past, a maintainer's decision. It is all the web page reads and writes."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from kulp.models import Decision

# No prepared statements: free hosts put a connection pooler in front, which cannot keep them.
CONNECTION = {"autocommit": True, "prepare_threshold": None, "row_factory": dict_row, "connect_timeout": 10}

SCHEMA = """
CREATE TABLE IF NOT EXISTS kulp_runs (
    id text PRIMARY KEY,
    status text NOT NULL,
    payload jsonb NOT NULL,
    decision jsonb,
    url text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
)
"""


# Sign-in attempts by address. In the database, because a hosted page keeps nothing in memory between requests.
SIGN_INS = """
CREATE TABLE IF NOT EXISTS kulp_sign_ins (
    address text PRIMARY KEY,
    tries integer NOT NULL,
    since timestamptz NOT NULL
)
"""
_OLD = "now() - interval '15 minutes'"

# Changes to tables made by an earlier version, run in order by `db-setup`. Each must be safe to run again.
MIGRATIONS = (
    # NOT VALID: checks new writes without failing on whatever an old row holds.
    "ALTER TABLE kulp_runs DROP CONSTRAINT IF EXISTS kulp_runs_status, ADD CONSTRAINT kulp_runs_status "
    "CHECK (status IN ('awaiting_approval', 'approved', 'rejected', 'posted')) NOT VALID",
)


def _storable(value: Any) -> Any:
    """Postgres takes neither a NUL nor half a surrogate pair, and test output can hold both."""
    if isinstance(value, str):
        return value.replace("\0", "").encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, dict):
        return {_storable(key): _storable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_storable(item) for item in value]
    return value


def dumps(value: Any) -> str:
    return json.dumps(_storable(value))


def _json(value: Any) -> Jsonb:
    return Jsonb(value, dumps=dumps)


class Store:
    """One connection per call: the web page is short lived, and a run is hours between calls."""

    def __init__(self, database_url: str):
        self._database_url = database_url

    @contextmanager
    def _execute(self, sql: str, params: tuple = ()) -> Iterator[psycopg.Cursor]:
        with psycopg.connect(self._database_url, **CONNECTION) as connection:
            yield connection.execute(sql, params)

    def _change(self, sql: str, params: tuple = ()) -> bool:
        """Whether a row was changed."""
        with self._execute(sql, params) as cursor:
            return cursor.rowcount == 1

    @contextmanager
    def only_one(self, run_id: str) -> Iterator[None]:
        """One holder at a time for a run, across processes. The database lets go if the process dies."""
        with psycopg.connect(self._database_url, **CONNECTION) as connection, connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (run_id,))
            yield

    def create_schema(self) -> None:
        self._change(SCHEMA)
        self._change(SIGN_INS)
        for change in MIGRATIONS:
            self._change(change)

    def sign_in_tries(self, address: str) -> int:
        """Count one more attempt from `address`, and say how many it has made in the last 15 minutes or so."""
        self._change(f"DELETE FROM kulp_sign_ins WHERE since < {_OLD}")
        sql = (
            "INSERT INTO kulp_sign_ins AS seen (address, tries, since) VALUES (%s, 1, now()) "
            "ON CONFLICT (address) DO UPDATE SET "
            f"tries = CASE WHEN seen.since < {_OLD} THEN 1 ELSE seen.tries + 1 END, "
            f"since = CASE WHEN seen.since < {_OLD} THEN now() ELSE seen.since END "
            "RETURNING tries"
        )
        with self._execute(sql, (address,)) as counted:
            return counted.fetchone()["tries"]

    def forget_sign_ins(self, address: str) -> None:
        self._change(f"DELETE FROM kulp_sign_ins WHERE address = %s OR since < {_OLD}", (address,))

    def publish(self, run_id: str, payload: dict) -> None:
        self._change(
            "INSERT INTO kulp_runs (id, status, payload) VALUES (%s, 'awaiting_approval', %s) "
            "ON CONFLICT (id) DO NOTHING",  # a step run twice must not undo what the maintainer edited
            (run_id, _json(payload)),
        )

    def get(self, run_id: str) -> dict | None:
        with self._execute("SELECT id, status, payload, decision, url FROM kulp_runs WHERE id = %s", (run_id,)) as found:
            return found.fetchone()

    def waiting(self) -> list[dict]:
        """The newest runs nobody has decided yet."""
        sql = (
            "SELECT id, payload->>'repo' AS repo, payload->>'issue_number' AS issue_number, "
            "payload->>'title' AS title FROM kulp_runs WHERE status = 'awaiting_approval' "
            "ORDER BY created_at DESC LIMIT 50"
        )
        with self._execute(sql) as found:
            return found.fetchall()

    def save_comment(self, run_id: str, comment: str) -> bool:
        return self._change(
            "UPDATE kulp_runs SET payload = jsonb_set(payload, '{comment}', %s) "
            "WHERE id = %s AND status = 'awaiting_approval'",
            (_json(comment), run_id),
        )

    def decide(self, run_id: str, decision: Decision) -> bool:
        """False if it was already decided. One statement, so two clicks cannot both win."""
        status = "approved" if decision.action == "approve" else "rejected"
        return self._change(
            "UPDATE kulp_runs SET status = %s, decision = %s WHERE id = %s AND status = 'awaiting_approval'",
            (status, _json(decision.model_dump()), run_id),
        )

    def reopen(self, run_id: str, problem: str = "") -> None:
        """Ask again about an approval that was not carried out. `problem` is why, shown on the review page."""
        self._change(
            "UPDATE kulp_runs SET status = 'awaiting_approval', decision = NULL, "
            "payload = jsonb_set(payload, '{problem}', %s) WHERE id = %s AND status = 'approved'",
            (_json(problem), run_id),
        )

    def mark(self, run_id: str, status: str, url: str = "") -> bool:
        if status == "posted":
            return self._change(
                "UPDATE kulp_runs SET status = %s, url = %s WHERE id = %s AND status = 'approved'",
                (status, url, run_id),
            )
        return self._change("UPDATE kulp_runs SET status = %s, url = %s WHERE id = %s", (status, url, run_id))
