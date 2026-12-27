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
- Playthroughs are temporary. They are deleted after a day without use, and the browser forgets its own when it closes.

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
- **Triggers** are rules that fire as soon as their condition is true.

## Kubernetes

The cluster pulls the framework image from `ghcr.io/cmouse/escape`, so no private registry is needed. The GitHub workflow in this repository builds and publishes it on every push to `main`. GitHub makes a new package private, so change its visibility to public once, in the package's settings. World packs are never part of the image.

```
helm install escape chart --namespace escape --create-namespace --set world.name=mypack --set route.host=escape.example.org
```

The chart creates an Istio Gateway for that host on port 80. To use an existing gateway that already accepts the host, set `route.gateway.name` and `route.gateway.namespace`. For the Kubernetes Gateway API, also set `route.kind=HTTPRoute`.

The pod waits until a world pack is on its volume. Copy one in, and rename it last so that the game never sees half a pack:

```
POD=$(kubectl get pod -n escape -l app.kubernetes.io/instance=escape -o name)
tar -C worlds/mypack -c . | kubectl exec -i -n escape $POD -c world -- sh -c \
  'rm -rf /worlds/new && mkdir /worlds/new && tar -x --no-same-owner -C /worlds/new && rm -rf /worlds/mypack && mv /worlds/new /worlds/mypack'
```

To replace the pack later, run `helm upgrade escape chart --namespace escape --reuse-values --set world.upload=true`, copy the pack as above, then upgrade again with `world.upload=false`. The game is offline in between.

To run a newer build of the framework, restart the pod: `kubectl rollout restart deployment/escape -n escape`.

An Apache in front of the Istio gateway must keep the host name:

```
ProxyPreserveHost On
ProxyPass        / http://GATEWAY-ADDRESS/
ProxyPassReverse / http://GATEWAY-ADDRESS/
```

## Licence

GNU Affero General Public License, version 3 only. See `LICENSE`. The font VT323 is under the SIL Open Font License, see `escape/static/VT323-LICENSE.txt`.
