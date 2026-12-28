# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import http.server
import io
import json
import shutil
import sqlite3
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from escape.app import App
from escape.clean import clean
from escape.fetch import FetchError, fetch, main as fetch_main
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
        self.assertTrue(answer["changes"][-1]["place"]["finished"])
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
        pack = Path(folder.name) / "demo"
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
        self.assertEqual([name for name in before if before[name] != after[name]], [("pack", "key")])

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

    def test_actions_over_the_limit_are_left_for_later(self):
        self.app.rate, self.app.burst = 2, 10
        self.b.post("/api/start")
        send = lambda first: self.b.post("/api/exchange", {"since": 0, "actions": [{"id": str(i), "do": "use", "object": "dots"} for i in range(first, first + 8)]})
        now = time.time()
        with mock.patch("time.time", return_value=now):
            self.assertEqual(len(send(0)[1]["results"]), 8)
            self.assertEqual(len(send(8)[1]["results"]), 2)
            self.assertEqual(send(10)[0], 429)
        with mock.patch("time.time", return_value=now + .6):
            # Seven of these were answered before, and only the eighth is new.
            self.assertEqual(len(send(3)[1]["results"]), 8)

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
        self.assertTrue(answer["place"]["finished"])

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
            "also open a view": lambda d, t: d["objects"]["box"]["show"][0]["click"][0].update(goto="room"),
            "bad click": lambda d, t: d["objects"]["box"]["show"][0]["click"][1].update(do="jump", goto="room"),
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

    def test_cleaning_keeps_the_version_in_use_and_the_one_before(self):
        shutil.copytree(DEMO, self.into / "pack")
        made = [install(self.archive(), "pack", self.into).name for _ in range(3)]
        other = install(self.archive(), "other", self.into).name
        (self.into / "pack@mine").mkdir()
        self.assertEqual(len(list(clean(self.into))), 2)
        self.assertEqual({p.name for p in self.into.iterdir()}, {"pack", *made[1:], "other", other, "pack@mine"})
        self.assertEqual((self.into / "pack").resolve().name, made[2])

    def test_broken_pack_and_bad_names_change_nothing(self):
        first = install(self.archive(), "pack", self.into)
        with self.assertRaises(WorldError):
            install(self.archive(leave_out="key.png"), "pack", self.into)
        self.assertEqual({p.name for p in self.into.iterdir()}, {"pack", first.name})
        for name in ("../up", "a/b", "", ".x", "a@b"):
            with self.assertRaises(WorldError):
                install(self.archive(), name, self.into)
        self.assertEqual((self.into / "pack").resolve(), first.resolve())


class UniqueCodeTest(unittest.TestCase):
    def load(self, choices):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        pack = Path(folder.name) / "pack"
        shutil.copytree(DEMO, pack)
        data = json.loads((pack / "world.json").read_text())
        for key in "abc":
            data["objects"]["dots"]["state"][key] = 0
            data["random"][f"dots.{key}"] = choices
        lock = next(rule for rule in data["rules"] if rule["do"] == "enter")
        lock.update(value="{dots.a}{dots.b}{dots.c}", unique=True)
        (pack / "world.json").write_text(json.dumps(data))
        return World(pack)

    def test_no_digit_comes_twice(self):
        world = self.load([1, 2, 3])
        rolls = [world.new_state()["objects"]["dots"] for _ in range(200)]
        codes = {f"{dots['a']}{dots['b']}{dots['c']}" for dots in rolls}
        self.assertEqual(codes, {"123", "132", "213", "231", "312", "321"})

    def test_impossible_codes_are_refused(self):
        with self.assertRaisesRegex(WorldError, "different digits"):
            self.load([1, 2])


class LeanTest(unittest.TestCase):
    def load(self, change):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        pack = Path(folder.name) / "pack"
        shutil.copytree(DEMO, pack)
        data = json.loads((pack / "world.json").read_text())
        change(data, data["objects"]["pillar"]["show"][0])
        (pack / "world.json").write_text(json.dumps(data))
        return World(pack)

    def test_browser_learns_how_things_move(self):
        world = self.load(lambda d, show: show.update(home="dots.n", at=[0, 1]))
        state = world.new_state()
        objects, views = world.visible(state, str)
        show = objects["pillar"]["show"][0]
        self.assertEqual(show["lean"], {"slide": -45, "home": state["objects"]["dots"]["n"]})
        self.assertEqual((show["at"], views["room"]["lean"]["steps"]), ([0, 1], 2))
        self.assertNotIn("lean", objects["door"]["show"][0])

    def test_mistakes_are_refused(self):
        for change in (lambda d, show: show.update(at=[3]),
                       lambda d, show: show.update(home="dots.nothing"),
                       lambda d, show: show.update(home="box.open"),
                       lambda d, show: show.update(home=1.5),
                       lambda d, show: show.update(lean={"slide": "far"}),
                       lambda d, show: show.update(lean={"jump": 1}),
                       lambda d, show: d["views"]["room"].pop("lean"),
                       lambda d, show: d["views"]["room"].update(lean={"steps": 2}),
                       lambda d, show: d["views"]["room"]["lean"].update(tilt="much"),
                       lambda d, show: d["views"]["room"].update(lean={"steps": 0, "center": [1, 1]})):
            with self.assertRaises(WorldError):
                self.load(change)


class TravelTest(unittest.TestCase):
    """Two copies of the demo: its door leads to a hall, where a lamp arrives with the player and the door leads back."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.packs, self.db = Path(self.tmp.name), Path(self.tmp.name) / "test.sqlite3"
        for name in ("room", "hall"):
            shutil.copytree(DEMO, self.packs / name)
        self.edit("room", lambda d, t: self.door(d).update(then=[{"travel": "hall", "arrive": "with_lamp"}]))

        def hall(data, texts):
            data["size"] = [1280, 800]
            data["objects"]["lamp"] = {"location": "gone", "icon": data["objects"]["key"]["icon"]}
            data["arrivals"] = {"with_lamp": {"then": [{"move": "lamp", "to": "inventory"}], "say": "arrive.lamp"}}
            data["rules"].insert(0, {"do": "use", "object": "dots", "then": [{"travel": "room"}], "say": "bye"})
            texts.update({"name.lamp": "lamp", "arrive.lamp": "You still hold the lamp.", "bye": "Bye.", "title": "The hall"})
        self.edit("hall", hall)
        self.open()
        self.b.post("/api/start")

    @staticmethod
    def door(data):
        return next(r for r in data["rules"] if {"finish": True} in r.get("then", []))

    def edit(self, name, change):
        data, texts = (json.loads((self.packs / name / f).read_text()) for f in ("world.json", "texts.en.json"))
        change(data, texts)
        (self.packs / name / "world.json").write_text(json.dumps(data))
        (self.packs / name / "texts.en.json").write_text(json.dumps(texts))

    def open(self):
        self.app = App(self.packs / "room", self.db)
        self.app.rate, self.app.burst = 1000, 1000
        self.b = Browser(self.app, **({"HTTP_COOKIE": self.b.cookie} if hasattr(self, "b") else {}))
        self.b.cookie = self.b.env.pop("HTTP_COOKIE", "")

    solve, code = AppTest.solve, AppTest.code

    def test_travel_brings_the_item_and_leaves_the_rest(self):
        start = self.b.post("/api/start")[1]
        self.assertEqual(start["place"]["name"], "room")
        answer = self.solve()[1]
        self.assertTrue(answer["results"][0]["say"].endswith("You still hold the lamp."))
        world, place = start["world"], start["place"]
        for change in answer["changes"]:
            place = change.get("place", place)
            if "object" in change:
                world[change["object"]] = change["set"]
        fresh = self.b.post("/api/exchange", {"since": -1})[1]
        self.assertEqual({k: v for k, v in world.items() if v}, fresh["world"])
        self.assertEqual((place, place["size"], place["texts"]["title"]), (fresh["place"], [1280, 800], "The hall"))
        self.assertEqual([n for n, o in fresh["world"].items() if o["location"] == "inventory"], ["lamp"])
        for shown in fresh["world"].values():
            for show in shown.get("show", []):
                for url in show.get("image", {}).get("frames", []):
                    self.assertEqual(self.b.request("GET", f"/{url}")[0], 200)

    def test_worlds_keep_their_state(self):
        self.solve()
        back = self.b.act("use", "dots")[1]
        self.assertTrue(back["results"][0]["say"].startswith("Bye. "))
        self.assertEqual(self.b.post("/api/exchange", {"since": -1})[1]["place"]["name"], "room")
        self.b.act("use", "door")   # still unlocked
        self.assertEqual(self.b.post("/api/exchange", {"since": -1})[1]["place"]["name"], "hall")

    def test_restart_begins_in_the_first_world(self):
        self.solve()
        self.assertEqual(self.b.post("/api/restart")[1]["place"]["name"], "room")

    def test_clicks_meant_for_the_old_world_are_ignored(self):
        self.b.act("enter", "box", value=self.code())
        self.b.act("take", "key")
        self.b.act("combine", "key", target="door")
        answer = self.b.post("/api/exchange", {"since": 0, "actions": [
            {"id": "x", "do": "use", "object": "door"}, {"id": "y", "do": "use", "object": "dots"}]})[1]
        self.assertEqual(answer["results"][1], {"id": "y", "ok": False, "say": ""})
        self.assertEqual(self.b.post("/api/exchange", {"since": -1})[1]["place"]["name"], "hall")

    def test_game_goes_on_after_a_change_to_a_world(self):
        self.solve()
        self.edit("hall", lambda d, t: t.update({"title": "The big hall"}))
        self.open()
        self.assertEqual(self.b.post("/api/start")[1]["place"]["texts"]["title"], "The big hall")
        self.edit("room", lambda d, t: d["objects"]["box"]["state"].update(colour="red"))
        self.open()
        self.assertEqual(self.b.post("/api/start")[1]["place"]["name"], "room")

    def test_journeys_that_lead_nowhere_are_refused(self):
        for effect in ({"travel": "attic"}, {"travel": "hall", "arrive": "nobody"}, {"travel": "../hall"}):
            self.edit("room", lambda d, t: next(r for r in d["rules"] if any("travel" in e for e in r.get("then", []))).update(then=[effect]))
            with self.assertRaises(WorldError):
                self.open()


class FetchTest(unittest.TestCase):
    """Fetches from a small stand-in for GitHub, which redirects to a download address like the real one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.into, self.repo = Path(self.tmp.name) / "worlds", Path(self.tmp.name) / "repo"
        self.into.mkdir()
        shutil.copytree(DEMO, self.repo / "demo")
        (self.repo / "README.md").write_text("Not a pack")
        self.seen, self.outages, self.delay = [], 0, 0
        test = self

        class GitHub(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                test.seen.append((self.path, self.headers.get("Authorization")))
                if test.outages:
                    test.outages -= 1
                    self.send_error(503)
                    return
                if self.path.startswith("/repos/"):
                    known = self.path.startswith("/repos/me/worlds/tarball") and self.headers.get("Authorization") == "Bearer secret"
                    self.send_response(302 if known else 404)
                    self.send_header("Location", "/download")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                time.sleep(test.delay)
                with tarfile.open(fileobj=self.wfile, mode="w|gz") as tar:
                    tar.add(test.repo, "me-worlds-abc123")

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitHub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.api = f"http://127.0.0.1:{server.server_port}"

    def fetch(self, repository="me/worlds", branch="", token="secret", need=""):
        return list(fetch(repository, branch, token, self.into, need, self.api, waits=(0,)))

    def test_installs_only_what_has_changed(self):
        self.assertIn("demo: installed", self.fetch()[0])
        self.assertEqual(World(self.into / "demo").data["start"], World(DEMO).data["start"])
        self.assertEqual(self.fetch(branch="feature/x"), ["demo: unchanged"])
        self.assertEqual(self.seen[2][0], "/repos/me/worlds/tarball/feature/x")
        with (self.repo / "demo" / "texts.en.json").open("a") as f:
            f.write("\n")
        self.assertIn("demo: installed", self.fetch()[0])
        self.assertEqual(len(list(self.into.glob("demo@*"))), 2)
        self.assertEqual(list(self.into.glob(".incoming-*")), [])

    def test_download_address_does_not_get_the_token(self):
        self.fetch()
        self.assertEqual(self.seen, [("/repos/me/worlds/tarball", "Bearer secret"), ("/download", None)])

    def test_failures_leave_the_packs_alone(self):
        self.fetch()
        before = (self.into / "demo").resolve()
        for wrong in ({"token": "bad"}, {"repository": "me/other"}, {"repository": "../x/y"}, {"token": "a\nb"}):
            with self.assertRaises(FetchError) as caught:
                self.fetch(**wrong)
            self.assertNotIn("a\nb", str(caught.exception))
        self.api = "http://127.0.0.1:9"
        with self.assertRaises(FetchError):
            self.fetch()
        self.assertEqual((self.into / "demo").resolve(), before)

    def test_tries_again_after_a_passing_problem(self):
        self.outages = 1
        self.assertIn("demo: installed", self.fetch()[0])
        self.outages = 2
        with self.assertRaises(FetchError):
            self.fetch()

    def test_pack_with_links_to_the_outside_is_refused(self):
        (self.repo / "demo" / "images" / "key.png").rename(self.repo / "key.png")
        (self.repo / "demo" / "images" / "key.png").symlink_to("../../key.png")
        (self.repo / "twin").symlink_to("demo")
        self.assertEqual(["refused" in line for line in self.fetch()], [True, True])

    def test_slow_download_does_not_hold_up_the_game(self):
        self.fetch()
        self.delay = 3
        for need, code in (("demo", None), ("other", 1)):
            out, begin = io.StringIO(), time.time()
            with (mock.patch("escape.fetch.TIME_LIMIT", 1), mock.patch("sys.argv", ["fetch", "me/worlds", f"--into={self.into}", f"--need={need}"]),
                  mock.patch.dict("os.environ", ESCAPE_GITHUB_TOKEN="secret"),
                  mock.patch("escape.fetch.fetch.__defaults__", ("", self.api, ())), contextlib.redirect_stdout(out)):
                if code:
                    self.assertRaises(SystemExit, fetch_main)
                else:
                    fetch_main()
            self.assertIn("took longer", out.getvalue())
            self.assertLess(time.time() - begin, 2.5)
            self.assertEqual(list(self.into.glob(".incoming-*")), [])

    def test_connected_packs_change_together_or_not_at_all(self):
        self.fetch(need="demo")
        shutil.copytree(DEMO, self.repo / "hall")
        data = json.loads((DEMO / "world.json").read_text())
        data["rules"][0]["then"] = [{"travel": "hall"}]
        (self.repo / "demo" / "world.json").write_text(json.dumps(data))
        self.assertEqual(len([line for line in self.fetch(need="demo") if "installed" in line]), 2)
        before = (self.into / "demo").resolve()
        data["rules"][0]["then"] = [{"travel": "attic"}]
        (self.repo / "demo" / "world.json").write_text(json.dumps(data))
        with self.assertRaisesRegex(FetchError, "attic"):
            self.fetch(need="demo")
        self.assertEqual((self.into / "demo").resolve(), before)
        # The hall is a sound pack, but its picture would be missing after the move.
        data["rules"][0]["then"] = [{"travel": "hall"}]
        data["rules"][0].pop("say", None)
        (self.repo / "demo" / "world.json").write_text(json.dumps(data))
        (self.repo / "hall" / "images" / "key.png").rename(self.repo / "key.png")
        (self.repo / "hall" / "images" / "key.png").symlink_to("../../key.png")
        with self.assertRaisesRegex(FetchError, "link"):
            self.fetch(need="demo")
        self.assertEqual((self.into / "demo").resolve(), before)

    def test_needed_pack_is_installed_last(self):
        shutil.copytree(DEMO, self.repo / "hall")
        self.assertEqual([line.split(":")[0] for line in self.fetch(need="demo")], ["hall", "demo"])

    def test_broken_pack_does_not_stop_the_others(self):
        shutil.copytree(DEMO, self.repo / "broken")
        (self.repo / "broken" / "world.json").write_text("{}")
        broken, demo = self.fetch()
        self.assertIn("broken: refused", broken)
        self.assertIn("demo: installed", demo)
        self.assertFalse((self.into / "broken").exists())


if __name__ == "__main__":
    unittest.main()
