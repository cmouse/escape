# SPDX-License-Identifier: AGPL-3.0-only
"""The web application: a plain WSGI app, so any Python web server can run it."""
import hashlib
import hmac
import ipaddress
import json
import math
import mimetypes
import time
from http import HTTPStatus
from pathlib import Path

from .game import Game
from .store import Store

STATIC = Path(__file__).parent / "static"
COOKIE = "playthrough"
MAX_BODY = 16 * 1024
KEEP_CHANGES = 200    # a browser further behind than this gets the whole world
KEEP_ACTIONS = 50     # ids remembered to recognise repeated requests
KEEP_SECONDS = 48 * 3600   # a game is deleted this long after the last action


class Refused(Exception):
    def __init__(self, status, message, wait=None):
        super().__init__(message)
        self.status, self.message, self.wait = status, message, wait


class App:
    # Rate limits
    rate = 5.0              # actions per second, per playthrough; a request without any counts as one
    burst = 20
    actions_per_exchange = 10
    wrong_per_minute = 5    # wrong answers per lock
    new_per_hour = 10       # new playthroughs per IP address

    def __init__(self, world_folder, database, source_url="", https=False, proxies=0):
        self.game = Game(world_folder)
        self.store = Store(database, KEEP_SECONDS)
        self.source_url, self.https, self.proxies = source_url, https, proxies
        # Image addresses are keyed hashes, so nobody can guess the name of an undiscovered image.
        # The contents count too: a changed picture gets a new address, and browsers do not show an old copy.
        self.assets, self.urls = {}, {}
        for world, name in ((w, n) for w, pack in self.game.worlds.items() for n in pack.sprites):
            file = self.game.worlds[world].folder / "images" / f"{name}.png"
            key = hmac.new(self.store.asset_secret.encode(), name.encode() + b"\0" + file.read_bytes(), hashlib.sha256).hexdigest()[:24]
            self.assets[key] = file
            self.urls[world, name] = f"assets/{key}.png"
        everything = json.dumps([self.game.start, {name: [w.data, w.texts, w.sprites] for name, w in self.game.worlds.items()},
                                 sorted(self.urls.values())], sort_keys=True)
        self.store.use_world(hashlib.sha256(everything.encode()).hexdigest(), self.game.fits)

    # ---- requests -------------------------------------------------------

    def __call__(self, env, start_response):
        headers = [("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "same-origin"),
                   ("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'")]
        env["escape.player"] = self._ip(env)   # for the access log, see start.sh
        try:
            status, kind, body, extra = self._route(env)
        except Refused as no:
            extra = [("Cache-Control", "no-store")]
            answer = {"error": no.message}
            if no.wait is not None:
                extra.append(("Retry-After", str(math.ceil(no.wait))))
                answer["wait"] = round(no.wait, 2)
            status, kind, body = no.status, "application/json", json.dumps(answer).encode()
        headers += extra + [("Content-Type", kind), ("Content-Length", str(len(body)))]
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [b"" if env["REQUEST_METHOD"] == "HEAD" else body]

    def _route(self, env):
        method, path = env["REQUEST_METHOD"], env.get("PATH_INFO") or "/"
        api = {"/api/start": self._start, "/api/exchange": self._exchange, "/api/restart": self._restart}
        if path in api:
            if method != "POST":
                raise Refused(405, "Use POST.")
            answer, extra = api[path](env, self._body(env))
            return 200, "application/json", json.dumps(answer).encode(), [("Cache-Control", "no-store")] + extra
        if path == "/healthz":
            return 200, "text/plain", b"ok", [("Cache-Control", "no-store")]
        if method not in ("GET", "HEAD"):
            raise Refused(405, "Use GET.")
        if path.startswith("/assets/"):
            file = self.assets.get(path[8:].removesuffix(".png"))
            cache = "public, max-age=3600"
        else:
            # Only files directly inside the static folder are served.
            wanted = path[1:] or "index.html"
            file = next((f for f in STATIC.iterdir() if f.name == wanted), None)
            cache = "no-cache"
        if not file or not file.is_file():
            raise Refused(404, "Not found.")
        kind = "text/javascript" if file.suffix == ".js" else mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if kind.startswith("text/"):
            kind += "; charset=utf-8"
        return 200, kind, file.read_bytes(), [("Cache-Control", cache)]

    @staticmethod
    def _body(env):
        # Browsers cannot send JSON across sites without permission, which blocks forged requests.
        if env.get("CONTENT_TYPE", "").split(";")[0].strip() != "application/json":
            raise Refused(415, "Send JSON.")
        try:
            length = int(env.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            raise Refused(413, "Request too large.")
        try:
            body = json.loads(env["wsgi.input"].read(length) or b"{}")
        except (ValueError, RecursionError):
            body = None
        if not isinstance(body, dict):
            raise Refused(400, "Not a JSON object.")
        return body

    @staticmethod
    def _token(env):
        # Read by hand: the standard parser gives up when another site on the domain sets an unusual cookie.
        for part in env.get("HTTP_COOKIE", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                return value
        return None

    def _ip(self, env):
        """The player's address. Each trusted proxy adds one entry at the end of X-Forwarded-For."""
        chain = [part.strip() for part in env.get("HTTP_X_FORWARDED_FOR", "").split(",")]
        if self.proxies and len(chain) >= self.proxies:
            try:
                return str(ipaddress.ip_address(chain[-self.proxies].partition("%")[0]))
            except ValueError:
                pass
        return env.get("REMOTE_ADDR", "")

    # ---- the API --------------------------------------------------------

    def _snapshot(self, state, revision):
        world, views = self.game.visible(state, lambda *picture: self.urls[picture])
        return {"revision": revision, "place": self.game.place(state), "world": world, "views": views}

    def _start(self, env, body):
        """Resume the playthrough named by the cookie, or begin a new one."""
        extra, wait = [], 0
        with self.store.transaction() as db:
            row = self.store.find(db, self._token(env))
            if row:
                state, revision = json.loads(row["state"]), row["revision"]
                _, wait = self.store.spend(db, row, self.rate, self.burst)
            else:
                ip = self._ip(env)
                if self.store.created_lately(db, ip, 3600) >= self.new_per_hour:
                    raise Refused(429, "Too many new games from this address.", 600)
                state, revision = self.game.new_state(), 0
                token = self.store.create(db, state, ip, self.burst)
                extra.append(self._cookie(token))
        if wait:
            raise Refused(429, "Too fast.", wait)
        return {**self._snapshot(state, revision), "source": self.source_url, "limits": {"actions": self.actions_per_exchange}}, extra

    def _cookie(self, token):
        """The browser keeps the token exactly as long as the server keeps the game."""
        return ("Set-Cookie", f"{COOKIE}={token}; Path=/; Max-Age={KEEP_SECONDS}; HttpOnly; SameSite=Strict"
                + ("; Secure" if self.https else ""))

    def _playthrough(self, db, env):
        row = self.store.find(db, self._token(env))
        if not row:
            raise Refused(401, "No playthrough. Start again.")
        return row

    def _exchange(self, env, body):
        actions, since = body.get("actions", []), body.get("since")
        if not isinstance(actions, list) or len(actions) > self.actions_per_exchange:
            raise Refused(400, f"Send at most {self.actions_per_exchange} actions.")
        for action in actions:
            if not isinstance(action, dict) or not all(isinstance(v, str) and len(v) <= 64 and v.isascii() for v in action.values()) or not action.get("id"):
                raise Refused(400, "Malformed action.")
        with self.store.transaction() as db:
            row = self._playthrough(db, env)
            # Actions that were applied before are only repeated for their answer, so they are free.
            fresh = sum(not self._done(db, row["id"], action) for action in actions)
            allowed, wait = self.store.spend(db, row, self.rate, self.burst, max(1, fresh))
            if not wait:
                answer = self._apply(db, row, actions, since, allowed)
                if actions:
                    self.store.touch(db, row["id"])
        # Raised outside the transaction so that the bucket is saved.
        if wait:
            raise Refused(429, "Too fast.", wait)
        return answer, [self._cookie(self._token(env))] if actions else []

    @staticmethod
    def _done(db, pid, action):
        return db.execute("SELECT result FROM action WHERE playthrough=? AND id=?", (pid, action["id"])).fetchone()

    def _apply(self, db, row, actions, since, allowed):
        pid, revision, state, results = row["id"], row["revision"], json.loads(row["state"]), []
        begun_in = state["world"]
        for action in actions:
            done = self._done(db, pid, action)
            if done:
                results.append(json.loads(done["result"]))
                continue
            # Whatever was clicked before the browser heard about the journey was meant for the world left behind.
            left = state["world"] != begun_in
            if not allowed and not left:
                break   # over the limit: the browser sends the rest again
            allowed -= not left
            before = self._snapshot(state, 0)
            result = {"id": action["id"], **({"ok": False, "say": ""} if left else self._act(db, pid, state, action))}
            after = self._snapshot(state, 0)
            changes = [{"object": name, "set": after["world"].get(name)} for name in {**before["world"], **after["world"]}
                       if before["world"].get(name) != after["world"].get(name)]
            changes += [{key: after[key]} for key in ("views", "place") if after[key] != before[key]]
            for change in changes:
                revision += 1
                db.execute("INSERT INTO change VALUES(?,?,?)", (pid, revision, json.dumps({"rev": revision, **change})))
            db.execute("INSERT INTO action(playthrough, id, result) VALUES(?,?,?)", (pid, action["id"], json.dumps(result)))
            results.append(result)
        first = max(row["first_revision"], revision - KEEP_CHANGES)
        db.execute("UPDATE playthrough SET state=?, revision=?, first_revision=? WHERE id=?", (json.dumps(state), revision, first, pid))
        self.store.trim(db, pid, first, KEEP_ACTIONS)
        if not isinstance(since, int) or not first <= since <= revision:
            return {"results": results, **self._snapshot(state, revision)}
        rows = db.execute("SELECT body FROM change WHERE playthrough=? AND revision>? ORDER BY revision", (pid, since))
        return {"results": results, "revision": revision, "changes": [json.loads(r["body"]) for r in rows]}

    def _act(self, db, pid, state, action):
        lock = f"{state['world']}/{action.get('object', '')}"
        guess = action.get("do") == "enter"
        if guess and self.store.wrong_lately(db, pid, lock, 60) >= self.wrong_per_minute:
            return {"ok": False, "say": self.game.here(state)[0].texts["default.wait"]}
        ok, say = self.game.act(state, action)
        if guess and not ok:
            db.execute("INSERT INTO wrong_answer VALUES(?,?,?)", (pid, lock, time.time()))
        return {"ok": ok, "say": say}

    def _restart(self, env, body):
        with self.store.transaction() as db:
            row = self._playthrough(db, env)
            _, wait = self.store.spend(db, row, self.rate, self.burst)
            if not wait:
                state, revision = self.game.new_state(), row["revision"] + 1
                db.execute("UPDATE playthrough SET state=?, revision=?, first_revision=? WHERE id=?",
                           (json.dumps(state), revision, revision, row["id"]))
                self.store.trim(db, row["id"], revision, 0)
                self.store.touch(db, row["id"])
        if wait:
            raise Refused(429, "Too fast.", wait)
        return self._snapshot(state, revision), [self._cookie(self._token(env))]
