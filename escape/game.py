# SPDX-License-Identifier: AGPL-3.0-only
"""A game: the world pack it starts in, and every pack that can be reached from there by travelling."""
import os
from pathlib import Path

from .world import World, WorldError


class Game:
    def __init__(self, folder):
        # Other packs are found beside the first one. Links are not followed here, because the link has the plain name.
        folder = Path(os.path.abspath(folder))
        self.start, self.worlds = folder.name, {}
        todo = [self.start]
        while todo:
            name = todo.pop()
            if name not in self.worlds:
                try:
                    self.worlds[name] = World(folder.parent / name)
                except WorldError as err:
                    raise WorldError(f"{name}: {err}") from err
                todo += [effect["travel"] for effect in self.worlds[name].travels()]
        for name, world in self.worlds.items():
            for effect in world.travels():
                arrival = effect.get("arrive")
                if arrival is not None and arrival not in self.worlds[effect["travel"]].data.get("arrivals", {}):
                    raise WorldError(f"{name}: {effect['travel']} has no arrival {arrival}")

    # The state names the world the player is in, and holds the state of each world visited so far.

    def new_state(self):
        return {"world": self.start, "worlds": {self.start: self.worlds[self.start].new_state()}}

    def fits(self, state):
        """Whether a game started with other versions of the packs can go on with these."""
        return all(name in self.worlds and self.worlds[name].fits(own) for name, own in state["worlds"].items())

    def here(self, state):
        """The world that the player is in, and its state."""
        return self.worlds[state["world"]], state["worlds"][state["world"]]

    def place(self, state):
        """What the browser needs to know about the world around the player."""
        world, own = self.here(state)
        return {"name": state["world"], "size": world.data["size"], "start": world.data["start"], "finished": own["finished"],
                "texts": {k: world.texts[k] for k in ("title", "intro", "resume", "finished") if k in world.texts}}

    def visible(self, state, url):
        """url(world, picture) gives the address of a picture."""
        world, own = self.here(state)
        return world.visible(own, lambda picture: url(state["world"], picture))

    def act(self, state, action):
        """Apply one manipulation to state. Returns (ok, text)."""
        world, own = self.here(state)
        ok, said = world.act(own, action)
        travel = own.pop("travel", None)
        if travel:
            state["world"] = to = travel["travel"]
            first = to not in state["worlds"]
            if first:
                state["worlds"][to] = self.worlds[to].new_state()
            said = f"{said} {self.worlds[to].arrive(state['worlds'][to], travel.get('arrive'), first)}".strip()
        return ok, said
