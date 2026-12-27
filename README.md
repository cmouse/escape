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

- `do` is `take`, `use`, `combine` or `enter`.
- An action `id` is applied once, so a request can safely be repeated.
- If `since` is unknown, the answer holds the whole visible `world` instead of `changes`.
- Exchanges are limited to 2 per second with bursts of 5, and new games to 10 per hour for each address. Over the limit the answer is `429` with `Retry-After`, and the browser waits and repeats.
- After 5 wrong codes in a minute a lock jams: it refuses every code until the minute has passed.
- There are no saved games. Each game is kept for 48 hours after the player's last action and then deleted. The browser's cookie holds only a random token and lives equally long.
- When a world changes, games whose state still fits it go on. The others are deleted, and their players start again.

## World packs

A world pack is a folder of data. `worlds/demo` is a small complete example, and a broken pack is refused with a list of its problems.

| File | Contents |
| --- | --- |
| `world.json` | Views, objects, rules, triggers and random values |
| `texts.en.json` | Every text the player can read |
| `images/*.png` | Backgrounds and one picture per object state |
| `images/sprites.json` | Where each picture goes in the scene |

- **Random codes.** `"random": {"dots.n": [1, 2, 3]}` picks a value for each playthrough. A rule's `"value": "{dots.n}"` accepts it, a picture named `dots_{n}` shows it, and a text can say it with `{dots.n}`.
- **Conditions.** `"if": {"box.open": true}` tests an object's state. `{"same_as": "other.key"}` compares two states.
- **Effects.** `set` a state, `add` to one within a range, `move` an object to `world`, `inventory` or `gone`, or `finish` the game.
- **Double-clicks** count as one click, unless the click has `"repeat": true`.
- **Triggers** are rules that fire as soon as their condition is true.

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

Only the container that fetches the packs sees the token. After a push, restart the game to use the new version. A pack that is broken, or that links to files outside its own folder, is refused. If GitHub cannot be reached, the game starts with the packs it already has. `kubectl logs -n escape deployment/escape -c fetch` shows what happened.

### Installing packs by hand

Without a source repository, the game waits until its world pack is on the volume. Packs are installed through the pod's `world` container, also while a game is running:

```
tar -C worlds/mypack -c . | kubectl exec -i -n escape deployment/escape -c world -- python3 -m escape.install mypack
```

A broken pack is refused, and the old version stays in use. The game keeps the version it started with, so tell it about the new one:

- **To use a new version of the same pack,** restart the game: `kubectl rollout restart deployment/escape -n escape`. This also fetches a newer build of the framework.
- **To switch to another pack,** install it, then run `helm upgrade escape chart -n escape --reuse-values --set world.name=otherpack`.

### Updates and games in progress

Games in progress survive a restart, and an update too if they still fit the new version. They are in an SQLite file on a volume of their own, which must not be a network file system such as NFS. Switching to another pack ends them. Every version stays on the volume as `mypack@DATE`, and `mypack` is a link to the one in use. `ls -l /worlds` shows which one that is, so keep it if you delete others to save space.

An Apache in front of the Istio gateway must keep the host name:

```
ProxyPreserveHost On
ProxyPass        / http://GATEWAY-ADDRESS/
ProxyPassReverse / http://GATEWAY-ADDRESS/
```

## Licence

GNU Affero General Public License, version 3 only. See `LICENSE`. The font VT323 is under the SIL Open Font License, see `escape/static/VT323-LICENSE.txt`.
