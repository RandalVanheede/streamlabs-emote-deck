"""FastAPI HTTP server running in a background thread, plus the OBS overlay page."""

import asyncio
import json
import random
import secrets
import socket
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

from contextlib import asynccontextmanager

import segno
import uvicorn
from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from emote_spawner import __version__
from emote_spawner.services import updater
from emote_spawner.services.chat import TWITCH_IRC, run_chat
from emote_spawner.services.eventsub import EVENTSUB_URL, HELIX, EventSub
from emote_spawner.services.library import (
    ALERT_KINDS, ALLOWED_EXTENSIONS, ANIMATIONS, AUDIO_EXTENSIONS, BAR_ITEMS, COLORS, POSITIONS, MAX_FILE_SIZE_MB, PNGTUBER_FRAMES, SCREENS,
    Library, LibraryError,
)
from emote_spawner.services.pngtuber import Mic, input_devices
from emote_spawner.services.screens import StreamlabsSocket, store_character, upcoming
from emote_spawner.services.streamlabs import Streamlabs
from emote_spawner.services.twitch import OAUTH, TwitchAccount, TwitchAuthError

LIST_COOLDOWN = 60  # seconds between two "!emotes" answers, so viewers can't make the app spam chat
DECK_HTML = Path(__file__).parent / "ui" / "deck.html"
REMOTE_HTML = Path(__file__).parent / "ui" / "remote.html"
SCREENS_HTML = Path(__file__).parent / "ui" / "screens.html"
PNGTUBER_HTML = Path(__file__).parent / "ui" / "pngtuber.html"
ALERTS_HTML = Path(__file__).parent / "ui" / "alerts.html"
ART_JS = Path(__file__).parent / "ui" / "art.js"  # the mascot and icons, shared by the screens and the alerts
TALK_HOLD = 0.25  # seconds the avatar keeps talking after the level drops, so it doesn't flicker between words
SCREEN_SETTINGS = ("scene_map", "transition_seconds", "colors", "ending_minutes", "frame_size", "frame_ratio", "scene_ratio", "frame_shape", "scene_shape", "schedule", "bar_items", "recent", "puller")
TEST_ALERTS = {"follow": ("New follower", ""), "sub": ("Resub", "6 months, tier 1"), "bits": ("Cheer", "100 bits"),
               "power_up": ("Power-up", "Gigantify Kappa, 50 bits"), "raid": ("Raid", "42 viewers"),
               "streak": ("Watch streak", "5 streams in a row"), "donation": ("Charity donation", "5.00 EUR for Save the Bees")}
SOCKET_URL = "wss://sockets.streamlabs.com/socket.io/"  # Streamlabs Socket API (latest cheer, sub, follow, donation)
APP_ICON = Path(__file__).parent / "ui" / "icon.png"  # inside the package so --collect-data bundles it
MANIFEST = {
    "name": "Emote Deck remote", "short_name": "Emotes", "start_url": "/", "display": "fullscreen",
    "background_color": "#1E1B2E", "theme_color": "#1E1B2E",
    "icons": [{"src": "/icon.png", "sizes": "512x512", "type": "image/png"}],
}


def lan_ip() -> str | None:
    """The PC's address on the local network (what the phone must connect to), or None without a network."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # UDP connect sends nothing; it only makes the OS pick the outgoing interface
            ip = s.getsockname()[0]
    except OSError:
        return None
    return None if ip.startswith("127.") else ip


class LibraryFiles(StaticFiles):
    """Serves only emote images and sounds (never settings.json, which holds the spawn token).
    Files change in place (a replaced sound keeps its name), so browsers must revalidate every time."""

    async def get_response(self, path, scope):
        if Path(path).suffix.lower() not in ALLOWED_EXTENSIONS | AUDIO_EXTENSIONS:
            raise HTTPException(status_code=404)
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response

# Browser Source page: each spawn pops into the centre and plays its sound for HOLD ms,
# then image and sound fade out over FADE ms. Short sounds play once (no loop).
OVERLAY_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><style>
html, body { margin: 0; height: 100%; overflow: hidden; background: transparent; }
#unmute { position: fixed; top: 12px; left: 50%; transform: translateX(-50%); display: none; cursor: pointer;
          font: 600 16px system-ui; color: #fff; background: #e5484d; padding: 8px 16px; border-radius: 8px; }
/* Every emote gets a quick fade in/out (opacity, done in JS so it follows the display time). With no effect it
   also pops in (scale); an effect replaces the pop and animates transform. --dur is the display time.
   .spot places it (centred on its left/top), .emote moves (fx-*); its .face holds mirror/tilt and the color effect (c-*),
   so they combine with any motion. Only `transform`, never the translate/scale properties: Streamlabs' browser is
   Chromium < 104, which ignores those (emotes then hung down-right of their spot). */
.spot { position: absolute; left: 50%; top: 50%; width: 256px; transform: translate(-50%, -50%); }
.emote { --dur: 3s; animation: pop .9s cubic-bezier(.2, .9, .3, 1.3); }
.emote img { display: block; width: 100%; }
.face { position: relative; isolation: isolate; }
.c-flash   { animation: flash .4s steps(1) infinite; }
/* Rainbow bands sweep over the emote's own shape (the image is its mask) */
.c-rainbow::after { content: ""; position: absolute; inset: 0; mix-blend-mode: color; animation: rainbow 1.5s linear infinite;
  background: linear-gradient(90deg, #f00, #f80, #ff0, #0f0, #0ff, #00f, #f0f, #f00) 0 0 / 50% 100%;
  -webkit-mask: var(--src) center / contain no-repeat; mask: var(--src) center / contain no-repeat; }
@keyframes rainbow { to { background-position: -100% 0; } }  /* one band width: (100% - 50%) * -100% */
.fx-shake  { animation: shake .09s linear infinite; }
.fx-bounce { animation: bounce .5s ease-in-out infinite; }
.fx-spin   { animation: spin 1s linear infinite; }
.fx-pulse  { animation: pulse .6s ease-in-out infinite; }
.fx-wobble { animation: wobble .8s ease-in-out infinite; }
.fx-grow      { animation: grow var(--dur) ease-in forwards; }
.fx-shrink    { animation: shrink var(--dur) ease-in forwards; }
.fx-float     { animation: float var(--dur) ease-in-out forwards; }
.fx-swing     { animation: swing 1s ease-in-out infinite; transform-origin: top center; }
.fx-jelly     { animation: jelly .9s ease-in-out infinite; }
.fx-heartbeat { animation: heartbeat 1s ease-in-out infinite; }
.fx-spin-slow { animation: spin 4s linear infinite; }
.fx-zoom      { animation: zoom var(--dur) cubic-bezier(.5, 0, 1, .5) forwards; }
/* walk/run/throw/fly-by: the in-place part; spawnOne moves the .spot across the screen (left or right) */
.fx-walk      { animation: walk .5s ease-in-out infinite; transform-origin: bottom center; }
.fx-run       { animation: run .26s ease-in-out infinite; transform-origin: bottom center; }
.fx-throw     { animation: spin .6s linear infinite; }
.fx-fly-by    { animation: flap .35s ease-in-out infinite; }
.fx-drop      { animation: drop 1.2s linear forwards; transform-origin: bottom center; }
.fx-peek      { animation: peek var(--dur) ease-in-out forwards; transform-origin: bottom center; }
.fx-spiral-out { animation: spiral-out var(--dur) ease-in forwards; }
@keyframes shake  { 0%,100% { transform: translate(0,0) rotate(0); } 25% { transform: translate(-12px,6px) rotate(-6deg); }
                    50% { transform: translate(10px,-8px) rotate(5deg); } 75% { transform: translate(-8px,-6px) rotate(-4deg); } }
@keyframes bounce { 0%,100% { transform: translateY(0); } 50% { transform: translateY(-60px); } }
@keyframes spin   { to { transform: rotate(360deg); } }
@keyframes pulse  { 0%,100% { transform: scale(1); } 50% { transform: scale(1.18); } }
@keyframes grow      { to { transform: scale(2.2); } }
@keyframes shrink    { to { transform: scale(.3); } }
@keyframes float     { to { transform: translateY(-35vh); } }
@keyframes swing     { 0%,100% { transform: rotate(18deg); } 50% { transform: rotate(-18deg); } }
@keyframes flash     { 50% { filter: brightness(2.5) saturate(0); } }
@keyframes jelly     { 0%,100% { transform: scale(1,1); } 30% { transform: scale(1.25,.75); }
                       50% { transform: scale(.8,1.2); } 70% { transform: scale(1.1,.9); } }
@keyframes heartbeat { 0%,40%,100% { transform: scale(1); } 15% { transform: scale(1.25); } 30% { transform: scale(1.1); } }
@keyframes zoom      { to { transform: scale(6); } }
@keyframes walk      { 0%,100% { transform: rotate(-6deg); } 25%,75% { transform: translateY(-14px); } 50% { transform: rotate(6deg); } }
@keyframes run       { 0%,100% { transform: rotate(12deg); } 50% { transform: translateY(-24px) rotate(16deg); } }
@keyframes flap      { 50% { transform: scaleY(.8) rotate(-6deg); } }
/* Falls in from above the screen (its own height past the top edge), squashes on landing, bounces twice */
@keyframes drop { 0% { transform: translateY(calc(-100vh - 100%)); animation-timing-function: ease-in; }
                  45% { transform: translateY(0) scale(1.2, .8); animation-timing-function: ease-out; }
                  60% { transform: translateY(-15%); animation-timing-function: ease-in; }
                  72% { transform: translateY(0) scale(1.08, .92); animation-timing-function: ease-out; }
                  82% { transform: translateY(-4%); animation-timing-function: ease-in; } 92%, 100% { transform: translateY(0); } }
/* Placed on the bottom edge: rises until a quarter is still hidden, looks around, ducks back down */
@keyframes peek { 0%, 100% { transform: translateY(calc(100% + 16px)); } 20%, 80% { transform: translateY(calc(25% + 16px)); }
                  40% { transform: translateY(calc(25% + 16px)) rotate(-8deg); } 60% { transform: translateY(calc(25% + 16px)) rotate(8deg); } }
@keyframes spiral-out { 0% { transform: scale(0); } 10% { transform: scale(1.15); } 15%, 60% { transform: scale(1) rotate(0); }
                        100% { transform: scale(0) rotate(900deg); } }
@keyframes wobble { 0%,100% { transform: rotate(0) skewX(0); } 25% { transform: rotate(-12deg) skewX(8deg); }
                    75% { transform: rotate(12deg) skewX(-8deg); } }
@keyframes pop { 0% { transform: scale(0); } 35% { transform: scale(1.25); } 60% { transform: scale(.9); } 80%, 100% { transform: scale(1); } }
</style></head><body>
<div id="unmute">🔇 Sound blocked by the browser. Click here to enable</div><script>
const unmute = document.getElementById("unmute");
const SOUND_FADE = 0.6, IMAGE_FADE = 150;  // seconds, ms
let current = null;  // the spawn on screen: { els, source }; a new spawn replaces it fully

// Sounds are decoded once and played from memory (Web Audio): no fetch/decode delay per spawn.
const ctx = new AudioContext();
const buffers = new Map();  // url (includes sound_version) -> Promise<AudioBuffer>
const soundUrl = (ev) => `/static/${encodeURIComponent(ev.sound)}?v=${ev.sound_version}`;
function loadSound(url) {
  if (!buffers.has(url)) {
    buffers.set(url, fetch(url).then((r) => r.arrayBuffer()).then((b) => ctx.decodeAudioData(b))
      .catch((err) => { buffers.delete(url); throw err; }));
  }
  return buffers.get(url);
}
fetch("/images").then((r) => r.json()).then((list) => list.forEach((e) => e.sound && loadSound(soundUrl(e))));
unmute.onclick = () => { ctx.resume(); unmute.style.display = "none"; };  // the click unlocks audio

function stopCurrent() {
  if (!current) return;
  try { current.source?.stop(); } catch {}
  current.els.forEach((el) => el.remove());
  current = null;
}

async function playSound(url, volume, hold, me) {
  if (ctx.state !== "running") await ctx.resume().catch(() => {});
  if (ctx.state !== "running") unmute.style.display = "block";  // autoplay blocked (normal tab, not OBS)
  let buffer;
  try { buffer = await loadSound(url); } catch (err) { return console.warn("sound not loaded:", url, err); }
  if (current !== me) return;  // replaced while the sound was still loading
  const source = ctx.createBufferSource();
  const gain = ctx.createGain();
  source.buffer = buffer;
  source.connect(gain).connect(ctx.destination);
  const t = ctx.currentTime;
  gain.gain.setValueAtTime(volume, t);
  gain.gain.setValueAtTime(volume, t + hold);
  gain.gain.linearRampToValueAtTime(0, t + hold + SOUND_FADE);
  source.start(t);
  source.stop(t + hold + SOUND_FADE);  // short sounds just end; no loop
  me.source = source;
}

const events = new EventSource("/events");
let bootId = null;
events.addEventListener("hello", (e) => {
  // EventSource reconnects by itself after an app restart; reload so Streamlabs picks up overlay updates
  if (bootId && e.data !== bootId) location.reload();
  bootId = e.data;
});
// Where on screen [x, y] (0 = left/top, 1 = right/bottom); "random" picks a new spot per copy
const ANCHORS = { center: [.5, .5], top: [.5, 0], bottom: [.5, 1], left: [0, .5], right: [1, .5], "top-left": [0, 0], "top-right": [1, 0],
                  "bottom-left": [0, 1], "bottom-right": [1, 1] };
const EDGE = 16;  // px between an emote and the screen edge

function spawnOne(ev, position) {
  const spot = document.createElement("div");
  const el = document.createElement("div");
  const face = document.createElement("div");
  const img = document.createElement("img");
  // A fresh URL per trigger: Chromium shares one GIF animation per URL, so a reused URL resumes mid-loop instead of frame 0
  const src = "/static/" + encodeURIComponent(ev.filename) + "?n=" + ev.n;
  img.src = src;
  el.className = "emote fx-" + ev.animation;
  face.className = "face c-" + ev.color;
  face.style.setProperty("--src", `url("${src}")`);
  face.style.transform = `scaleX(${ev.mirror ? -1 : 1}) rotate(${ev.rotate}deg)`;
  spot.className = "spot";
  spot.style.width = ev.size + "px";
  el.style.setProperty("--dur", ev.duration + "s");
  let [fx, fy] = position === "random" ? [Math.random(), Math.random()] : ANCHORS[position] || ANCHORS.center;
  if (ev.animation === "peek") fy = 1;  // always peeks up from the bottom edge
  // Keep the whole emote on screen, using its real height (a wide GIF is less tall than its width). One bigger
  // than the screen is centred on that axis instead of pinned to an edge.
  const at = (f, room, extent) => (extent + 2 * EDGE >= room ? room / 2 : extent / 2 + EDGE + f * (room - extent - 2 * EDGE));
  const place = () => {
    const height = img.naturalWidth ? ev.size * img.naturalHeight / img.naturalWidth : ev.size;
    spot.style.left = at(fx, innerWidth, ev.size) + "px";
    spot.style.top = at(fy, innerHeight, height) + "px";
  };
  place();
  img.addEventListener("load", place);
  face.append(img);
  el.append(face);
  spot.append(el);
  document.body.append(spot);
  spot.getAnimations({ subtree: true }).forEach((a) => (a.playbackRate = ev.speed));  // before the fade, which keeps real time
  // Height (px from its spot) along the way, t = 0..1: a straight line, a wave, or a lob that starts and ends below the screen
  const top = parseFloat(spot.style.top);
  const path = { walk: () => 0, run: () => 0, "fly-by": (t) => Math.sin(t * 4 * Math.PI) * innerHeight * .1,
                 throw: (t) => (innerHeight - top + ev.size) * (2 * t - 1) ** 2 }[ev.animation];
  if (path) {
    // Cross from off one edge to off the other over the whole display time (real time, like the fade). Flipping the
    // spot when going left turns the emote (and the run's forward lean) to face where it goes.
    const dir = ev.both_ways && Math.random() < .5 ? -1 : 1, left = parseFloat(spot.style.left), off = ev.size / 2 + EDGE;
    const [from, to] = dir > 0 ? [-off, innerWidth + off] : [innerWidth + off, -off];
    const frames = Array.from({ length: 41 }, (_, i) => i / 40).map((t) => ({
      transform: `translate(-50%, -50%) translate(${from + (to - from) * t - left}px, ${path(t)}px) scaleX(${dir})` }));
    spot.animate(frames, { duration: ev.duration * 1000 + IMAGE_FADE, fill: "forwards" });
  }
  return spot;
}

let spawns = 0;
events.onmessage = (e) => {
  const ev = JSON.parse(e.data);
  ev.n = ++spawns;  // copies of one trigger share a URL, so they stay in step
  stopCurrent();
  const me = { els: [], source: null };
  for (let i = 0; i < ev.count; i++) me.els.push(spawnOne(ev, ev.count > 1 ? "random" : ev.position));
  current = me;
  const total = ev.duration * 1000 + IMAGE_FADE;
  const fades = me.els.map((el) => el.animate(
    [{ opacity: 0 }, { opacity: 1, offset: IMAGE_FADE / total }, { opacity: 1, offset: 1 - IMAGE_FADE / total }, { opacity: 0 }],
    { duration: total, fill: "forwards" }));
  fades[0].onfinish = () => { if (current === me) stopCurrent(); };
  if (ev.sound) playSound(soundUrl(ev), ev.volume / 100, ev.duration, me);
};
</script></body></html>"""


class HTTPServerManager:
    """Owns the library, the uvicorn server thread and the overlay listeners."""

    def __init__(self, config):
        self.config = config
        self.library = Library(config.library_dir)
        self.port = config.port
        self._clients: set[asyncio.Queue] = set()
        self._chat_task: asyncio.Task | None = None
        self.streamlabs = Streamlabs(self._on_scene_change)
        self._streamlabs_task: asyncio.Task | None = None
        self._screen_clients: set[asyncio.Queue] = set()
        self.screen = "none"  # what the stream screens show: one of SCREENS, or "none"
        self._screen_since = time.time()  # the Ending soon timer counts from here
        self.socket = StreamlabsSocket()
        self._socket_task: asyncio.Task | None = None
        self.eventsub = EventSub()
        self._eventsub_task: asyncio.Task | None = None
        self._alert_clients: set[asyncio.Queue] = set()
        self.mic = Mic()
        self._mic_task: asyncio.Task | None = None
        self._mic_lock = asyncio.Lock()  # two quick on/off toggles must not open two streams
        self._tuber_clients: set[asyncio.Queue] = set()
        self._talking = False
        self._threshold = 100  # "Talk above"; kept in memory so the 20 Hz watcher never reads settings.json
        self._remote_server: uvicorn.Server | None = None
        self._remote_task: asyncio.Task | None = None
        self._remote_lock = asyncio.Lock()  # two quick on/off toggles must not interleave
        self._loop: asyncio.AbstractEventLoop | None = None
        self.hotkey_status = "Hotkeys only work while the app window has focus."
        self.chat_status = "off"
        self.twitch = TwitchAccount(self.library.library_dir / "twitch.json", getattr(config, "twitch_client_id", ""),
                                    getattr(config, "twitch_oauth", OAUTH))
        self._login_task: asyncio.Task | None = None
        self._outbox: asyncio.Queue = asyncio.Queue(5)  # bounded: a long disconnect must not pile up auto-posts
        self._last_list = time.monotonic()  # the first auto-post waits one interval after start
        self.update: dict | None = None  # newer release found on GitHub: {"version", "url", "sha256"}
        self.restart_into: Path | None = None  # set after an update: the app starts this exe once it has shut down
        self.quit = lambda: None  # closes the app window; set by __main__
        self._last_spawn = {"*": 0.0}  # monotonic time of the last spawn, overall ("*") and per emote
        self._boot_id = str(time.time_ns())  # overlays reload when this changes, i.e. the app restarted
        self._server = uvicorn.Server(uvicorn.Config(
            self._create_app(),
            host=config.host,
            port=config.port,
            log_config=None,  # default log config crashes in a --windowed exe (sys.stdout is None)
            timeout_graceful_shutdown=1,  # open overlay streams would otherwise block shutdown
        ))
        self._thread: threading.Thread | None = None

    def _create_app(self) -> FastAPI:
        @asynccontextmanager
        async def lifespan(app):
            self._loop = asyncio.get_running_loop()
            self._restart_chat()
            self._restart_streamlabs()
            self._restart_socket()
            self._restart_eventsub()
            await self._restart_remote()
            await self._restart_mic()
            auto_list = asyncio.create_task(self._auto_post_list())
            update_check = None
            if getattr(self.config, "can_update", False) and __version__ != "dev":
                update_check = asyncio.create_task(self._check_updates())
            yield
            auto_list.cancel()
            if update_check:
                update_check.cancel()
            for task in (self._chat_task, self._login_task, self._streamlabs_task, self._socket_task, self._eventsub_task):
                if task:
                    task.cancel()
            await self._stop_remote()
            if self._mic_task:
                self._mic_task.cancel()
            self.mic.stop()

        app = FastAPI(title="StreamLabs Emote Spawner", lifespan=lifespan)
        # DNS rebinding: a website re-pointing its own domain at 127.0.0.1 would otherwise read our pages as same-origin
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

        @app.get("/health")
        async def health():
            return {"status": "ok", "images": len(self.library.list_images())}

        @app.get("/images")
        async def images():
            return self.library.list_images()

        def spawn_token(token: str = ""):
            # Spawn links are plain GETs for chat bots, so any website could hit them; a secret token stops that.
            if not secrets.compare_digest(token.encode(), self.library.app_settings()["token"].encode()):
                raise HTTPException(status_code=403, detail="Missing or wrong token. Copy the spawn link from the app's settings.")

        @app.get("/spawn/random", dependencies=[Depends(spawn_token)])
        async def spawn_random():
            ready = [e["filename"] for e in self.library.list_images() if self._ready(e["filename"])]
            if not ready:
                raise HTTPException(status_code=429, detail="All emotes are on cooldown (or the library is empty)")
            return self._broadcast(random.choice(ready))

        @app.get("/spawn/{filename}", dependencies=[Depends(spawn_token)])
        async def spawn(filename: str):
            name = self._emote_path(filename).name
            if not self._ready(name):
                raise HTTPException(status_code=429, detail="On cooldown")
            return self._broadcast(name)

        @app.get("/overlay", response_class=HTMLResponse)
        async def overlay():
            return OVERLAY_HTML

        def event_stream(request: Request, clients: set, first: dict | None = None):
            """Server-sent events: a "hello" with the boot id (overlays reload after an app restart), then each message."""
            queue: asyncio.Queue = asyncio.Queue()
            clients.add(queue)
            if first is not None:
                queue.put_nowait(first)

            async def stream():
                yield f"event: hello\ndata: {self._boot_id}\n\n"
                try:
                    while not await request.is_disconnected():
                        try:
                            yield f"data: {json.dumps(await asyncio.wait_for(queue.get(), 15))}\n\n"
                        except asyncio.TimeoutError:
                            yield ": ping\n\n"  # keep-alive; also lets us notice disconnects
                finally:
                    clients.discard(queue)

            return StreamingResponse(stream(), media_type="text/event-stream")

        @app.get("/events")
        async def events(request: Request):
            return event_stream(request, self._clients)

        # Stream screens (Starting soon, BRB, Ending soon, Offline, top bar, border): one shared Browser Source
        @app.get("/screens", include_in_schema=False)
        async def screens_page():
            return FileResponse(SCREENS_HTML, headers={"Cache-Control": "no-cache"})

        @app.get("/screens/character/{name}", include_in_schema=False)
        async def character(name: str):
            """The uploaded transition character; only the current one (each upload gets a new name, so it can be cached)."""
            path = self.library.library_dir / "screens" / name
            if name != self.library.app_settings()["puller"]["image"] or not path.is_file():
                raise HTTPException(status_code=404)
            return FileResponse(path)

        @app.get("/screen-events")
        async def screen_events(request: Request):
            return event_stream(request, self._screen_clients, self.screen_state())

        @app.get("/screen-state")
        async def screen_state():
            return self.screen_state()

        # PNGtuber avatar: its own Browser Source
        @app.get("/pngtuber", include_in_schema=False)
        async def pngtuber_page():
            return FileResponse(PNGTUBER_HTML, headers={"Cache-Control": "no-cache"})

        @app.get("/pngtuber/frame/{frame}/{name}", include_in_schema=False)
        async def pngtuber_frame(frame: str, name: str):
            """An uploaded avatar image; only the current one per frame (each upload gets a new name, so it can be cached)."""
            path = self.library.library_dir / "pngtuber" / frame / name
            if frame not in PNGTUBER_FRAMES or name != self.library.app_settings()["pngtuber"][frame] or not path.is_file():
                raise HTTPException(status_code=404)
            return FileResponse(path)

        @app.get("/pngtuber-events")
        async def pngtuber_events(request: Request):
            return event_stream(request, self._tuber_clients, self.tuber_state())

        # Alerts (follows, subs, bits, …): their own Browser Source
        @app.get("/alerts", include_in_schema=False)
        async def alerts_page():
            return FileResponse(ALERTS_HTML, headers={"Cache-Control": "no-cache"})

        @app.get("/art.js", include_in_schema=False)
        async def art():
            return FileResponse(ART_JS, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

        @app.get("/alerts/sound/{kind}/{name}", include_in_schema=False)
        async def alert_sound(kind: str, name: str):
            """An uploaded alert sound; only the current one per kind."""
            path = self.library.library_dir / "alerts" / kind / name
            if kind not in ALERT_KINDS or name != self.library.app_settings()["alerts"][kind]["sound"] or not path.is_file():
                raise HTTPException(status_code=404)
            return FileResponse(path)

        @app.get("/alert-events")
        async def alert_events(request: Request):
            return event_stream(request, self._alert_clients, {"colors": self.library.app_settings()["colors"]})

        @app.get("/", include_in_schema=False)
        async def deck():
            return FileResponse(DECK_HTML)

        @app.exception_handler(LibraryError)
        async def library_error(request, exc):
            return JSONResponse({"detail": str(exc)}, status_code=400)

        app.include_router(self._api_router())
        app.mount("/static", LibraryFiles(directory=self.library.library_dir), name="static")
        return app

    def _api_router(self) -> APIRouter:
        """Deck management API, used by the app window only."""

        def guard(request: Request):
            # Any website open in the user's browser can send requests to 127.0.0.1. Requiring a custom header
            # forces a CORS preflight we never answer, and the Host check stops DNS-rebinding pages.
            hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
            if request.headers.get("x-emote-deck") != "1" or request.headers.get("host") not in hosts:
                raise HTTPException(status_code=403, detail="Forbidden")

        async def upload(request: Request, filename: str, tmp: str) -> Path:
            body = await request.body()
            if len(body) > MAX_FILE_SIZE_MB * 1024 * 1024:
                raise HTTPException(status_code=413, detail=f"File too large (max {MAX_FILE_SIZE_MB}MB)")
            path = Path(tmp) / Path(filename).name  # keep the original name; Library validates it
            path.write_bytes(body)
            return path

        emote = self._emote_path
        api = APIRouter(prefix="/api", dependencies=[Depends(guard)])

        @api.get("/info")
        async def info():
            return {"overlay_url": f"{self.base_url}/overlay", "overlays": len(self._clients), "animations": ANIMATIONS, "colors": COLORS, "positions": POSITIONS,
                    "screens_url": f"{self.base_url}/screens", "screens": len(self._screen_clients), "screen": self.screen,
                    "alerts_url": f"{self.base_url}/alerts", "alert_pages": len(self._alert_clients), "eventsub": self.eventsub.status,
                    "pngtuber_url": f"{self.base_url}/pngtuber", "pngtubers": len(self._tuber_clients), "mic": self.mic.status, "socket": self.socket.status + (f". Last event: {self.socket.last_event}" if self.socket.last_event else ""),
                    "chat": self.chat_status, "streamlabs": self.streamlabs.status, "twitch": {"login": self.twitch.login, "status": self.twitch.status},
                    "hotkeys": self.hotkey_status, "remote": self.remote_status,
                    "version": __version__, "update": self.update and self.update["version"]}

        @api.post("/spawn/{filename}")
        async def spawn(filename: str):
            return self._broadcast(emote(filename).name)

        @api.get("/settings")
        async def get_settings():
            return self.library.app_settings()

        @api.patch("/settings")
        async def update_settings(changes: dict = Body(...)):
            old = self.library.app_settings()
            result = self.library.update_app_settings(changes)
            if result["channel"] != old["channel"]:  # restarting drops live connections, so only when it changed
                self._restart_chat()
            if result["streamlabs_token"] != old["streamlabs_token"]:
                self._restart_streamlabs()
            if result["remote_enabled"] != old["remote_enabled"]:
                await self._restart_remote()
            if result["socket_token"] != old["socket_token"]:
                self._restart_socket()
            if result["scene_map"] != old["scene_map"]:
                self._on_scene_change()  # the current Streamlabs scene may show another screen now
            if any(result[k] != old[k] for k in SCREEN_SETTINGS):
                self._push_screens()
            if result["colors"] != old["colors"]:
                self._push_alerts({"colors": result["colors"]})
            new, was = result["pngtuber"], old["pngtuber"]
            self._threshold = new["threshold"]  # takes effect on the next tick
            if (new["enabled"], new["mic"]) != (was["enabled"], was["mic"]):
                await self._restart_mic()
            if new != was:
                self._push_tuber(self.tuber_state())
            return result

        @api.post("/pngtuber/frame/{frame}")
        async def upload_frame(request: Request, frame: str, filename: str, remove_background: bool = False):
            if frame not in PNGTUBER_FRAMES:
                raise HTTPException(status_code=404, detail="Unknown frame")
            with tempfile.TemporaryDirectory() as tmp:
                src = await upload(request, filename, tmp)
                try:
                    name = await asyncio.to_thread(store_character, src, self.library.library_dir / "pngtuber" / frame, remove_background)
                except ValueError as e:
                    raise HTTPException(status_code=400, detail=str(e))
            return await update_settings({"pngtuber": {**self.library.app_settings()["pngtuber"], frame: name}})

        @api.post("/alerts/sound/{kind}")
        async def upload_alert_sound(request: Request, kind: str, filename: str):
            if kind not in ALERT_KINDS:
                raise HTTPException(status_code=404, detail="Unknown alert")
            with tempfile.TemporaryDirectory() as tmp:
                name = self.library.store_alert_sound(kind, await upload(request, filename, tmp))
            alerts = self.library.app_settings()["alerts"]
            return await update_settings({"alerts": {**alerts, kind: {**alerts[kind], "sound": name}}})

        @api.delete("/alerts/sound/{kind}")
        async def remove_alert_sound(kind: str):
            if kind not in ALERT_KINDS:
                raise HTTPException(status_code=404, detail="Unknown alert")
            alerts = self.library.app_settings()["alerts"]
            result = await update_settings({"alerts": {**alerts, kind: {**alerts[kind], "sound": ""}}})
            for old in (self.library.library_dir / "alerts" / kind).glob("*"):
                old.unlink(missing_ok=True)
            return result

        @api.post("/alerts/test/{kind}")
        async def test_alert(kind: str, big: bool = False):
            """Show an example alert (even when that alert is turned off), without touching the top bar."""
            if kind not in ALERT_KINDS:
                raise HTTPException(status_code=404, detail="Unknown alert")
            title, detail = TEST_ALERTS[kind]
            self._show_alert({"kind": kind, "title": title, "name": "TestViewer", "detail": "10000 bits" if big else detail, "big": big}, force=True)
            return {"alert_pages": len(self._alert_clients)}

        @api.get("/pngtuber/mics")
        async def mics():
            return await asyncio.to_thread(input_devices)

        @api.get("/pngtuber/level")
        async def mic_level():
            return {"level": round(self.mic.level, 1), "talking": self._talking, "status": self.mic.status}

        @api.post("/screens/character")
        async def upload_character(request: Request, filename: str, remove_background: bool = False):
            with tempfile.TemporaryDirectory() as tmp:
                src = await upload(request, filename, tmp)
                try:  # a long GIF takes a few seconds: off the server loop
                    name = await asyncio.to_thread(store_character, src, self.library.library_dir / "screens", remove_background)
                except ValueError as e:
                    raise HTTPException(status_code=400, detail=str(e))
            return await update_settings({"puller": {**self.library.app_settings()["puller"], "image": name}})

        @api.post("/screen/{screen}")
        async def show_screen(screen: str):
            """Show a screen right now (the next Streamlabs scene switch takes over again)."""
            if screen not in (*SCREENS, "none"):
                raise HTTPException(status_code=404, detail="Unknown screen")
            self._set_screen(screen)
            return {"screen": self.screen, "screens": len(self._screen_clients)}

        @api.post("/settings/token")
        async def new_token():
            return {"token": self.library.regenerate_token()}

        @api.post("/twitch/login")
        async def twitch_login():
            try:
                device = await self.twitch.start_login()
            except (TwitchAuthError, OSError) as e:
                raise HTTPException(status_code=502, detail=f"Can't reach Twitch: {e}")
            if self._login_task:
                self._login_task.cancel()
            self._login_task = asyncio.create_task(self._finish_login(device))
            url = device["verification_uri"]
            return {"code": device["user_code"], "url": url if url.startswith("https://www.twitch.tv/") else "https://www.twitch.tv/activate"}

        @api.post("/twitch/logout")
        async def twitch_logout():
            if self._login_task:
                self._login_task.cancel()
            self.twitch.logout()
            self.twitch.status = ""
            self._restart_chat()
            self._restart_eventsub()
            return {"ok": True}

        @api.post("/update")
        async def install_update():
            if not self.update:
                raise HTTPException(status_code=409, detail="No update available.")
            exe = Path(sys.executable)
            try:
                await asyncio.to_thread(updater.install, exe, self.update["url"], self.update["sha256"])
            except (OSError, ValueError) as e:
                raise HTTPException(status_code=502, detail=f"Update failed: {e}")
            self.restart_into = exe
            self._loop.call_later(0.5, self.quit)  # let this answer reach the window first
            return {"ok": True}

        @api.post("/chat/emote-list")
        async def post_list():
            if not self.post_emote_list():
                raise HTTPException(status_code=409, detail="Connect your Twitch account and set your channel first.")
            return {"ok": True}

        @api.get("/scenes")
        async def scenes():
            return self.scene_state()

        @api.post("/scenes/{scene_id}")
        async def switch_scene(scene_id: str):
            return await self.switch_scene(scene_id)

        @api.get("/remote")
        async def remote_info():
            cfg, ip = self.library.app_settings(), lan_ip()
            address = f"http://{ip}:{self.config.remote_port}" if ip else None
            qr = None
            if cfg["remote_enabled"] and address:
                qr = segno.make(f"{address}/pair?key={cfg['remote_token']}", error="m").svg_data_uri(
                    scale=6, border=2, dark="#1E1B2E", light="#FFFFFF")
            return {"enabled": cfg["remote_enabled"], "status": self.remote_status, "address": address, "qr": qr}

        @api.post("/settings/remote-token")
        async def new_remote_token():
            self.library.regenerate_token("remote_token")  # paired phones stop working; the QR changes
            return {"ok": True}

        @api.get("/emotes")
        async def list_emotes():
            return self.library.list_images()

        @api.post("/emotes")
        async def add_emote(request: Request, filename: str):
            with tempfile.TemporaryDirectory() as tmp:
                return {"filename": self.library.add_image(await upload(request, filename, tmp))}

        @api.patch("/emotes/{filename}")
        async def update_emote(filename: str, changes: dict = Body(...)):
            self.library.update_settings(emote(filename).name, changes)
            return self.library.settings(filename)

        @api.post("/emotes/{filename}/rename")
        async def rename_emote(filename: str, name: str = Body(..., embed=True)):
            return {"filename": self.library.rename_image(emote(filename).name, name)}

        @api.put("/order")
        async def set_order(order: list[str] = Body(...)):
            self.library.update_app_settings({"order": order})
            return {"ok": True}

        @api.delete("/emotes/{filename}")
        async def delete_emote(filename: str):
            self.library.delete_image(emote(filename).name)
            return {"ok": True}

        @api.put("/emotes/{filename}/sound")
        async def set_sound(request: Request, filename: str, sound: str):
            with tempfile.TemporaryDirectory() as tmp:
                return {"sound": self.library.set_sound(emote(filename).name, await upload(request, sound, tmp))}

        @api.delete("/emotes/{filename}/sound")
        async def remove_sound(filename: str):
            self.library.remove_sound(emote(filename).name)
            return {"ok": True}

        return api

    def _emote_path(self, filename: str) -> Path:
        # Use the stored spelling: on case-insensitive disks (macOS, Windows) "KAPPA.PNG" would otherwise slip past
        # the per-emote cooldown and miss the emote's settings
        wanted = Path(filename).name.casefold()
        real = next((p.name for p in self.library.library_dir.iterdir()  # names only: cheaper than list_images() per request
                     if p.name.casefold() == wanted and p.suffix.lower() in ALLOWED_EXTENSIONS and p.is_file()), None)
        if real is None:  # unknown, or not an emote (e.g. its sound)
            raise HTTPException(status_code=404, detail=f"Emote not found: {filename}")
        return self.library.library_dir / real

    def fire_pad(self, index: int):
        """Fire the pad at this deck position. Thread-safe (called by the hotkey listener)."""
        def fire():
            emotes = self.library.list_images()
            if 0 <= index < len(emotes):
                self._broadcast(emotes[index]["filename"])
        if self._loop:
            try:
                self._loop.call_soon_threadsafe(fire)
            except RuntimeError:  # loop closed while the app shuts down
                pass

    @property
    def remote_status(self) -> str:
        task, server, port = self._remote_task, self._remote_server, self.config.remote_port
        if not task:
            return "off"
        if task.done():
            return f"Can't listen on port {port}: another program is using it, or the firewall blocked it."
        return f"Listening on port {port}" if server.started else "Starting…"

    def _remote_app(self) -> FastAPI:
        """What a paired phone can reach: the pad list, the pad images and a fire button. Nothing else."""
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

        def key_ok(value: str) -> bool:
            return secrets.compare_digest(value.encode(), self.library.app_settings()["remote_token"].encode())

        def paired(request: Request):
            if not key_ok(request.cookies.get("remote", "")):
                raise HTTPException(status_code=401, detail="Not paired")

        @app.get("/pair")
        async def pair(key: str = ""):
            if not key_ok(key):
                raise HTTPException(status_code=403, detail="Wrong or old pairing key. Scan the QR code in Emote Deck again.")
            response = RedirectResponse("/", status_code=303)
            response.set_cookie("remote", key, max_age=365 * 24 * 3600, httponly=True, samesite="strict")
            return response

        @app.get("/")
        async def page():
            return FileResponse(REMOTE_HTML, headers={"Cache-Control": "no-cache"})

        @app.get("/manifest.webmanifest")
        async def manifest():
            return JSONResponse(MANIFEST, media_type="application/manifest+json")

        @app.get("/icon.png")
        async def icon():
            return FileResponse(APP_ICON)

        @app.get("/api/emotes", dependencies=[Depends(paired)])
        async def emotes():
            result = []
            for e in self.library.list_images():
                try:  # v is a cache-buster; microseconds keep it below 2**53 so JSON/JS stay exact
                    result.append({"filename": e["filename"], "v": (self.library.library_dir / e["filename"]).stat().st_mtime_ns // 1000})
                except OSError:  # deleted since listing
                    pass
            return result

        @app.post("/api/fire/{filename}", dependencies=[Depends(paired)])
        async def fire(filename: str, request: Request):
            if request.headers.get("x-remote") != "1":  # a custom header can't be sent cross-site without a CORS preflight
                raise HTTPException(status_code=403, detail="Forbidden")
            return {"overlays": self._broadcast(self._emote_path(filename).name)["overlays"]}  # the streamer's own device: no cooldown

        @app.get("/api/scenes", dependencies=[Depends(paired)])
        async def scenes():
            return self.scene_state()

        @app.post("/api/scenes/{scene_id}", dependencies=[Depends(paired)])
        async def switch_scene(scene_id: str, request: Request):
            if request.headers.get("x-remote") != "1":
                raise HTTPException(status_code=403, detail="Forbidden")
            return await self.switch_scene(scene_id)

        @app.get("/img/{filename}", dependencies=[Depends(paired)])
        async def image(filename: str):
            return FileResponse(self._emote_path(filename), headers={"Cache-Control": "no-cache"})

        return app

    async def _stop_remote(self):
        if self._remote_task:
            self._remote_server.should_exit = True
            try:
                await asyncio.wait_for(self._remote_task, 5)
            except Exception:
                pass
            finally:
                self._remote_task = self._remote_server = None

    async def _restart_remote(self):
        """Start or stop the phone remote listener from the settings. Runs on the server loop."""
        async with self._remote_lock:
            await self._stop_remote()
            if not self.library.app_settings()["remote_enabled"]:
                return
            server = uvicorn.Server(uvicorn.Config(
                self._remote_app(), host=self.config.remote_host, port=self.config.remote_port,
                log_config=None, lifespan="off", timeout_graceful_shutdown=1,
            ))

            async def run():
                try:
                    await server.serve()
                except SystemExit:  # uvicorn exits when it can't bind the port; that must not stop the main server
                    pass

            self._remote_server, self._remote_task = server, asyncio.create_task(run())

    def _restart_chat(self):
        """(Re)join the Twitch channel from the settings. Runs on the server loop."""
        if self._chat_task:
            self._chat_task.cancel()
            self._chat_task = None
        channel = self.library.app_settings()["channel"].lower()
        self.chat_status = "off"
        if channel:
            def set_status(status):
                self.chat_status = status
            irc = getattr(self.config, "irc", TWITCH_IRC)
            self._chat_task = asyncio.create_task(
                run_chat(channel, self._on_chat, set_status, irc, self.twitch.credentials, self._outbox))

    def _restart_streamlabs(self):
        """(Re)connect to Streamlabs Desktop from the token setting. Runs on the server loop."""
        if self._streamlabs_task:
            self._streamlabs_task.cancel()
            self._streamlabs_task = None
        self.streamlabs = Streamlabs(self._on_scene_change)
        token = self.library.app_settings()["streamlabs_token"]
        if token:
            self._streamlabs_task = asyncio.create_task(self.streamlabs.run(self.config.streamlabs_url, token))

    def _restart_socket(self):
        """(Re)connect to the Streamlabs Socket API from the token setting. Runs on the server loop."""
        if self._socket_task:
            self._socket_task.cancel()
            self._socket_task = None
        self.socket = StreamlabsSocket()
        token = self.library.app_settings()["socket_token"]
        if token:
            url = getattr(self.config, "streamlabs_socket_url", SOCKET_URL)
            self._socket_task = asyncio.create_task(self.socket.run(url, token, self._on_supporter))

    def _restart_eventsub(self):
        """(Re)connect to Twitch EventSub with the Twitch login. Runs on the server loop."""
        if self._eventsub_task:
            self._eventsub_task.cancel()
            self._eventsub_task = None
        self.eventsub = EventSub()
        self._eventsub_task = asyncio.create_task(self.eventsub.run(
            self.twitch.credentials, self.twitch.client_id, self._on_alert, lambda: self.library.app_settings()["alerts"]["big_bits"],
            getattr(self.config, "eventsub_url", EVENTSUB_URL), getattr(self.config, "helix", HELIX)))

    def _on_supporter(self, item: str, info: dict):
        """Streamlabs Socket API: a cheer, sub, follow or donation. What EventSub is subscribed to comes from there
        (with power-ups, raids, …), so it is skipped here: no double alerts. Tips always come from here."""
        if {"follow": "channel.follow", "sub": "channel.subscribe", "cheer": "channel.bits.use"}.get(item) in self.eventsub.active:
            return
        bits = info["detail"].split(" ")[0]
        big = item == "cheer" and bits.isdigit() and int(bits) >= self.library.app_settings()["alerts"]["big_bits"]
        self._on_alert({"kind": "bits" if item == "cheer" else item, "big": big, **info,
                        "title": {"cheer": "Cheer", "sub": "New subscriber", "follow": "New follower", "donation": "Donation"}[item]})

    def _on_alert(self, alert: dict):
        """An event for the alerts: remember it for the top bar (survives restarts), then show it."""
        self._show_alert(alert)  # first: a settings.json that can't be written must not swallow the alert
        item = {"follow": "follow", "sub": "sub", "bits": "cheer", "donation": "donation"}.get(alert["kind"])
        if item:
            recent = self.library.app_settings()["recent"]
            recent[item] = {"name": alert["name"], "detail": alert["detail"]}
            self.library.update_app_settings({"recent": recent})
            self._push_screens()

    def _show_alert(self, alert: dict, force: bool = False):
        cfg = self.library.app_settings()["alerts"]
        kind = cfg[alert["kind"]]
        if kind["on"] or force:
            sound = kind["sound"] and f"/alerts/sound/{alert['kind']}/{kind['sound']}"
            self._push_alerts({"alert": {**alert, "sound": sound, "volume": kind["volume"], "duration": cfg["duration"]}})

    def _push_alerts(self, message: dict):
        """Send to every open alerts page. Must run on the server loop."""
        for queue in self._alert_clients:
            queue.put_nowait(message)

    def _on_scene_change(self):
        """Streamlabs switched scenes (or the scene map changed): show the screen mapped to that scene.
        While Streamlabs is disconnected (no active scene) the screens keep what they show."""
        active = self.streamlabs.active
        if active is not None:
            self._set_screen(self.library.app_settings()["scene_map"].get(active, "none"))

    def _set_screen(self, screen: str):
        if screen != self.screen:
            self.screen, self._screen_since = screen, time.time()
        self._push_screens()

    def screen_state(self) -> dict:
        """Everything the stream screens page shows; sent on connect and after every change."""
        cfg = self.library.app_settings()
        total = cfg["ending_minutes"] * 60
        left = max(0.0, total - (time.time() - self._screen_since)) if self.screen == "ending" else total
        return {"screen": self.screen, "transition": cfg["transition_seconds"], "colors": cfg["colors"],
                "ending_total": total, "ending_left": round(left, 1), "frame_size": cfg["frame_size"],
                "frame_ratio": cfg["scene_ratio"].get(self.streamlabs.active, cfg["frame_ratio"]), 
                "frame_shape": cfg["scene_shape"].get(self.streamlabs.active, cfg["frame_shape"]),
                "upcoming": upcoming(cfg["schedule"], datetime.now()),
                "bar": [item for item in BAR_ITEMS if cfg["bar_items"][item]], "recent": cfg["recent"], "puller": cfg["puller"]}

    def _push_screens(self):
        """Send the current state to every open stream screens page. Must run on the server loop."""
        if self._screen_clients:
            state = self.screen_state()
            for queue in self._screen_clients:
                queue.put_nowait(state)

    async def _restart_mic(self):
        """Open the microphone while the PNGtuber is on (never otherwise), and follow its level. Runs on the server loop."""
        async with self._mic_lock:
            if self._mic_task:
                self._mic_task.cancel()
                self._mic_task = None
            cfg = self.library.app_settings()["pngtuber"]  # read inside the lock: the latest toggle wins
            self._threshold = cfg["threshold"]
            await asyncio.to_thread(self.mic.stop)
            if cfg["enabled"]:
                await asyncio.to_thread(self.mic.start, cfg["mic"])
                self._mic_task = asyncio.create_task(self._watch_mic())
            self._set_talking(False)

    async def _watch_mic(self):
        """20 times a second: talking from when the level reaches the threshold until it stayed below it for TALK_HOLD."""
        quiet_since, sent = None, 0.0
        while True:
            await asyncio.sleep(0.05)
            now = time.monotonic()
            if self.mic.level >= self._threshold:
                quiet_since = None
                self._set_talking(True)
            elif self._talking:
                quiet_since = quiet_since or now
                if now - quiet_since >= TALK_HOLD:
                    self._set_talking(False)
            # how loud above the threshold (0 to 1, full at 30 above it): the page moves the avatar with each syllable
            voice = round(min(1.0, max(0.0, (self.mic.level - self._threshold) / 30)), 2) if self._talking else 0.0
            if abs(voice - sent) >= 0.05 or (voice == 0 and sent):
                sent = voice
                self._push_tuber({"voice": voice})

    def _set_talking(self, talking: bool):
        if talking != self._talking:
            self._talking = talking
            self._push_tuber({"talking": talking})

    def tuber_state(self) -> dict:
        """Everything the PNGtuber page shows; sent on connect and after every settings change."""
        cfg = self.library.app_settings()["pngtuber"]
        return {"frames": {f: cfg[f] and f"/pngtuber/frame/{f}/{cfg[f]}" for f in PNGTUBER_FRAMES},
                "motion": cfg["motion"], "intensity": cfg["intensity"], "speed": cfg["speed"], "sparkles": cfg["sparkles"],
                **{k: cfg[k] for k in ("ring", "ring_color", "ring_size", "ring_y")}, "talking": self._talking}

    def _push_tuber(self, message: dict):
        """Send to every open PNGtuber page. Must run on the server loop."""
        for queue in self._tuber_clients:
            queue.put_nowait(message)

    def scene_state(self) -> dict:
        sl = self.streamlabs
        return {"status": sl.status, "scenes": sl.scenes, "active": sl.active}

    async def switch_scene(self, scene_id: str) -> dict:
        try:
            await self.streamlabs.switch(scene_id)
        except Exception as e:  # StreamlabsError, or the connection died / timed out under us
            raise HTTPException(status_code=409, detail=str(e) or "Streamlabs Desktop did not answer.")
        return self.scene_state()

    async def _check_updates(self):
        """At startup and then hourly (GitHub allows 60 unauthenticated calls an hour), so a long session sees a new release."""
        while True:
            try:
                release = await asyncio.to_thread(updater.latest_release, self.config.update_repo)
                if release and updater.newer(release["version"], __version__):
                    self.update = release
            except Exception:  # offline, no releases yet or an odd reply: try again next hour, never end the loop
                pass
            await asyncio.sleep(3600)

    async def _finish_login(self, device: dict):
        self.twitch.status = f"Enter code {device['user_code']} on twitch.tv/activate"
        try:
            await self.twitch.finish_login(device)
        except (TwitchAuthError, OSError) as e:
            self.twitch.status = str(e)
            return
        self.twitch.status = ""
        self._restart_chat()  # reconnect logged in, so the app can post
        self._restart_eventsub()

    def emote_list(self) -> list[str]:
        """Chat messages listing every command, split at Twitch's 500-character limit."""
        commands = dict.fromkeys(f"!{e['command']}" for e in self.library.list_images() if e["chat"])
        messages, line = [], "Emotes:"
        for command in [*commands, "!random"]:
            if len(line) + 1 + len(command) > 500:
                messages.append(line)
                line = command
            else:
                line += " " + command
        return messages + [line]

    def post_emote_list(self) -> bool:
        """Queue the emote list for chat. False when the app can't post (no Twitch login or no channel)."""
        if not (self._chat_task and self.twitch.login):
            return False
        self._last_list = time.monotonic()
        for message in self.emote_list():
            try:
                self._outbox.put_nowait(message)
            except asyncio.QueueFull:
                break
        return True

    async def _auto_post_list(self):
        while True:
            await asyncio.sleep(60)  # minute resolution is enough, and a changed setting applies without a restart
            minutes = self.library.app_settings()["emote_list_minutes"]
            if minutes and time.monotonic() - self._last_list >= minutes * 60:
                self.post_emote_list()

    def _on_chat(self, text: str):
        """Fire the emote whose command a viewer typed, e.g. "!angry" or "!random", respecting cooldowns."""
        words = text[1:].split() if text.startswith("!") else []
        if not words:
            return
        command = words[0].lower()
        emotes = [e for e in self.library.list_images() if e["chat"]]  # the streamer can keep emotes out of chat's reach
        if command == "random":
            ready = [e["filename"] for e in emotes if self._ready(e["filename"])]
            if ready:
                self._broadcast(random.choice(ready))
            return
        match = next((e["filename"] for e in emotes if e["command"] == command), None)
        if match:
            if self._ready(match):
                self._broadcast(match)
        elif command == "emotes" and time.monotonic() - self._last_list >= LIST_COOLDOWN:
            self.post_emote_list()

    def _ready(self, filename: str) -> bool:
        """Cooldown check for chat and bot triggers (the streamer's own presses are never blocked)."""
        cfg, now = self.library.app_settings(), time.monotonic()
        return (now - self._last_spawn["*"] >= cfg["cooldown_global"]
                and now - self._last_spawn.get(filename, 0.0) >= cfg["cooldown_emote"])

    def _broadcast(self, filename: str) -> dict:
        """Push a spawn to every open overlay. Must run on the server loop."""
        self._last_spawn["*"] = self._last_spawn[filename] = time.monotonic()
        event = {"filename": filename, "url": f"{self.base_url}/static/{filename}",
                 "sound": self.library.sound_for(filename), "sound_version": self.library.sound_version(filename),
                 **self.library.settings(filename)}
        app = self.library.app_settings()
        for key in ("size", "position", "duration"):  # per-emote override, else the app-wide setting
            if event[key] is None:
                event[key] = app[key]
        for queue in self._clients:
            queue.put_nowait(event)
        if self._tuber_clients and app["pngtuber"]["hop"]:
            self._push_tuber({"hop": True})
        return {**event, "overlays": len(self._clients)}

    @property
    def base_url(self) -> str:
        return f"http://{self.config.host}:{self.port}"

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and self._server.started)

    def start(self) -> bool:
        """Start in a background thread; returns False if it failed (e.g. port in use)."""
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        for _ in range(50):  # 5 s
            if self._server.started or not self._thread.is_alive():
                break
            time.sleep(0.1)
        return self.running

    def stop(self):
        self._server.should_exit = True
        if self._thread:
            self._thread.join(timeout=5)
