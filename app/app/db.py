"""Database access: one psycopg connection per request.

On Vercel every request may run in a fresh serverless function, so a long-lived pool does not help;
use Neon's POOLED connection string in production and let Neon's pooler share connections.
Rows come back as dicts: row["title"].
"""
import psycopg
from flask import current_app, g
from psycopg.rows import dict_row


def get_conn():
    if "conn" not in g:
        g.conn = psycopg.connect(current_app.config["DATABASE_URL"], row_factory=dict_row, autocommit=True)
    return g.conn


def query(sql, params=None, one=False):
    """Run a read query and return a list of dicts (or one dict / None)."""
    with get_conn().cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchone() if one else cur.fetchall()


def close_conn(_exc=None):
    conn = g.pop("conn", None)
    if conn is not None:
        conn.close()


def init_app(app):
    app.teardown_appcontext(close_conn)
