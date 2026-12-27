# SPDX-License-Identifier: AGPL-3.0-only
"""Keeps playthroughs in SQLite. World content never goes in here."""
import contextlib
import hashlib
import json
import secrets
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS setting(name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS playthrough(
  id INTEGER PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, state TEXT NOT NULL,
  revision INTEGER NOT NULL, first_revision INTEGER NOT NULL,
  tokens REAL NOT NULL, tokens_at REAL NOT NULL, ip TEXT NOT NULL,
  created REAL NOT NULL, used REAL NOT NULL);
CREATE TABLE IF NOT EXISTS change(
  playthrough INTEGER NOT NULL REFERENCES playthrough(id) ON DELETE CASCADE,
  revision INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(playthrough, revision)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS action(
  number INTEGER PRIMARY KEY, playthrough INTEGER NOT NULL REFERENCES playthrough(id) ON DELETE CASCADE,
  id TEXT NOT NULL, result TEXT NOT NULL, UNIQUE(playthrough, id));
CREATE TABLE IF NOT EXISTS wrong_answer(
  playthrough INTEGER NOT NULL REFERENCES playthrough(id) ON DELETE CASCADE,
  object TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS creation(ip TEXT NOT NULL, at REAL NOT NULL);
"""


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path):
        self.path = str(path)
        with self.transaction() as db:
            for statement in SCHEMA.split(";"):
                db.execute(statement)
            db.execute("INSERT OR IGNORE INTO setting VALUES('asset_secret', ?)", (secrets.token_hex(16),))
            self.asset_secret = db.execute("SELECT value FROM setting WHERE name='asset_secret'").fetchone()[0]

    def use_world(self, fingerprint):
        """Drop all playthroughs when the world has changed, because their states no longer fit it."""
        with self.transaction() as db:
            old = db.execute("SELECT value FROM setting WHERE name='world'").fetchone()
            if not old or old[0] != fingerprint:
                db.execute("DELETE FROM playthrough")
                db.execute("INSERT OR REPLACE INTO setting VALUES('world', ?)", (fingerprint,))

    @contextlib.contextmanager
    def transaction(self):
        """One write transaction. It is undone completely if anything fails."""
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    @staticmethod
    def find(db, token):
        return db.execute("SELECT * FROM playthrough WHERE token_hash=?", (_hash(token),)).fetchone() if token else None

    @staticmethod
    def created_lately(db, ip, seconds):
        db.execute("DELETE FROM creation WHERE at < ?", (time.time() - seconds,))
        return db.execute("SELECT count(*) FROM creation WHERE ip=?", (ip,)).fetchone()[0]

    @staticmethod
    def create(db, state, ip, burst):
        token, now = secrets.token_urlsafe(24), time.time()
        db.execute("INSERT INTO creation VALUES(?,?)", (ip, now))
        db.execute("INSERT INTO playthrough(token_hash,state,revision,first_revision,tokens,tokens_at,ip,created,used)"
                   " VALUES(?,?,0,0,?,?,?,?,?)", (_hash(token), json.dumps(state), burst, now, ip, now, now))
        return token

    @staticmethod
    def spend(db, row, rate, burst):
        """Take one token from the playthrough's bucket. Returns seconds to wait, 0 when allowed."""
        now = time.time()
        tokens = min(burst, row["tokens"] + max(0, now - row["tokens_at"]) * rate)
        wait = 0 if tokens >= 1 else (1 - tokens) / rate
        db.execute("UPDATE playthrough SET tokens=?, tokens_at=?, used=? WHERE id=?",
                   (tokens if wait else tokens - 1, now, now, row["id"]))
        return wait

    @staticmethod
    def trim(db, pid, first_revision, actions):
        """Forget old history, so that a long or hostile playthrough stays small."""
        db.execute("DELETE FROM change WHERE playthrough=? AND revision<=?", (pid, first_revision))
        db.execute("DELETE FROM action WHERE playthrough=? AND number<=(SELECT number FROM action WHERE playthrough=?"
                   " ORDER BY number DESC LIMIT 1 OFFSET ?)", (pid, pid, actions))

    @staticmethod
    def wrong_lately(db, pid, name, seconds):
        db.execute("DELETE FROM wrong_answer WHERE at < ?", (time.time() - seconds,))
        return db.execute("SELECT count(*) FROM wrong_answer WHERE playthrough=? AND object=?", (pid, name)).fetchone()[0]

    @staticmethod
    def remove_unused(db, seconds):
        db.execute("DELETE FROM playthrough WHERE used < ?", (time.time() - seconds,))
