import os
from importlib.resources import files

import psycopg
from psycopg.rows import dict_row


def connect():
    return psycopg.connect(os.environ["INFRAPILOT_DATABASE_URL"], row_factory=dict_row)


def initialize():
    schema = files("infrapilot").joinpath("schema.sql").read_text()
    with connect() as conn:
        conn.execute(schema)
