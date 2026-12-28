# SPDX-License-Identifier: AGPL-3.0-only
"""Loads a world pack and applies its rules. Knows nothing about any particular game, or about other worlds."""
import copy
import json
import random
import re
from pathlib import Path

FORMAT = 1
VERBS = {"take", "use", "combine", "enter"}
LOCATIONS = {"world", "inventory", "gone"}
PACK_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
REQUIRED_TEXTS = ["title", "intro", "resume", "default.use", "default.take", "default.combine",
                  "default.enter", "default.wait", "default.gone"]
STATE_IN_TEXT = re.compile(r"\{(\w+)\.(\w+)\}")


class WorldError(Exception):
    """The world pack is broken. The message says where."""


class World:
    def __init__(self, folder):
        # Follow links now, so that a running game keeps its version when a newer one is installed.
        self.folder = Path(folder).resolve()
        self.data = self._json("world.json")
        self.texts = self._json("texts.en.json")
        self.sprites = self._json("images/sprites.json")
        self.objects = self.data.get("objects", {})
        self.views = self.data.get("views", {})
        try:
            self._check()
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise WorldError(f"world.json is malformed: {err!r}") from err

    def _json(self, name):
        try:
            data = json.loads((self.folder / name).read_text("utf-8"))
        except (OSError, ValueError) as err:
            raise WorldError(f"{name}: {err}") from err
        if not isinstance(data, dict):
            raise WorldError(f"{name}: must hold a JSON object")
        return data

    def _all_rules(self):
        """Yields (kind, where, rule) for everything in the pack that can change the state."""
        for kind in ("rules", "triggers"):
            for i, rule in enumerate(self.data.get(kind) or []):
                yield kind, f"{kind}[{i}]", rule
        for name, rule in self.data.get("arrivals", {}).items():
            yield "arrivals", f"arrival {name}", rule

    def _all_effects(self):
        return [effect for _, _, rule in self._all_rules() for effect in rule.get("then", [])]

    def travels(self):
        """The effects that take the player to another world."""
        return [effect for effect in self._all_effects() if "travel" in effect]

    # ---- checking -------------------------------------------------------

    def _check(self):
        if self.data.get("format") != FORMAT:
            raise WorldError(f"world.json: format must be {FORMAT}, found {self.data.get('format')!r}")
        problems = []

        def need(ok, message):
            if not ok:
                problems.append(message)

        def need_placeholders(template, where):
            for path in STATE_IN_TEXT.findall(template):
                self._check_condition({".".join(path): None}, where, need)

        need(self.data.get("start") in self.views, "start: no such view")
        need(len(self.data.get("size", [])) == 2, "size: needs a width and a height")
        need(isinstance(self.data.get("rules"), list), "rules: missing")
        for name in REQUIRED_TEXTS:
            need(name in self.texts, f"no text {name}")
        for name, text in self.texts.items():
            need_placeholders(text, f"text {name}")
        carried = {effect["move"] for effect in self._all_effects() if effect.get("to") == "inventory" and "move" in effect}
        for name, view in self.views.items():
            need(view.get("background") in self.sprites, f"view {name}: missing background image")
            for key in ("left", "right", "back"):
                need(view.get(key) is None or view[key] in self.views, f"view {name}: {key} leads to no view")
            if "lean" in view:
                need(view["lean"].get("steps") in range(1, 10), f"view {name}: lean needs steps from 1 to 9")
                need(self._numbers(view["lean"].get("center"), 2), f"view {name}: lean needs a center")
                need(self._numbers([view["lean"].get("tilt", 0)], 1), f"view {name}: bad tilt")
        for picture in self.sprites:
            need((self.folder / "images" / f"{picture}.png").is_file(), f"images: {picture}.png is missing")
        for name, obj in self.objects.items():
            need(name.isascii() and len(name) <= 64, f"object {name}: use at most 64 plain ASCII characters")
            need(f"name.{name}" in self.texts, f"object {name}: no text name.{name}")
            need(obj.get("location", "world") in LOCATIONS, f"object {name}: bad location")
            need("icon" not in obj or obj["icon"] in self.sprites, f"object {name}: missing icon image")
            need("icon" in obj or (name not in carried and obj.get("location") != "inventory"), f"object {name}: needs an icon")
            self._check_condition(obj.get("visible_if"), f"object {name}", need)
            for show in obj.get("show", []):
                need(show.get("view") in self.views, f"object {name}: shown in unknown view")
                self._check_lean(show, f"object {name}", need)
                for variant in show.get("images", []):
                    self._check_condition(variant.get("if"), f"object {name}", need)
                    need(variant.get("always", True) is True, f"object {name}: always can only be true")
                    for frame in variant.get("frames", []):
                        for picture in self._pictures(name, frame, need):
                            need(picture in self.sprites, f"object {name}: missing image {picture}")
                for variant in show.get("click", []):
                    self._check_condition(variant.get("if"), f"object {name}", need)
                    need({"do", "goto"} & variant.keys() and variant.get("do", "use") in VERBS and ("goto" not in variant or variant["goto"] in self.views),
                         f"object {name}: bad click")
                    need(variant.get("do") != "enter" or "goto" not in variant, f"object {name}: enter can't also open a view")
                    need(variant.get("do") != "enter" or variant.get("digits") in list("123456789"), f"object {name}: enter needs digits from 1 to 9")
        for path, choices in self.data.get("random", {}).items():
            self._check_condition({path: None}, "random", need)
            need(isinstance(choices, list) and choices, f"random {path}: needs a list of choices")
        for kind, where, rule in self._all_rules():
            if kind == "rules":
                need(rule.get("do") in VERBS, f"{where}: unknown manipulation")
                need(rule.get("object") in self.objects, f"{where}: unknown object")
                need("target" not in rule or rule["target"] in self.objects, f"{where}: unknown target")
            self._check_condition(rule.get("if"), where, need)
            need_placeholders(rule.get("value", ""), where)
            need(rule.get("unique", False) in (True, False) and ("unique" not in rule or rule.get("do") == "enter" and "value" in rule),
                 f"{where}: unique is true or false, for a rule with a code")
            need("say" not in rule or rule["say"] in self.texts, f"{where}: no text {rule.get('say')}")
            for effect in rule.get("then", []):
                path = effect.get("set") or effect.get("add")
                if path:
                    self._check_condition({path: None}, where, need)
                    need("to" in effect if "set" in effect else len(effect.get("wrap", [])) == 2, f"{where}: incomplete effect")
                elif "move" in effect:
                    need(effect["move"] in self.objects and effect.get("to") in LOCATIONS, f"{where}: bad move")
                elif "travel" in effect:
                    need(kind == "rules", f"{where}: only rules can travel")
                    need(PACK_NAME.fullmatch(effect["travel"]), f"{where}: bad world name")
                else:
                    need(effect.get("finish") is True, f"{where}: unknown effect")
                    need("finished" in self.texts, "no text finished")
        if not problems:
            need(self._roll(random.Random()) is not None, "rules: no roll gives every unique code different digits")
        if problems:
            raise WorldError("world.json has problems:\n  " + "\n  ".join(problems))

    @staticmethod
    def _numbers(values, count):
        return isinstance(values, list) and len(values) == count and all(type(v) in (int, float) for v in values)

    def _check_lean(self, show, where, need):
        steps = self.views.get(show.get("view"), {}).get("lean", {}).get("steps", 0)
        need(steps or not {"lean", "home", "at"} & show.keys(), f"{where}: the view does not lean")
        lean = show.get("lean", {})
        need(lean.keys() <= {"slide", "stretch", "slant"} and self._numbers(list(lean.values()), len(lean)), f"{where}: bad lean")
        if isinstance(show.get("home"), str):
            self._check_condition({show["home"]: None}, where, need)
            name, _, key = show["home"].partition(".")
            if key in self.objects.get(name, {}).get("state", {}):
                need(all(type(v) is int for v in self._possible(name, key)), f"{where}: home must be a whole number")
        else:
            need(type(show.get("home", 0)) is int, f"{where}: bad home")
        need(all(type(at) is int and abs(at) <= steps for at in show.get("at", [])), f"{where}: at has a position that the view does not reach")

    def _pictures(self, name, frame, need):
        """Every image name that a frame such as dots_{n} can stand for, as far as the pack shows."""
        own = self.objects[name].get("state", {})
        names = [frame]
        for key in re.findall(r"\{(\w+)\}", frame):
            need(key in own, f"object {name}: image {frame} uses unknown state {key}")
            names = [n.replace(f"{{{key}}}", str(v)) for n in names for v in self._possible(name, key)]
        return names

    def _possible(self, name, key):
        """Every value that this state can ever have."""
        path = f"{name}.{key}"
        values = list(self.data.get("random", {}).get(path, [self.objects[name].get("state", {}).get(key)]))
        for effect in self._all_effects():
            if effect.get("set") == path:
                values.append(effect.get("to"))
            elif effect.get("add") == path and len(effect.get("wrap", [])) == 2:
                values += range(effect["wrap"][0], effect["wrap"][1] + 1)
        return values

    def fits(self, state):
        """Whether a game started with another version of this world can go on in this one."""
        objects = state["objects"]
        if objects.keys() != self.objects.keys():
            return False
        for name, own in objects.items():
            if own.keys() != {*self.objects[name].get("state", {}), "location"}:
                return False
            places = {self.objects[name].get("location", "world")} | {
                effect["to"] for effect in self._all_effects() if effect.get("move") == name}
            if own["location"] not in places or any(v not in self._possible(name, k) for k, v in own.items() if k != "location"):
                return False
        return True

    def _check_condition(self, condition, where, need):
        paths = list(condition or {}) + [v["same_as"] for v in (condition or {}).values() if isinstance(v, dict)]
        for path in paths:
            name, _, key = path.partition(".")
            known = name in self.objects and (key == "location" or key in self.objects[name].get("state", {}))
            need(known, f"{where}: unknown state {path}")

    # ---- state ----------------------------------------------------------

    def new_state(self, rng=None):
        """A fresh world. Values listed under "random" are rolled anew for each playthrough."""
        return {"objects": self._roll(rng or random.SystemRandom()), "finished": False}

    def _roll(self, rng):
        """The objects at the start of a game, or None if the unique codes can't all have different digits."""
        objects = {name: {**copy.deepcopy(obj.get("state", {})), "location": obj.get("location", "world")}
                   for name, obj in self.objects.items()}
        rolls = self.data.get("random", {})
        # The unique codes, each with the random states in it. Codes that share a state are solved together.
        groups = []
        for code in {rule["value"] for rule in self.data["rules"] if rule.get("unique")}:
            paths, codes = {path for path in rolls if f"{{{path}}}" in code}, [code]
            for group in [g for g in groups if g[0] & paths]:
                groups.remove(group)
                paths, codes = paths | group[0], codes + group[1]
            groups.append((paths, codes))

        def put(path, value):
            name, _, key = path.partition(".")
            objects[name][key] = value

        def distinct(code):
            digits = self._fill(code, {"objects": objects})
            return len(set(digits)) == len(digits)

        def solve(paths, codes):
            """Rolls the states one by one, so that each avoids the digits before it."""
            if not all(map(distinct, codes)):
                return False
            if not paths:
                return True
            for value in rng.sample(rolls[paths[0]], len(rolls[paths[0]])):
                put(paths[0], value)
                if solve(paths[1:], codes):
                    return True
            put(paths[0], "")
            return False

        careful = {path for paths, _ in groups for path in paths}
        for path, choices in rolls.items():
            put(path, "" if path in careful else rng.choice(choices))
        return objects if all(solve([p for p in rolls if p in paths], codes) for paths, codes in groups) else None

    @staticmethod
    def _value(path, state):
        name, _, key = path.partition(".")
        return state["objects"][name][key]

    def _fill(self, template, state):
        """Replace {object.key} with that value, so texts and codes can follow the random values."""
        return STATE_IN_TEXT.sub(lambda m: str(self._value(m[0][1:-1], state)), template)

    def _holds(self, condition, state):
        """True when every state in the condition has the wanted value, or the same value as another state."""
        for path, wanted in (condition or {}).items():
            if isinstance(wanted, dict):
                wanted = self._value(wanted["same_as"], state)
            if self._value(path, state) != wanted:
                return False
        return True

    def _pick(self, variants, state):
        return next((v for v in variants if self._holds(v.get("if"), state)), None)

    # ---- what the player can see ----------------------------------------

    def _present(self, name, state, url):
        """The browser's view of one object, or None while the player cannot see it."""
        obj, own = self.objects[name], state["objects"][name]
        if own["location"] == "gone":
            return None
        seen = {"name": self.texts[f"name.{name}"], "location": own["location"]}
        if own["location"] == "inventory":
            seen["icon"] = url(obj["icon"])
            return seen
        if not self._holds(obj.get("visible_if"), state):
            return None
        seen["show"] = []
        for show in obj.get("show", []):
            out = {"view": show["view"], "z": show.get("z", 0)}
            image = self._pick(show.get("images", []), state)
            if image and image.get("frames"):
                frames = [f.format(**own) for f in image["frames"]]
                box = self.sprites[frames[0]]
                out["image"] = {"frames": [url(f) for f in frames], "x": box["x"], "y": box["y"], "ms": image.get("ms", 200), **({"always": True} if image.get("always") else {})}
            click = self._pick(show.get("click", [{"do": "use"}]), state)
            if show.get("area") and click:
                out["area"] = show["area"]
                out["click"] = {k: click[k] for k in ("do", "goto", "digits", "repeat") if k in click}
            if "image" in out or "area" in out:
                home = show.get("home", 0)
                if "lean" in show:
                    out["lean"] = {**show["lean"], "home": self._value(home, state) if isinstance(home, str) else home}
                if "at" in show:
                    out["at"] = show["at"]
                seen["show"].append(out)
        return seen if seen["show"] else None

    def visible(self, state, url):
        """Returns (objects, views): all that the player can see or walk to right now, and nothing more."""
        objects = {name: self._present(name, state, url) for name in self.objects}
        doors = {}
        for obj in objects.values():
            for show in (obj or {}).get("show", []):
                if "goto" in show.get("click", {}):
                    doors.setdefault(show["view"], []).append(show["click"]["goto"])
        reached, todo = set(), [self.data["start"]]
        while todo:
            view = todo.pop()
            if view not in reached:
                reached.add(view)
                todo += [self.views[view][k] for k in ("left", "right", "back") if self.views[view].get(k)] + doors.get(view, [])
        for name, obj in list(objects.items()):
            if obj and "show" in obj:
                obj["show"] = [show for show in obj["show"] if show["view"] in reached]
            if not obj or obj.get("show") == []:
                del objects[name]
        views = {name: {**view, "background": url(view["background"]), "name": self.texts.get(f"view.{name}", name)}
                 for name, view in self.views.items() if name in reached}
        return objects, views

    # ---- manipulations --------------------------------------------------

    def act(self, state, action):
        """Apply one manipulation to state. Returns (ok, text)."""
        verb, name, target = action.get("do"), action.get("object"), action.get("target")
        reachable, _ = self.visible(state, lambda name: name)
        if verb not in VERBS or name not in reachable or (verb == "combine" and target not in reachable):
            return False, self.texts["default.gone"]
        if verb == "combine" and reachable[name]["location"] != "inventory":
            return False, self.texts["default.gone"]
        for rule in self.data["rules"]:
            if rule["do"] == verb and rule["object"] == name and rule.get("target") == (target if verb == "combine" else None) \
                    and ("value" not in rule or self._fill(rule["value"], state) == action.get("value")) and self._holds(rule.get("if"), state):
                self._apply(rule, state)
                said = [self._fill(self.texts[rule["say"]], state)] if "say" in rule else []
                return True, " ".join(said + self._run_triggers(state))
        if verb == "use":
            return True, self._fill(self.texts.get(f"look.{name}", self.texts["default.use"]), state)
        return False, self.texts[f"default.{verb}"]

    def arrive(self, state, arrival, first):
        """The player comes in. A named arrival can bring something along, such as an item from another world."""
        rule = self.data.get("arrivals", {}).get(arrival, {})
        self._apply(rule, state)
        said = self._fill(self.texts[rule.get("say", "intro" if first else "resume")], state)
        return " ".join([said] + self._run_triggers(state))

    def _apply(self, rule, state):
        for effect in rule.get("then", []):
            if "move" in effect:
                state["objects"][effect["move"]]["location"] = effect["to"]
            elif "finish" in effect:
                state["finished"] = True
            elif "travel" in effect:
                state["travel"] = effect   # the Game takes it from here
            else:
                name, _, key = (effect.get("set") or effect["add"]).partition(".")
                own = state["objects"][name]
                if "set" in effect:
                    own[key] = effect["to"]
                else:
                    low, high = effect["wrap"]
                    own[key] = (own[key] + effect.get("by", 1) - low) % (high - low + 1) + low

    def _run_triggers(self, state):
        """Triggers fire when their condition becomes true, whatever caused it."""
        said = []
        for _ in range(10):
            for trigger in self.data.get("triggers", []):
                before = json.dumps(state)
                if self._holds(trigger.get("if"), state):
                    self._apply(trigger, state)
                    if json.dumps(state) != before:
                        if "say" in trigger:
                            said.append(self._fill(self.texts[trigger["say"]], state))
                        break
            else:
                break
        return said
