# Escape

A framework for retro point-and-click escape games: a small Python backend, a browser client and a format for world packs. It contains no game of its own, only a demo room.

## Run it

You need Python 3.9 or newer and nothing else.

```
python3 -m escape
```

Open http://127.0.0.1:8000/. To play another world, name its folder: `python3 -m escape --world worlds/mypack`. See `--help` for the other options.

Run the tests with `python3 -m unittest`.

## How it works

The server holds the world. The browser gets only what the player can see: names, pictures and clickable areas. It sends what the player does, and the server answers with the changes:

```
POST /api/exchange
{"since": 4, "actions": [{"id": "9f2c", "do": "combine", "object": "key", "target": "door"}]}

{"revision": 6, "results": [{"id": "9f2c", "ok": true, "say": "The door unlocks."}],
 "changes": [{"rev": 5, "object": "door", "set": {...}}, {"rev": 6, "object": "key", "set": null}]}
```

- `do` is `take`, `use`, `combine` or `enter`. `enter` also sends a `value`, the code.
- `POST /api/start` with `{}` begins a game or resumes the one in the cookie, and returns the whole visible world. `POST /api/restart` begins again.
- An action `id` is applied once, so a request can safely be repeated.
- If `since` is unknown, the answer holds the whole visible `world` instead of `changes`.
- A request holds at most 10 actions. They are limited to 5 per second with bursts of 20, and a request without actions counts as one. If the limit allows only some of them, `results` covers the first ones and the browser sends the rest again. If it allows none, the answer is `429` with `Retry-After`, and the browser waits and repeats.
- New games are limited to 10 per hour for each address.
- A journey to another world changes everything at once: the answer replaces the objects, the `views` and the `place`.
- After 5 wrong codes in a minute a lock jams: it refuses every code until the minute has passed.
- A new game opens with a black screen, where the title "Escape" fades in and then gives way to the first view. A click, Enter, space or Escape skips it. A game in which something has already changed resumes straight in its view.
- There are no saved games. Each game is kept for 48 hours after the player's last action and then deleted. The browser's cookie holds only a random token and lives equally long.
- When a world changes, games whose state still fits it go on. The others are deleted, and their players start again.

## World packs

A world pack is a folder of data. `worlds/demo` is a small complete example, and a broken pack is refused with a list of its problems.

| File | Contents |
| --- | --- |
| `world.json` | Views, objects, rules, triggers and random values |
| `texts.en.json` | Every text the player can read |
| `images/*.png` | Backgrounds and one picture per object state |
| `images/sprites.json` | The top left corner of every picture, also of backgrounds and icons: `{"bg_cellar": {"x": 0, "y": 0}, "box_open": {"x": 40, "y": 115}}` |

`world.json` starts with `"format": 1` and `"start"`, the name of the first view.

- **Views.** `"cellar": {"background": "bg_cellar", "left": "stairs", "right": "stairs"}` is one still picture. `left` and `right` give it arrows to turn, and `back` a way back from a close-up. The text `view.cellar` names it for screen readers.
- **Objects.** An object has a `state` of named values and a `location`: `world` (the default), `inventory` or `gone`. It needs an `icon` if the player can carry it, and `visible_if` hides it until a condition holds. Each entry in its `show` places it in one view:
  - `"area": [[40, 115], [90, 115], [90, 150]]`: the corners of the clickable shape. `"z"`: which layer it is on; higher ones are in front.
  - `"images"`: a list of `{"if": {...}, "frames": ["box_open"]}`. The first one whose condition holds is drawn. Several frames make a loop, with `"ms"` for each frame. A browser that asks for reduced motion shows only the first frame, unless the entry has `"always": true`. Use that for a loop that the player must see, such as a blinking code.
  - `"click"`: a list in the same way, `{"do": "use"}` if left out. `{"goto": "desk"}` opens another view, `{"do": "use", "goto": "desk"}` does both, so that a rule can react to the player going there, and `{"do": "enter", "digits": "3"}` asks for a code.
- **Rules.** `{"do": "combine", "object": "key", "target": "door", "if": {...}, "then": [...], "say": "door.unlock"}`. The first rule that fits the player's action applies, so put special cases first. `say` names a text.
- **Texts.** Every object needs `name.OBJECT`. `look.OBJECT` is said when it is clicked and no rule fits. The checker names the general texts that are missing. A game that can finish also needs `finished`.
- **Size.** `"size": [1280, 800]` sets the resolution, and all coordinates count in those pixels. Every pack can have its own. From 640 pixels wide, pictures are scaled smoothly; smaller ones keep their hard pixels. The frame has the shape 16:10.
- **Random codes.** `"random": {"dots.n": [1, 2, 3]}` picks a value for each playthrough. The object's `state` must have it too. A rule's `"value": "{dots.n}"` accepts it, a picture named `dots_{n}` shows it, and a text can say it with `{dots.n}`. `"unique": true` in the rule of a lock keeps every digit of its code different, also when the code comes from several values: `{"do": "enter", "object": "safe", "value": "{dial_a.n}{dial_b.n}", "unique": true, ...}`.
- **Leaning.** `"lean": {"steps": 3, "center": [640, 380]}` in a view lets the player lean three steps to each side, with buttons, the keys A and D, or a swipe. An optional `"tilt": 0.008` also moves everything that has `lean` up on the side the player leans to and down on the other, by that share of its distance from the center for each step. Draw such pictures a little past the top and bottom edges, so that no gap shows. An object's entry in `show` can then have:
  - `"lean": {"slide": -40}`: how the picture and its area move for each step to the right. `slide` is in pixels. `stretch` moves a point by that share of its distance from the center sideways, as a side wall needs, and `slant` by that share of its distance above or below it, as a floor needs. Layers without `lean` stay still.
  - `"home": 2`: the position where the picture is in its drawn place, instead of the middle. `"home": "poster.spot"` takes it from a state, so it can be random.
  - `"at": [1, 2, 3]`: the positions where it can be clicked. Use it for something that is hidden from elsewhere. An object can have several entries with different positions and clicks.

  Leaning stays in the browser, so the server cannot check it, and a player who reads the traffic can find what is hidden this way.
- **Conditions.** `"if": {"box.open": true, "key.location": "inventory"}` tests states and where an object is. All of it must hold. `{"same_as": "other.key"}` compares two states.
- **Effects.** The list in `then` can hold `{"set": "box.open", "to": true}`, `{"add": "dial.number", "by": 1, "wrap": [0, 9]}`, which starts over past the end of its range, `{"move": "key", "to": "inventory"}` and `{"finish": true}`, which ends the game.
- **Travel.** `{"travel": "tower", "arrive": "with_lamp"}` takes the player to the pack in the folder `tower` beside this one. `arrive` is optional and names an entry under `"arrivals"` in that pack, which is a rule without a condition: `"with_lamp": {"then": [{"move": "lamp", "to": "inventory"}], "say": "arrive.lamp"}`. That is how an item gets from one world to another. The text `intro` greets a first visit and `resume` a later one, unless the arrival has its own `say`. Everything else stays behind, and each world keeps its state for a later visit.
- **Double-clicks** count as one click, unless the click has `"repeat": true`.
- **Triggers** are rules without an action. They fire as soon as their condition is true, if that changes anything.

## Kubernetes

The cluster pulls the framework image from `ghcr.io/cmouse/escape`, so no private registry is needed. The GitHub workflow in this repository builds and publishes it on every push to `main`. GitHub makes a new package private, so change its visibility to public once, in the package's settings. World packs are never part of the image.

```
helm install escape chart --namespace escape --create-namespace --set world.name=mypack --set route.host=escape.example.org
```

The chart creates an Istio Gateway for that host on port 80. To use an existing gateway that already accepts the host, set `route.gateway.name` and `route.gateway.namespace`. For the Kubernetes Gateway API, also set `route.kind=HTTPRoute`.

### Fetching packs from GitHub

The pod can fetch the packs from a GitHub repository, public or private, every time it starts. Each folder at the top of the repository that has a `world.json` is a pack. Set `world.source.repository=OWNER/REPOSITORY`, and `world.source.branch` if it is not the default branch.

For a private repository, make a fine-grained personal access token that has only the **Contents: Read-only** permission, for that repository alone. Put it in a Secret and name the Secret in `world.source.secret`. This `bash` command asks for the token, so it does not end up in the shell's history:

```
read -rsp 'Token: ' T && printf %s "$T" | kubectl create secret generic escape-worlds-token -n escape --from-file=token=/dev/stdin; unset T
```

Only the container that fetches the packs sees the token. After a push, restart the game to use the new version. A pack that is broken, or that links to files outside its own folder, is refused. The pack in `world.name` and those it leads to are updated together or not at all. If GitHub cannot be reached, the game starts with the packs it already has. `kubectl logs -n escape deployment/escape -c fetch` shows what happened.

### Installing packs by hand

Without a source repository, the game waits until its world pack is on the volume. Packs are installed through the pod's `world` container, also while a game is running:

```
tar -C worlds/mypack -c . | kubectl exec -i -n escape deployment/escape -c world -- python3 -m escape.install mypack
```

A broken pack is refused, and the old version stays in use. If one pack leads to another, install the destination first. The game keeps the version it started with, so tell it about the new one:

- **To use a new version of the same pack,** restart the game: `kubectl rollout restart deployment/escape -n escape`.
- **To use a new version of the framework,** get the new chart and run `helm upgrade escape chart -n escape --reuse-values`.
- **To switch to another pack,** install it, then run `helm upgrade escape chart -n escape --reuse-values --set world.name=otherpack`.

### Updates and games in progress

Games in progress survive a restart, and an update too if they still fit the new version. They are in an SQLite file on a volume of their own, which must not be a network file system such as NFS. Switching to another pack ends them. Each version is a folder `mypack@DATE` on the volume, and `mypack` is a link to the one in use. Every time the pod starts, it deletes old versions and keeps two of each pack: the one in use and the one before it.

An Apache in front of the Istio gateway must keep the host name:

```
ProxyPreserveHost On
ProxyPass        / http://GATEWAY-ADDRESS/
ProxyPassReverse / http://GATEWAY-ADDRESS/
```

The game takes the player's address from `X-Forwarded-For`, for the limit on new games and for the access log. The chart's value `proxies` says how many proxies in front add to that header, and the default 2 fits Apache and the Istio gateway. If the log shows a proxy's address, the number is wrong or a proxy does not add its entry. Do not set it too high, because players could then forge their address.

## Licence

GNU Affero General Public License, version 3 only. See `LICENSE`. The font VT323 is under the SIL Open Font License, see `escape/static/VT323-LICENSE.txt`.
