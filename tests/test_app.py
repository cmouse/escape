# SPDX-License-Identifier: AGPL-3.0-only
import io
import json
import shutil
import sqlite3
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from escape.app import App
from escape.install import install
from escape.world import World, WorldError

DEMO = Path(__file__).parent.parent / "worlds" / "demo"


class Browser:
    def __init__(self, app, **env):
        self.app, self.cookie, self.env, self.n = app, "", env, 0

    def request(self, method, path, body=b"", kind="application/json"):
        out = {}
        env = {"REQUEST_METHOD": method, "PATH_INFO": path, "CONTENT_TYPE": kind, "CONTENT_LENGTH": str(len(body)),
               "wsgi.input": io.BytesIO(body), "HTTP_COOKIE": self.cookie, "REMOTE_ADDR": "192.0.2.1", **self.env}
        data = b"".join(self.app(env, lambda status, headers: out.update(status=int(status[:3]), headers=dict(headers))))
        if "Set-Cookie" in out["headers"]:
            self.cookie = out["headers"]["Set-Cookie"].split(";")[0]
        return out["status"], out["headers"], data

    def post(self, path, body=None):
        status, headers, data = self.request("POST", path, json.dumps(body or {}).encode())
        return status, json.loads(data)

    def act(self, do, obj, since=0, **more):
        self.n += 1
        return self.post("/api/exchange", {"since": since, "actions": [{"id": f"a{self.n}", "do": do, "object": obj, **more}]})


class AppTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "test.sqlite3"
        self.app = App(DEMO, self.db)
        self.app.rate, self.app.burst = 1000, 1000
        self.b = Browser(self.app)

    def code(self, browser=None):
        said = (browser or self.b).act("use", "dots")[1]["results"][0]["say"]
        return "".join(c for c in said if c.isdigit())

    def solve(self):
        self.b.act("enter", "box", value=self.code())
        self.b.act("take", "key")
        self.b.act("combine", "key", target="door")
        return self.b.act("use", "door")

    def test_play_to_the_end(self):
        self.b.post("/api/start")
        status, answer = self.solve()
        self.assertEqual(status, 200)
        self.assertTrue(answer["changes"][-1]["finished"])
        self.assertEqual([c["rev"] for c in answer["changes"]], list(range(1, answer["revision"] + 1)))

    def test_changes_rebuild_the_same_world_as_a_snapshot(self):
        world = self.b.post("/api/start")[1]["world"]
        for change in self.solve()[1]["changes"]:
            if change.get("set"):
                world[change["object"]] = change["set"]
            elif "object" in change:
                world.pop(change["object"], None)
        self.assertEqual(world, self.b.post("/api/start")[1]["world"])

    def test_progress_survives_a_server_restart(self):
        self.b.post("/api/start")
        self.b.act("enter", "box", value=self.code())
        self.b.app = App(DEMO, self.db)
        answer = self.b.post("/api/start")[1]
        self.assertIn("key", answer["world"])

    def reopen_with(self, change):
        """Restart the server with a changed copy of the demo world."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        pack = Path(folder.name) / "pack"
        shutil.copytree(DEMO, pack)
        data = json.loads((pack / "world.json").read_text())
        change(data)
        (pack / "world.json").write_text(json.dumps(data))
        self.b.app = App(pack, self.db)

    def test_game_goes_on_in_a_changed_world_that_still_fits(self):
        self.b.post("/api/start")
        self.b.act("enter", "box", value=self.code())
        close = {"actions": [{"id": "close", "do": "use", "object": "box"}]}
        self.b.post("/api/exchange", close)
        revision = self.b.act("use", "box")[1]["revision"]
        self.reopen_with(lambda d: d["objects"]["dots"]["show"][0].update(area=[[0, 0], [9, 0], [9, 9]]))
        answer = self.b.post("/api/exchange", {"since": revision})[1]
        self.assertIn("key", answer["world"])
        self.assertEqual(answer["world"]["dots"]["show"][0]["area"], [[0, 0], [9, 0], [9, 9]])
        # A repeated request from before the change still counts only once.
        self.assertIn("key", self.b.post("/api/exchange", close)[1]["world"])

    def test_changed_picture_gets_a_new_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack"
            shutil.copytree(DEMO, pack)
            before = App(pack, self.db).urls
            with (pack / "images" / "key.png").open("ab") as f:
                f.write(b"x")
            after = App(pack, self.db).urls
        self.assertEqual([name for name in before if before[name] != after[name]], ["key"])

    def test_game_that_no_longer_fits_starts_again(self):
        for change in (lambda d: d["objects"]["box"]["state"].update(colour="red"),
                       lambda d: d["random"].update({"dots.n": [self.other]})):
            self.b = Browser(self.app)
            self.b.post("/api/start")
            code = int(self.code())
            self.other = code % 9 + 1
            self.b.act("enter", "box", value=str(code))
            self.reopen_with(change)
            self.assertEqual(self.b.post("/api/exchange", {"since": 0})[0], 401)
            self.assertNotIn("key", self.b.post("/api/start")[1]["world"])
            self.app = App(DEMO, self.db)
            self.app.rate, self.app.burst = 1000, 1000

    def test_game_lives_48_hours_after_the_last_action(self):
        hour, begin = 3600, time.time()
        at = lambda hours: mock.patch("time.time", return_value=begin + hours * hour)
        self.b.post("/api/start")
        with at(40):
            status, headers, _ = self.b.request("POST", "/api/exchange", b'{"since": 0, "actions": [{"id": "x", "do": "use", "object": "dots"}]}')
            self.assertEqual(status, 200)
            self.assertIn("Max-Age=172800", headers["Set-Cookie"])
        with at(80):
            # Looking without acting works but does not prolong the game.
            status, headers, _ = self.b.request("POST", "/api/exchange", b'{"since": 0}')
            self.assertEqual((status, "Set-Cookie" in headers), (200, False))
        with at(87.9):
            self.assertEqual(self.b.post("/api/exchange", {"since": 0})[0], 200)
        with at(88):
            self.assertEqual(self.b.post("/api/exchange", {"since": 0})[0], 401)
            self.app.store.remove_expired()
        with self.app.store.transaction() as db:
            for table in ("playthrough", "action", "change", "creation"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)

    def test_database_from_an_older_version_is_emptied(self):
        old = self.db.with_name("old.sqlite3")
        db = sqlite3.connect(old)
        db.executescript("CREATE TABLE playthrough(id INTEGER PRIMARY KEY, ip TEXT NOT NULL); INSERT INTO playthrough VALUES(1, 'x');")
        db.close()
        self.b.app = App(DEMO, old)
        self.assertEqual(self.b.post("/api/start")[0], 200)

    def test_hidden_things_stay_hidden(self):
        status, _, data = self.b.request("POST", "/api/start", b"{}")
        self.assertNotIn(b"key", data)
        self.assertNotIn(b"squares", data)
        self.assertFalse(self.b.act("take", "key")[1]["results"][0]["ok"])
        self.assertEqual(self.b.request("GET", "/assets/key.png")[0], 404)

    def test_codes_differ_between_playthroughs(self):
        self.app.new_per_hour = 1000
        codes = set()
        for _ in range(40):
            b = Browser(self.app)
            b.post("/api/start")
            codes.add(self.code(b))
        self.assertGreater(len(codes), 3)

    def test_opened_box_can_be_closed_and_opened_without_the_code(self):
        self.b.post("/api/start")
        self.b.act("enter", "box", value=self.code())
        self.b.act("use", "box")
        self.assertNotIn("key", self.b.post("/api/start")[1]["world"])
        self.b.act("use", "box")
        self.assertIn("key", self.b.post("/api/start")[1]["world"])

    def test_repeated_action_is_applied_once(self):
        self.b.post("/api/start")
        action = {"since": 0, "actions": [{"id": "same", "do": "enter", "object": "box", "value": self.code()}]}
        first, second = self.b.post("/api/exchange", action)[1], self.b.post("/api/exchange", action)[1]
        self.assertEqual(first, second)

    def test_unknown_revision_gets_the_whole_world(self):
        self.b.post("/api/start")
        for since in (None, 99, -1, "0"):
            self.assertIn("world", self.b.post("/api/exchange", {"since": since, "actions": []})[1])

    def test_restart_makes_old_revisions_invalid(self):
        self.b.post("/api/start")
        self.b.act("enter", "box", value=self.code())
        fresh = self.b.post("/api/restart")[1]
        self.assertNotIn("key", fresh["world"])
        self.assertIn("world", self.b.post("/api/exchange", {"since": 0, "actions": []})[1])

    def test_exchange_rate_limit(self):
        self.app.rate, self.app.burst = 2, 5
        self.b.post("/api/start")
        now = time.time()
        with mock.patch("time.time", return_value=now):
            self.assertEqual([self.b.post("/api/exchange", {"since": 0})[0] for _ in range(6)], [200] * 5 + [429])
        with mock.patch("time.time", return_value=now + .6):
            self.assertEqual([self.b.post("/api/exchange", {"since": 0})[0] for _ in range(2)], [200, 429])

    def test_guessing_is_limited(self):
        self.b.post("/api/start")
        code = self.code()
        for _ in range(5):
            self.b.act("enter", "box", value="x")
        self.assertFalse(self.b.act("enter", "box", value=code)[1]["results"][0]["ok"])
        with mock.patch("time.time", return_value=time.time() + 61):
            self.assertTrue(self.b.act("enter", "box", value=code)[1]["results"][0]["ok"])

    def test_new_game_limit_counts_the_real_address(self):
        self.app.new_per_hour, self.app.proxies = 2, 2
        go = lambda chain: Browser(self.app, HTTP_X_FORWARDED_FOR=chain).post("/api/start")[0]
        self.assertEqual([go(f"203.0.113.{i}, 198.51.100.7, 10.0.0.1") for i in range(3)], [200, 200, 429])
        self.assertEqual(go("198.51.100.8, 10.0.0.1"), 200)

    def test_bad_requests(self):
        self.assertEqual(self.b.post("/api/exchange")[0], 401)
        self.b.post("/api/start")
        for body in (b"[]", b"{", b'{"actions": 1}', b'{"actions": [1]}', b'{"actions": [{"do": "use"}]}',
                     b'{"actions": [{"id": "a", "do": {}}]}', b'{"actions": [{"id": "\\ud800"}]}', b'\xff'):
            self.assertEqual(self.b.request("POST", "/api/exchange", body)[0], 400, body)
        self.assertEqual(self.b.request("POST", "/api/exchange", b"{}", "text/plain")[0], 415)
        self.assertEqual(self.b.request("POST", "/api/exchange", b" " * 20000)[0], 413)
        self.assertEqual(self.b.request("GET", "/api/start")[0], 405)
        self.assertEqual(self.b.request("GET", "/../app.py")[0], 404)

    def test_other_cookies_do_not_hide_ours(self):
        self.b.post("/api/start")
        for other in ('pref={"a":1}', "foo[bar]=1", "x", "a b=c", "n\u00e4=1"):
            b = Browser(self.app)
            b.cookie = f"{other}; {self.b.cookie}"
            self.assertEqual(b.post("/api/exchange", {"since": 0})[0], 200, other)

    def test_history_stays_small(self):
        self.b.post("/api/start")
        for _ in range(60):
            self.b.post("/api/exchange", {"since": 0, "actions": [{"id": f"{self.b.n}-{i}", "do": "use", "object": "dots"} for i in range(10)]})
            self.b.n += 1
        with self.app.store.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM action").fetchone()[0], 500)
        with mock.patch("escape.app.KEEP_CHANGES", 1):
            answer = self.solve()[1]
        self.assertIn("world", answer)
        self.assertTrue(answer["finished"])

    def test_restart_and_resume_are_limited_too(self):
        self.app.rate, self.app.burst = 2, 5
        self.b.post("/api/start")
        now = time.time()
        with mock.patch("time.time", return_value=now):
            got = [self.b.post(path)[0] for path in ["/api/restart"] * 3 + ["/api/start"] * 3]
        self.assertEqual(got, [200] * 5 + [429])

    def test_static_files(self):
        for path, kind in (("/", "text/html"), ("/game.js", "text/javascript"), ("/style.css", "text/css"), ("/healthz", "text/plain")):
            status, headers, _ = self.b.request("GET", path)
            self.assertEqual((status, headers["Content-Type"].split(";")[0]), (200, kind))


class PackTest(unittest.TestCase):
    def load(self, change):
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack"
            shutil.copytree(DEMO, pack)
            data, texts = (json.loads((pack / f).read_text()) for f in ("world.json", "texts.en.json"))
            change(data, texts)
            (pack / "world.json").write_text(json.dumps(data))
            (pack / "texts.en.json").write_text(json.dumps(texts))
            return World(pack)

    def test_broken_packs_are_refused_with_the_reason(self):
        for reason, change in {
            "box.opne": lambda d, t: d["rules"][0].update({"if": {"box.opne": False}}),
            "no.such.text": lambda d, t: d["rules"][0].update(say="no.such.text"),
            "box.shut": lambda d, t: d["objects"]["key"].update(visible_if={"box.shut": True}),
            "needs an icon": lambda d, t: d["objects"]["key"].pop("icon"),
            "rules: missing": lambda d, t: d.pop("rules"),
            "dots.m": lambda d, t: d["rules"][0].update(value="{dots.m}"),
            "dots_10": lambda d, t: d["random"]["dots.n"].append(10),
            "no text title": lambda d, t: t.pop("title"),
            "enter needs digits": lambda d, t: d["objects"]["box"]["show"][0]["click"][0].pop("digits"),
            "malformed": lambda d, t: d.update(objects=[]),
        }.items():
            with self.assertRaises(WorldError, msg=reason) as caught:
                self.load(change)
            self.assertIn(reason, str(caught.exception))

    def test_missing_picture_file_is_noticed(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack"
            shutil.copytree(DEMO, pack)
            (pack / "images" / "key.png").unlink()
            with self.assertRaises(WorldError) as caught:
                World(pack)
        self.assertIn("key.png is missing", str(caught.exception))

    def test_a_secret_view_is_not_sent_before_it_can_be_reached(self):
        def add_vault(data, texts):
            data["views"]["vault"] = {"background": "bg_room", "back": "room"}
            data["objects"]["door"]["show"][0]["click"] = [{"if": {"door.open": True}, "goto": "vault"}, {"do": "use"}]
            data["objects"]["dots"]["show"].append({"view": "vault", "area": [[0, 0], [9, 0], [9, 9]]})
        world = self.load(add_vault)
        state = world.new_state()
        self.assertNotIn("vault", json.dumps(world.visible(state, str)))
        state["objects"]["door"]["open"] = True
        self.assertIn("vault", world.visible(state, str)[1])


class InstallTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.into = Path(folder.name)

    def archive(self, leave_out=None):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as tar:
            tar.add(DEMO, ".", filter=lambda m: None if leave_out and m.name.endswith(leave_out) else m)
        out.seek(0)
        return out

    def test_new_version_leaves_the_running_game_alone(self):
        install(self.archive(), "pack", self.into)
        running = World(self.into / "pack")
        second = install(self.archive(), "pack", self.into)
        self.assertNotEqual(running.folder, second.resolve())
        self.assertTrue((running.folder / "world.json").is_file())
        self.assertEqual((self.into / "pack").resolve(), second.resolve())

    def test_plain_folder_is_kept_and_replaced(self):
        shutil.copytree(DEMO, self.into / "pack")
        install(self.archive(), "pack", self.into)
        self.assertTrue((self.into / "pack").is_symlink())
        self.assertEqual(len(list(self.into.glob("pack@before-*"))), 1)

    def test_broken_pack_and_bad_names_change_nothing(self):
        first = install(self.archive(), "pack", self.into)
        with self.assertRaises(WorldError):
            install(self.archive(leave_out="key.png"), "pack", self.into)
        self.assertEqual({p.name for p in self.into.iterdir()}, {"pack", first.name})
        for name in ("../up", "a/b", "", ".x", "a@b"):
            with self.assertRaises(WorldError):
                install(self.archive(), name, self.into)
        self.assertEqual((self.into / "pack").resolve(), first.resolve())


if __name__ == "__main__":
    unittest.main()
