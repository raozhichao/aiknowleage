"""PostgreSQL adapter for the application's fixed SQL statements."""
import re

import psycopg
from psycopg.rows import dict_row


class Database:
    def __init__(self, dsn):
        self.raw = psycopg.connect(dsn, autocommit=True, row_factory=dict_row, connect_timeout=5)

    @property
    def in_transaction(self):
        return self.raw.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS

    def close(self):
        self.raw.close()

    def executescript(self, schema):
        schema = schema.replace(" COLLATE NOCASE", "")
        schema = re.sub(r"\bid INTEGER PRIMARY KEY", "id SERIAL PRIMARY KEY", schema)
        schema = schema.replace("CREATE VIEW IF NOT EXISTS", "CREATE OR REPLACE VIEW")
        with self.raw.transaction():
            self.raw.execute(schema)

    def execute(self, sql, args=()):
        if sql == "BEGIN IMMEDIATE":
            self.raw.execute("BEGIN")
            return self.raw.execute("SELECT pg_advisory_xact_lock(81537012)")
        sql = sql.replace("?", "%s").replace("IFNULL(", "COALESCE(")
        sql = sql.replace("group_concat(", "string_agg(").replace(" LIKE ", " ILIKE ")
        if isinstance(args, dict):
            sql = re.sub(r":(user_id|is_admin)\b", r"%(\1)s", sql)
        return self.raw.execute(sql, args)

    def executemany(self, sql, args):
        with self.raw.cursor() as cursor:
            cursor.executemany(sql.replace("?", "%s"), args)
