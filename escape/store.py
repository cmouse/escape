# SPDX-License-Identifier: AGPL-3.0-only
"""Keeps playthroughs in SQLite. World content never goes in here."""
import contextlib
import hashlib
import json
import secrets
import sqlite3
import threading
import time

VERSION = 2     # raise this when SCHEMA or the form of a state changes: games are short-lived, so older ones are dropped
SCHEMA = """
CREATE TABLE IF NOT EXISTS setting(name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS playthrough(
  id INTEGER PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, state TEXT NOT NULL,
  revision INTEGER NOT NULL, first_revision INTEGER NOT NULL,
  tokens REAL NOT NULL, tokens_at REAL NOT NULL, acted REAL NOT NULL);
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
    def __init__(self, path, keep_seconds):
        self.path, self.keep_seconds = str(path), keep_seconds
        with self.transaction() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                for table in ("change", "action", "wrong_answer", "playthrough", "creation", "setting"):
                    db.execute(f"DROP TABLE IF EXISTS {table}")
                db.execute(f"PRAGMA user_version={VERSION}")
            for statement in SCHEMA.split(";"):
                db.execute(statement)
            db.execute("INSERT OR IGNORE INTO setting VALUES('asset_secret', ?)", (secrets.token_hex(16),))
            self.asset_secret = db.execute("SELECT value FROM setting WHERE name='asset_secret'").fetchone()[0]

    def use_world(self, fingerprint, fits):
        """After the world has changed, keep the games whose state still fits it and drop the others."""
        with self.transaction() as db:
            old = db.execute("SELECT value FROM setting WHERE name='world'").fetchone()
            if old and old[0] == fingerprint:
                return
            for row in db.execute("SELECT id, state, revision FROM playthrough").fetchall():
                if fits(json.loads(row["state"])):
                    # The same state may look different now, so the browser must fetch the whole world.
                    db.execute("DELETE FROM change WHERE playthrough=?", (row["id"],))
                    db.execute("UPDATE playthrough SET revision=revision+1, first_revision=revision+1 WHERE id=?", (row["id"],))
                else:
                    db.execute("DELETE FROM playthrough WHERE id=?", (row["id"],))
            db.execute("INSERT OR REPLACE INTO setting VALUES('world', ?)", (fingerprint,))

    def remove_expired(self):
        now = time.time()
        with self.transaction() as db:
            db.execute("DELETE FROM playthrough WHERE acted <= ?", (now - self.keep_seconds,))
            db.execute("DELETE FROM creation WHERE at < ?", (now - 3600,))

    def start_cleaning(self, every=600):
        """Remove expired games in the background, also while nobody plays."""
        def clean():
            while True:
                try:
                    self.remove_expired()
                except sqlite3.Error as err:
                    print(f"Could not remove expired games: {err}", flush=True)
                time.sleep(every)
        threading.Thread(target=clean, daemon=True).start()

    @contextlib.contextmanager
    def transaction(self):
        """One write transaction. It is undone completely if anything fails."""
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def find(self, db, token):
        if not token:
            return None
        return db.execute("SELECT * FROM playthrough WHERE token_hash=? AND acted > ?",
                          (_hash(token), time.time() - self.keep_seconds)).fetchone()

    @staticmethod
    def touch(db, pid):
        """The player acted, so the game's remaining life starts again."""
        db.execute("UPDATE playthrough SET acted=? WHERE id=?", (time.time(), pid))

    @staticmethod
    def created_lately(db, ip, seconds):
        db.execute("DELETE FROM creation WHERE at < ?", (time.time() - seconds,))
        return db.execute("SELECT count(*) FROM creation WHERE ip=?", (ip,)).fetchone()[0]

    @staticmethod
    def create(db, state, ip, burst):
        token, now = secrets.token_urlsafe(24), time.time()
        db.execute("INSERT INTO creation VALUES(?,?)", (ip, now))
        db.execute("INSERT INTO playthrough(token_hash,state,revision,first_revision,tokens,tokens_at,acted)"
                   " VALUES(?,?,0,0,?,?,?)", (_hash(token), json.dumps(state), burst, now, now))
        return token

    @staticmethod
    def spend(db, row, rate, burst, wanted=1):
        """Take up to that many tokens from the playthrough's bucket. Returns how many, and the seconds to wait if none."""
        now = time.time()
        tokens = min(burst, row["tokens"] + max(0, now - row["tokens_at"]) * rate)
        taken = min(wanted, int(tokens))
        db.execute("UPDATE playthrough SET tokens=?, tokens_at=? WHERE id=?", (tokens - taken, now, row["id"]))
        return taken, 0 if taken else (1 - tokens) / rate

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
