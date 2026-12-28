// SPDX-License-Identifier: AGPL-3.0-only
// Draws the world the server describes and sends back what the player does to it.
const $ = id => document.getElementById(id);
const canvas = $('view'), ctx = canvas.getContext('2d');
const calm = matchMedia('(prefers-reduced-motion: reduce)');

let game;                 // what /api/start returned; its place and views change as the player travels
let world = {};           // the objects the player can see
let revision = 0;
let view, held = null;    // current view, selected inventory object
let lean = 0, leaning = 0; // how many steps the player leans to the right, and how far the picture has followed
let queue = [], sending = false, restarting = false;

// ---- pictures ---------------------------------------------------------

const pictures = new Map();
function picture(url) {
  if (!pictures.has(url)) {
    const img = new Image();
    pictures.set(url, img);
    img.onload = draw;
    img.onerror = () => setTimeout(() => pictures.delete(url), 2000);
    img.src = url;
  }
  return pictures.get(url);
}

/** Everything visible in the current view, lowest first. */
const shown = () => Object.entries(world)
  .flatMap(([id, o]) => (o.show || []).filter(s => s.view === view).map(s => ({ id, name: o.name, ...s })))
  .sort((a, b) => a.z - b.z);

/** Where a layer goes for a lean: a point [x, y] moves to [x * a + y * c + e, x * b + y * d + f]. */
function shift(layer, position) {
  const { slide = 0, stretch = 0, slant = 0, home = 0 } = layer.lean || {}, { center: [cx, cy] = [0, 0], tilt = 0 } = game.views[view].lean || {};
  const by = position - home, a = 1 + by * stretch, c = by * slant, e = by * (slide - stretch * cx - slant * cy);
  // The head tilts with the lean: leaning right raises the right side. This comes last and is the same for every moving
  // layer, so that they stay in line with each other.
  const t = layer.lean ? -position * tilt : 0;
  return { a, b: t * a, c, d: 1 + t * c, e, f: t * (e - cx) };
}

let lastFrame = '';
function draw() {
  if (!game) return;
  const layers = [{ frames: [game.views[view].background], x: 0, y: 0 }, ...shown().filter(s => s.image).map(s => ({ ...s.image, lean: s.lean }))];
  const now = performance.now();
  const list = layers.map(l => [picture(l.frames[l.frames.length > 1 && (l.always || !calm.matches) ? Math.floor(now / l.ms) % l.frames.length : 0]), l.x, l.y, shift(l, leaning)]);
  // Load all frames of a loop at once, so it does not flicker the first time round.
  layers.forEach(l => l.frames.forEach(picture));
  const ready = list.filter(([img]) => img.complete && img.naturalWidth);
  // Keep the old picture until every layer of the new one has arrived.
  if (ready.length < list.length) return;
  const frame = JSON.stringify(list.map(([img, x, y, by]) => [img.src, x, y, by]));
  if (frame === lastFrame) return;
  lastFrame = frame;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  for (const [img, x, y, { a, b, c, d, e, f }] of list) {
    ctx.setTransform(a, b, c, d, e, f);
    ctx.drawImage(img, x, y);
  }
  ctx.setTransform(1, 0, 0, 1, 0, 0);
}
setInterval(draw, 80);

// ---- the page around the picture --------------------------------------

function say(text) { if (text) $('msg').textContent = text; }

/** What the text box says about the object in the player's hand. */
const holding = () => held ? `You hold the ${world[held].name}. Click something to use it there.` : '';

/** Tells about a problem, also when the opening still hides the page. */
let problem = '';        // stays until the server answers again
function trouble(text) { problem = text; curtain('off'); say(text); }

function refresh() {
  if (held && world[held]?.location !== 'inventory') { held = null; label(''); }
  if (!game.views[view]) view = game.place.start;
  const [w, h] = game.place.size, v = game.views[view];
  const spots = shown().filter(s => s.area && (!s.at || s.at.includes(lean))).map(s => {
    const { a, b: skew, c, d, e, f } = shift(s, lean), area = s.area.map(([px, py]) => [px * a + py * c + e, px * skew + py * d + f]);
    const xs = area.map(p => p[0]), ys = area.map(p => p[1]);
    const x = Math.min(...xs), y = Math.min(...ys), sw = Math.max(...xs) - x, sh = Math.max(...ys) - y;
    const b = button(`${view} ${s.id} ${s.area[0]} ${s.at || ''}`, s.name, 'spot', e => {
      // A double-click would open a thing and close it again. Things made for repeated clicks say so.
      if (e.detail < 2 || (s.click.repeat && !held)) click(s);
    });
    b.style.cssText = `left:${x / w * 100}%;top:${y / h * 100}%;width:${sw / w * 100}%;height:${sh / h * 100}%`;
    b.style.setProperty('--shape', `polygon(${area.map(([px, py]) => `${(px - x) / sw * 100}% ${(py - y) / sh * 100}%`)})`);
    b.onpointerenter = b.onfocus = () => label(s.name);
    b.onpointerleave = b.onblur = () => label('');
    return b;
  });
  const nav = [['left', '<'], ['right', '>'], ['back', 'Back']].filter(([side]) => v[side]).map(([side, sign]) => {
    const b = button(`nav ${side}`, `${side === 'back' ? 'Back to' : 'Turn to'} ${game.views[v[side]].name}`, `nav ${side}`, () => go(v[side]));
    b.textContent = sign;
    return b;
  });
  if (game.place.finished) {
    const b = button('again', 'Play again', 'nav start', restart);
    b.textContent = 'Play again';
    b.style.top = '44%';
    place($('spots'), [b]);
  } else place($('spots'), [...spots, ...nav]);
  place($('inv'), game.place.finished ? [] : Object.entries(world).filter(([, o]) => o.location === 'inventory').map(([id, o]) => {
    const b = button(`inv ${id}`, o.name, '', () => { held = held === id ? null : id; refresh(); label(''); say(holding() || `You put the ${o.name} away.`); });
    b.title = o.name;
    b.setAttribute('aria-pressed', String(held === id));
    if (!b.firstChild) b.append(Object.assign(new Image(), { src: o.icon, alt: '' }));
    return b;
  }));
  const steps = v.lean?.steps || 0;
  $('lean').hidden = !steps || game.place.finished;
  $('screen').classList.toggle('leans', !$('lean').hidden);
  $('lean-at').textContent = Array.from({ length: 2 * steps + 1 }, (_, i) => i - steps === lean ? '●' : '·').join('');
  $('lean-at').setAttribute('aria-label', lean ? `Leaning ${Math.abs(lean)} of ${steps} to the ${lean < 0 ? 'left' : 'right'}` : 'Standing straight');
  // Not "disabled", which would take the keyboard focus away at the last step.
  $('b-left').setAttribute('aria-disabled', lean <= -steps);
  $('b-right').setAttribute('aria-disabled', lean >= steps);
  draw();
}

/** Makes a button, or updates the one with this key. A button replaced during a press would lose the click. */
const buttons = new Map();
function button(key, name, cls, onclick) {
  const b = buttons.get(key) || document.createElement('button');
  buttons.set(key, b);
  b.type = 'button'; b.className = cls; b.onclick = onclick;
  b.setAttribute('aria-label', name);
  return b;
}

/** Puts exactly these buttons in the box and leaves those already in the right place untouched. */
function place(box, list) {
  for (const old of [...box.children]) if (!list.includes(old)) old.remove();
  list.forEach((b, i) => { if (box.children[i] !== b) box.insertBefore(b, box.children[i] || null); });
}

function label(name) {
  $('label').textContent = !name ? '' : held ? `Use ${world[held].name} on ${name}` : name;
}

function go(to) {
  view = to;
  lean = leaning = 0;
  try { localStorage.setItem('view', to); } catch { /* remembering the view is optional */ }
  canvas.classList.remove('cut'); void canvas.offsetWidth; canvas.classList.add('cut');
  label('');
  refresh();
  // The old text was about the view the player left. An action that opened this one gets its answer later.
  $('msg').textContent = problem || holding();
}

// ---- the opening ------------------------------------------------------

/** The black screen over the page: '' is plain black, 'title' shows the title, 'out' fades away and 'off' is gone. */
let focused = null;
function curtain(state) {
  const covers = state === '' || state === 'title', monitor = $('monitor');
  if (covers && !monitor.inert) focused = document.activeElement;
  if (covers && $('lock').open) $('lock').close('cancel');
  $('opening').className = state;
  monitor.inert = covers;
  // The keyboard focus cannot stay under the curtain, so it comes back afterwards.
  if (!covers) { focused?.focus(); focused = null; }
}

/** Shows the title, then starts to fade into the room. A click, Enter, space or Escape skips the wait. */
async function opening() {
  const listening = new AbortController();
  curtain('title');
  await Promise.race([pause(5.5), new Promise(skip => {
    // The second half of a double-click on "Play again" is not a skip, and neither is a key held down.
    $('opening').addEventListener('click', e => { if (e.detail < 2) skip(); }, listening);
    addEventListener('keydown', e => {
      if (e.repeat || !['Enter', ' ', 'Escape'].includes(e.key)) return;
      e.preventDefault();
      // Held down, the key would go on to press the button that gets the focus back.
      const held = new AbortController();
      addEventListener('keydown', e => { if (e.repeat) e.preventDefault(); }, held);
      addEventListener('keyup', () => held.abort(), held);
      skip();
    }, listening);
  })]);
  listening.abort();
  // Give a slow connection a while to bring the pictures of the room.
  for (let i = 0; i < 50 && !lastFrame; i++) await pause(.1);
  curtain('out');
}

// ---- leaning ----------------------------------------------------------

// Leaning changes only the angle, so it stays in the browser like turning to another view.
function leanTo(position) {
  const steps = $('lean').hidden ? 0 : game.views[view].lean.steps;
  position = Math.max(-steps, Math.min(steps, position));
  if (position === lean) return;
  const button = $(position < lean ? 'b-left' : 'b-right'), focused = $('spots').contains(document.activeElement);
  lean = position;
  label('');
  refresh();
  // What had the keyboard focus may be out of sight now.
  if (focused && document.activeElement === document.body) button.focus();
  if (calm.matches) { leaning = lean; draw(); } else if (!gliding) gliding = requestAnimationFrame(follow);
}

/** Lets the picture glide to the new position. */
let followed = 0, gliding = 0;
function follow(now) {
  const time = Math.min(50, now - followed);
  followed = now;
  gliding = 0;
  if (leaning === lean) return;
  leaning += (lean - leaning) * (1 - Math.exp(-time / 60));
  if (Math.abs(lean - leaning) < .01) leaning = lean;
  draw();
  gliding = requestAnimationFrame(follow);
}

$('b-left').onclick = () => leanTo(lean - 1);
$('b-right').onclick = () => leanTo(lean + 1);
addEventListener('keydown', e => {
  const step = { a: -1, d: 1 }[e.key.toLowerCase()];
  if (step && game && !e.ctrlKey && !e.metaKey && !e.altKey && !$('lock').open && !$('monitor').inert) leanTo(lean + step);
});

// Dragging the picture leans too. A press that moved is not a click.
let grip = null, dragged = false;
$('screen').addEventListener('pointerdown', e => {
  if (!e.isPrimary || e.button !== 0) return;
  dragged = false;
  grip = $('lean').hidden ? null : { x: e.clientX, from: lean };
});
addEventListener('pointermove', e => {
  if (!grip || !e.isPrimary) return;
  const moved = grip.x - e.clientX;
  if (Math.abs(moved) > 10) dragged = true;
  if (dragged) leanTo(grip.from + Math.round(moved / Math.max(20, $('screen').clientWidth / 16)));
});
for (const type of ['pointerup', 'pointercancel']) addEventListener(type, e => { if (e.isPrimary) grip = null; });
// Clicks from the keyboard have no detail.
$('screen').addEventListener('click', e => { if (dragged && e.detail) e.stopPropagation(); }, true);

// ---- manipulations ----------------------------------------------------

async function click(s) {
  if (held) return act({ do: 'combine', object: held, target: s.id });
  if (s.click.goto) {
    if (s.click.do) act({ do: s.click.do, object: s.id });
    return go(s.click.goto);
  }
  if (s.click.do !== 'enter') return act({ do: s.click.do, object: s.id });
  const value = await askDigits(s.name, Number(s.click.digits));
  if (value) act({ do: 'enter', object: s.id, value });
}

function askDigits(name, count) {
  const box = $('lock'), values = Array(count).fill(0);
  $('lock-name').textContent = name[0].toUpperCase() + name.slice(1);
  $('dials').replaceChildren(...values.map((_, i) => {
    const dial = document.createElement('div'), out = document.createElement('output');
    dial.className = 'dial';
    out.textContent = '0';
    const turn = by => () => { values[i] = (values[i] + by + 10) % 10; out.textContent = values[i]; };
    const up = button(`up ${i}`, `Dial ${i + 1} up`, '', turn(1)), down = button(`down ${i}`, `Dial ${i + 1} down`, '', turn(-1));
    up.textContent = '+'; down.textContent = '-';
    dial.append(up, out, down);
    return dial;
  }));
  box.returnValue = 'cancel';
  box.showModal();
  return new Promise(done => { box.onclose = () => done(box.returnValue === 'ok' ? values.join('') : null); });
}

function act(action) {
  // getRandomValues also works on plain http, where randomUUID does not.
  const id = [...crypto.getRandomValues(new Uint8Array(12))].map(n => n.toString(16).padStart(2, '0')).join('');
  queue.push({ id, ...action });
  send();
}

// ---- talking to the server --------------------------------------------

const pause = seconds => new Promise(done => setTimeout(done, seconds * 1000));

/** POSTs JSON. Waits and tries again when told to slow down or when the connection fails. */
async function post(path, body) {
  for (let tries = 0; ; tries++) {
    let answer, data;
    try {
      answer = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      data = await answer.json();
    } catch {
      trouble('The connection is lost. Trying again...');
      await pause(Math.min(10, 2 ** tries));
      continue;
    }
    if (answer.ok) { problem = ''; return data; }
    if (answer.status === 429 || answer.status >= 500) {
      const wait = data.wait ?? Math.min(10, 2 ** tries);
      if (wait > 3) trouble(`${data.error} Trying again in ${wait < 90 ? `${Math.ceil(wait)} seconds` : `${Math.ceil(wait / 60)} minutes`}.`);
      await pause(wait);
      continue;
    }
    throw Object.assign(new Error(data.error), { status: answer.status });
  }
}

/** One request at a time. Clicks made meanwhile wait in the queue and travel together. */
async function send() {
  if (sending) return;
  sending = true;
  document.body.classList.add('busy');
  try {
    while (queue.length || restarting) {
      if (restarting) {
        curtain('');
        update(await post('api/restart', {}));
        // Whatever was clicked before the new game arrived belonged to the old one.
        queue = [];
        restarting = false;
        held = null;
        lastFrame = '';
        go(game.place.start);
        await opening();
        say(game.place.texts.intro);
        continue;
      }
      const batch = queue.slice(0, game.limits.actions);
      const answer = await post('api/exchange', { since: revision, actions: batch });
      queue = queue.slice(answer.results.length);   // over the rate limit, the server leaves some for later
      update(answer);
      if (restarting) continue;
      // Clicks that came too late, after a journey, have nothing to say.
      say(answer.results.filter(result => result.say).at(-1)?.say);
      if (game.place.finished) end();
    }
  } catch (err) {
    queue = [];
    restarting = false;
    if (err.status === 401) location.reload();
    else trouble(`Something went wrong: ${err.message}`);
  } finally {
    sending = false;
    document.body.classList.remove('busy');
  }
}

function update(answer) {
  const before = game.place;
  if (answer.world) { world = answer.world; game.views = answer.views; game.place = answer.place; }
  for (const c of answer.changes || []) {
    if (c.views) game.views = c.views;
    else if (c.place) game.place = c.place;
    else if (c.set) world[c.object] = c.set;
    else delete world[c.object];
  }
  revision = answer.revision;
  if (before.name !== game.place.name) return arrive();
  frameUp();
  refresh();
}

/** The player is in another world now. */
function arrive() {
  queue = [];
  held = null;
  frameUp();
  go(game.place.start);
}

function frameUp() {
  document.title = document.querySelector('h1').textContent = game.place.texts.title;
  // Setting a size clears the canvas, so do it only when it differs.
  const [w, h] = game.place.size;
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; lastFrame = ''; }
  // Pixel art keeps its hard pixels. Detailed pictures are scaled smoothly.
  $('screen').classList.toggle('fine', w >= 640);
}

function end() {
  queue = [];
  label('');
  say(game.place.texts.finished);
}

function restart() { restarting = true; send(); }

// Restart needs a second click within three seconds.
let sure = 0;
$('b-restart').onclick = e => {
  const b = e.currentTarget;
  clearTimeout(sure);
  if (b.dataset.sure) { delete b.dataset.sure; b.textContent = 'Restart'; restart(); return; }
  b.dataset.sure = '1'; b.textContent = 'Sure?';
  sure = setTimeout(() => { delete b.dataset.sure; b.textContent = 'Restart'; }, 3000);
};
let showing = 0;
$('b-show').onclick = () => {
  $('spots').classList.add('show');
  clearTimeout(showing);
  showing = setTimeout(() => $('spots').classList.remove('show'), 1500);
};

try {
  game = await post('api/start', {});
  frameUp();
  if (game.source) { $('source').hidden = false; $('source').firstChild.href = game.source; }
  let saved;
  try { saved = localStorage.getItem('view'); } catch { /* fine without it */ }
  view = game.revision && game.views[saved] ? saved : game.place.start;
  update(game);
  if (game.revision) curtain('off'); else await opening();
  say(game.revision ? game.place.texts.resume : game.place.texts.intro);
  if (game.place.finished) end();
} catch (err) {
  trouble(`The game could not start: ${err.message}`);
}
