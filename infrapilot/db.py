import os
from contextlib import contextmanager
from contextvars import ContextVar
from importlib.resources import files

import psycopg
from psycopg.rows import dict_row


active_setup_id = ContextVar("active_preview_setup_id", default=None)


@contextmanager
def bound_worker(setup_id):
    previous = active_setup_id.set(setup_id)
    try:
        yield
    finally:
        active_setup_id.reset(previous)


def authorize_setup(conn, setup_id, *, local=True):
    if setup_id is not None:
        conn.execute("SELECT set_config('infrapilot.preview_setup_id', %s, %s)", (str(setup_id), local))


def require_setup(row):
    if row and row.get("setup_id") is not None and row["setup_id"] != active_setup_id.get():
        raise ValueError("Use the worker registered for this preview setup.")


def connect():
    conn = psycopg.connect(os.environ["INFRAPILOT_DATABASE_URL"], row_factory=dict_row)
    try:
        authorize_setup(conn, active_setup_id.get(), local=False)
    except Exception:
        conn.close()
        raise
    return conn


def initialize():
    schema = files("infrapilot").joinpath("schema.sql").read_text()
    with connect() as conn:
        conn.execute(schema)
