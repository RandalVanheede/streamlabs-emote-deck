"""Self-check: run with `python -m tests.test_app` (no extra deps)."""

import asyncio
import hashlib
import http.client
import http.server
import io
import json
import re
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import websockets
import websockets.asyncio.server
from PIL import Image

from emote_spawner.server import HTTPServerManager
from emote_spawner.services.library import ANIMATIONS, COLORS, POSITIONS


def png_bytes(color) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (8, 8), color).save(buf, "PNG")
    return buf.getvalue()


def fake_twitch_chat():
    """One-connection IRC server: after JOIN it sends chat lines and a PING, then waits for PONG."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    received = []

    def run():
        conn, _ = srv.accept()
        f = conn.makefile("rwb")
        for line in f:
            received.append(line.decode().strip())
            if line.startswith(b"JOIN"):
                f.write(b":v!v@v.tmi.twitch.tv PRIVMSG #testchan :hello\r\n"
                        b":v!v@v.tmi.twitch.tv PRIVMSG #testchan :!\r\n"
                        b":v!v@v.tmi.twitch.tv PRIVMSG #testchan :!boom\r\n"
                        b":v!v@v.tmi.twitch.tv PRIVMSG #testchan :!KAPPA please\r\n"
                        b"PING :tmi.twitch.tv\r\n")
                f.flush()
            if line.startswith(b"PONG"):
                return

    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1], received


def fake_twitch_oauth():
    """Twitch's device-code login: /token answers "pending" once, then a token; refresh works only for "r1"."""
    polls = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body):
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self):  # /validate
            ok = self.headers.get("Authorization") == "OAuth tok1"
            self.reply(200 if ok else 401, {"login": "streamer"} if ok else {"message": "invalid access token"})

        def do_POST(self):
            form = dict(x.split("=", 1) for x in self.rfile.read(int(self.headers["Content-Length"])).decode().split("&"))
            if self.path == "/device":
                self.reply(200, {"device_code": "dev", "user_code": "ABCD1234", "interval": 0, "expires_in": 30,
                                 "verification_uri": "https://www.twitch.tv/activate?device-code=ABCD1234"})
            elif form.get("grant_type") == "refresh_token":
                ok = form["refresh_token"] == "r1"
                self.reply(200 if ok else 400, {"access_token": "tok2", "refresh_token": "r2", "expires_in": 14000}
                           if ok else {"message": "Invalid refresh token"})
            else:
                polls.append(form)
                pending = len(polls) == 1
                self.reply(400 if pending else 200, {"message": "authorization_pending"} if pending else
                           {"access_token": "tok1", "refresh_token": "r1", "expires_in": 14000})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_port}", polls


def fake_logged_in_chat():
    """IRC server for a logged-in connection: a viewer types !emotes, then we wait for the app's posts."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    received = []

    def run():
        conn, _ = srv.accept()
        f = conn.makefile("rwb")
        for line in f:
            received.append(line.decode().strip())
            if line.startswith(b"JOIN"):
                f.write(b":v!v@v.tmi.twitch.tv PRIVMSG #testchan :!emotes\r\n")
                f.flush()

    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1], received


def fake_streamlabs():
    """Streamlabs Desktop's API: auth first (the token is "good"), two scenes, events pushed by the test."""
    received, sockets, ready = [], [], threading.Event()
    loop, state = asyncio.new_event_loop(), {"active": "s1"}

    async def handler(ws):
        sockets.append(ws)
        try:
            async for raw in ws:
                msg = json.loads(raw)
                received.append(msg)
                args = msg["params"]["args"]
                if msg["method"] == "auth":
                    reply = {"result": True} if args == ["good"] else {"error": {"code": -1, "message": "bad token"}}
                elif msg["method"] == "getScenes":
                    reply = {"result": [{"id": "s1", "name": "Intro", "nodes": []}, {"id": "s2", "name": "Game", "nodes": []}]}
                elif msg["method"] == "activeSceneId":
                    reply = {"result": state["active"]}
                elif msg["method"] == "makeSceneActive":
                    state["active"] = args[0]
                    reply = {"result": True}
                else:
                    reply = {"result": {"_type": "SUBSCRIPTION", "resourceId": msg["method"]}}
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], **reply}))
        except websockets.ConnectionClosed:  # the app drops the connection when the token changes
            pass

    async def serve():
        async with websockets.asyncio.server.serve(handler, "127.0.0.1", 0) as srv:
            state["port"] = srv.sockets[0].getsockname()[1]
            ready.set()
            await asyncio.Future()

    threading.Thread(target=loop.run_until_complete, args=(serve(),), daemon=True).start()
    ready.wait(5)

    def push(data):  # an event from Streamlabs (no id)
        event = {"jsonrpc": "2.0", "result": {"_type": "EVENT", "emitter": "STREAM", **data}}
        asyncio.run_coroutine_threadsafe(sockets[-1].send(json.dumps(event)), loop).result(5)

    return state["port"], received, push


def fake_socket_api():
    """Streamlabs Socket API (Socket.IO v2 / Engine.IO 3): handshake, then one cheer, sub, follow and donation
    (plus noise the app must ignore). Only token "sock" gets in; the client must ping."""
    seen, ready, loop, state = [], threading.Event(), asyncio.new_event_loop(), {}

    async def handler(ws):
        query = ws.request.path.split("?", 1)[1]
        seen.append(query)
        if "token=sock" not in query.split("&") or "EIO=3" not in query.split("&"):
            await ws.close()
            return
        await ws.send('0{"sid":"x","upgrades":[],"pingInterval":200,"pingTimeout":5000}')
        await ws.send("40")
        for event in (
            {"type": "bits", "for": "twitch_account", "message": [{"name": "pixelpanda", "amount": "500"}]},
            {"type": "subscription", "for": "twitch_account", "message": [{"name": "mossy_frog", "months": 3, "sub_plan": "1000"}]},
            {"type": "follow", "for": "twitch_account", "message": [{"name": "first"}, {"name": "<b>starlight</b>"}]},
            {"type": "donation", "message": [{"name": "cozycat", "amount": "5", "formatted_amount": "€5.00"}]},
            {"type": "follow", "for": "youtube_account", "message": [{"name": "not twitch"}]},
            {"type": "raid", "for": "twitch_account", "message": [{"name": "raider", "raiders": 9}]},
        ):
            await ws.send("42" + json.dumps(["event", event]))
        await ws.send("42not json")
        try:
            async for message in ws:
                seen.append(message)
        except websockets.ConnectionClosed:  # the app drops the connection when the token is cleared
            pass

    async def serve():
        async with websockets.asyncio.server.serve(handler, "127.0.0.1", 0) as srv:
            state["port"] = srv.sockets[0].getsockname()[1]
            ready.set()
            await asyncio.Future()

    threading.Thread(target=loop.run_until_complete, args=(serve(),), daemon=True).start()
    ready.wait(5)
    return f"ws://127.0.0.1:{state['port']}/socket.io/", seen


def fake_eventsub():
    """Twitch Helix (/users, /eventsub/subscriptions) and the EventSub WebSocket. The first connection welcomes, waits
    for the subscriptions, sends a few events (one twice), then asks to move to /moved, which sends a watch streak.
    Charity is refused with 403 (an old login without that scope)."""
    subs, loop, state, ready = [], asyncio.new_event_loop(), {}, threading.Event()

    class Helix(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body):
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self):
            ok = self.headers.get("Authorization") == "Bearer tok1" and self.headers.get("Client-Id") == "cid"
            self.reply(200 if ok else 401, {"data": [{"id": "42", "login": "streamer"}]} if ok else {})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            subs.append(body)
            self.reply(403 if body["type"] == "channel.charity_campaign.donate" else 202, {"data": [{"status": "enabled"}]})

    helix = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Helix)
    threading.Thread(target=helix.serve_forever, daemon=True).start()

    def note(sub_type, event, mid):
        return json.dumps({"metadata": {"message_id": mid, "message_type": "notification", "subscription_type": sub_type},
                           "payload": {"event": event}})

    def welcome(session):
        return json.dumps({"metadata": {"message_type": "session_welcome"},
                           "payload": {"session": {"id": session, "keepalive_timeout_seconds": 10}}})

    async def handler(ws):
        if ws.request.path == "/moved":
            await ws.send(welcome("s2"))
            await ws.send(note("channel.chat.notification", {"notice_type": "watch_streak", "chatter_user_name": "loyal_owl",
                                                             "watch_streak": {"streak_count": 7}}, "m9"))
            await asyncio.Future()
        start = len(subs)  # the chat test logs in once before the alerts test
        await ws.send(welcome("s1"))
        while len(subs) - start < 8:
            await asyncio.sleep(0.05)
        for mid, sub_type, event in (
            ("m1", "channel.follow", {"user_name": "new_fan"}),
            ("m1", "channel.follow", {"user_name": "new_fan"}),  # Twitch may resend: shown once
            ("m2", "channel.bits.use", {"user_name": "big_spender", "bits": 1500, "type": "cheer", "power_up": None}),
            ("m3", "channel.bits.use", {"user_name": "zapper", "bits": 50, "type": "power_up",
                                        "power_up": {"type": "gigantify_an_emote", "emote": {"id": "1", "name": "Kappa"}}}),
            ("m4", "channel.subscribe", {"user_name": "gifted_one", "tier": "1000", "is_gift": True}),  # the gift says it
            ("m5", "channel.subscription.gift", {"user_name": None, "is_anonymous": True, "total": 5, "tier": "2000"}),
            ("m6", "channel.raid", {"from_broadcaster_user_name": "friendly_streamer", "viewers": 42}),
            ("m7", "channel.chat.notification", {"notice_type": "announcement", "chatter_user_name": "mod"}),
        ):
            await ws.send(note(sub_type, event, mid))
        await ws.send(json.dumps({"metadata": {"message_type": "session_reconnect"}, "payload": {"session": {
            "reconnect_url": f"ws://127.0.0.1:{state['port']}/moved"}}}))
        await asyncio.Future()

    async def serve():
        async with websockets.asyncio.server.serve(handler, "127.0.0.1", 0) as srv:
            state["port"] = srv.sockets[0].getsockname()[1]
            ready.set()
            await asyncio.Future()

    threading.Thread(target=loop.run_until_complete, args=(serve(),), daemon=True).start()
    ready.wait(5)
    return f"ws://127.0.0.1:{state['port']}/ws", f"http://127.0.0.1:{helix.server_port}", subs


def check_alert_logic():
    from emote_spawner.services.eventsub import SUBSCRIPTIONS, alert_from
    assert alert_from("channel.follow", {"user_name": "a"}, 1000) == {"kind": "follow", "title": "New follower", "name": "a", "detail": "", "big": False}
    assert alert_from("channel.bits.use", {"user_name": "b", "bits": 1000, "type": "cheer"}, 1000)["big"]
    assert not alert_from("channel.bits.use", {"user_name": "b", "bits": 999, "type": "cheer"}, 1000)["big"]
    assert alert_from("channel.bits.use", {"user_name": "c", "bits": 100, "type": "power_up", "power_up": {"type": "celebration"}}, 10)["detail"] \
        == "On-screen celebration, 100 bits"
    assert alert_from("channel.bits.use", {"user_name": "c", "bits": 1, "type": "custom_power_up", "custom_power_up": {"title": "Hat"}}, 10)["detail"] \
        == "Hat, 1 bit"
    assert alert_from("channel.subscription.message", {"user_name": "d", "tier": "3000", "cumulative_months": 1}, 10)["detail"] == "1 month, tier 3"
    assert alert_from("channel.subscribe", {"user_name": "e", "is_gift": True}, 10) is None
    assert alert_from("channel.charity_campaign.donate", {"user_name": "f", "charity_name": "Bees",
                                                          "amount": {"value": 550, "decimal_places": 2, "currency": "EUR"}}, 10)["detail"] == "5.50 EUR for Bees"
    assert alert_from("channel.charity_campaign.donate", {"user_name": "f", "amount": "junk"}, 10)["detail"] == ""
    assert alert_from("channel.follow", {"user_name": "x" * 99}, 10)["name"] == "x" * 40  # fits the top bar validator
    for junk in (None, [], {"notice_type": "sub"}):
        assert alert_from("channel.chat.notification", junk, 10) is None
    assert alert_from("channel.unknown", {}, 10) is None
    assert alert_from("channel.bits.use", {"user_name": "g", "bits": 5, "type": "combo"}, 10) is None  # unknown bits type: no guess
    milestone = {"notice_type": "viewer_milestone", "chatter_user_name": "h", "viewer_milestone": {"category": "watch-streak", "value": 3}}
    assert alert_from("channel.chat.notification", milestone, 10)["detail"] == "3 streams in a row"
    milestone["viewer_milestone"]["category"] = "something-else"
    assert alert_from("channel.chat.notification", milestone, 10) is None
    assert len({t for t, _, _ in SUBSCRIPTIONS}) == 8


def check_screen_logic():
    from datetime import datetime
    from emote_spawner.services.screens import parse_event, upcoming
    plan = [{"day": 0, "time": "19:00", "weeks": "every"}, {"day": 2, "time": "19:00", "weeks": "even"},
            {"day": 5, "time": "15:00", "weeks": "odd"}]
    now = datetime(2026, 12, 14, 20, 0)  # Monday of ISO week 51 (odd), after that day's stream
    assert now.weekday() == 0 and now.isocalendar()[1] == 51
    got = upcoming(plan, now)
    assert got == [{"day": "Sat", "date": "19 Dec", "time": "15:00"}, {"day": "Mon", "date": "21 Dec", "time": "19:00"},
                   {"day": "Wed", "date": "23 Dec", "time": "19:00"}], got  # Wed 16 Dec is in an odd week: skipped
    assert upcoming(plan, datetime(2026, 12, 14, 18, 59))[0] == {"day": "Mon", "date": "14 Dec", "time": "19:00"}
    assert upcoming([], now) == []
    # 2026 has 53 ISO weeks: after even week 52 the next even week is week 2 of 2027, three weeks on
    assert upcoming([{"day": 0, "time": "19:00", "weeks": "even"}], datetime(2026, 12, 22, 12, 0)) \
        == [{"day": "Mon", "date": "11 Jan", "time": "19:00"}]
    assert parse_event({"type": "follow", "for": "twitch_account", "message": [{"name": "t", "isTest": True}]}) == []  # test alerts
    assert parse_event({"type": "resub", "for": "twitch_account", "message": [{"name": "r", "months": 4, "sub_plan": "2000"}]}) == \
        [("sub", {"name": "r", "detail": "tier 2, 4 months"})]
    assert parse_event({"type": "bits", "for": "twitch_account", "message": [{"name": "a", "amount": "1"}]}) == [("cheer", {"name": "a", "detail": "1 bit"})]
    assert parse_event({"type": "subscription", "for": "twitch_account", "message": [{"name": "b", "months": 1, "sub_plan": "Prime"}]}) \
        == [("sub", {"name": "b", "detail": "Prime"})]
    assert parse_event({"type": "donation", "for": "streamlabs", "message": [{"name": "c", "amount": "3"}]}) == [("donation", {"name": "c", "detail": "3"})]
    for junk in (None, [], {"type": "follow"}, {"type": "follow", "for": "twitch_account", "message": "x"},
                 {"type": "follow", "for": "twitch_account", "message": [None, {"name": ""}, {"amount": 2}]},
                 {"type": "donation", "for": "youtube_account", "message": [{"name": "d"}]}):
        assert parse_event(junk) == [], junk
    long = parse_event({"type": "follow", "for": "twitch_account", "message": [{"name": "x" * 99}]})
    assert len(long[0][1]["name"]) == 40  # fits the settings validator


def main():
    check_screen_logic()
    check_alert_logic()
    lib = Path(tempfile.mkdtemp())
    irc_port, irc_received = fake_twitch_chat()
    oauth_url, oauth_polls = fake_twitch_oauth()
    sl_port, sl_received, sl_push = fake_streamlabs()
    socket_url, socket_seen = fake_socket_api()
    es_url, helix_url, eventsub_subs = fake_eventsub()

    class Cfg:
        library_dir, host, port = lib, "127.0.0.1", 8799
        remote_host, remote_port = "127.0.0.1", 8798
        irc = ("127.0.0.1", irc_port, False)
        twitch_client_id, twitch_oauth = "cid", oauth_url
        streamlabs_url = f"ws://127.0.0.1:{sl_port}"
        streamlabs_socket_url = socket_url
        eventsub_url, helix = es_url, helix_url

    server = HTTPServerManager(Cfg)
    assert server.start(), "server did not start"
    base = server.base_url

    def call(method, path, body=None, headers=None, deck=True):
        h = {"X-Emote-Deck": "1"} if deck else {}
        h.update(headers or {})
        req = urllib.request.Request(base + path, data=body, method=method, headers=h)
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read() or b"null")

    def status(method, path, **kw):
        try:
            call(method, path, **kw)
            return 200
        except urllib.error.HTTPError as e:
            return e.code

    # Deck page and overlay are served
    assert b"Emote Deck" in urllib.request.urlopen(base + "/").read()
    overlay = urllib.request.urlopen(base + "/overlay").read().decode()
    missing = [a for a in ANIMATIONS[1:] if f".fx-{a} " not in overlay]
    assert not missing, f"animations without overlay CSS: {missing}"
    missing = [c for c in COLORS[1:] if f".c-{c}" not in overlay]
    assert not missing, f"color effects without overlay CSS: {missing}"
    missing = [p for p in POSITIONS if p != "random" and not re.search(rf'[ "]{p}"?: \[', overlay)]
    assert not missing, f"positions without an overlay anchor: {missing}"

    # API refuses requests without the app's header (other websites) or with a foreign Host (DNS rebinding)
    assert status("GET", "/api/emotes", deck=False) == 403
    assert status("GET", "/api/emotes", headers={"Host": "evil.example:8799"}) in (400, 403)
    assert status("GET", "/overlay", deck=False, headers={"Host": "evil.example:8799"}) == 400  # whole app checks Host

    # Add emote by upload, attach sound, set animation + volume
    assert call("POST", "/api/emotes?filename=kappa.png", png_bytes("red"))["filename"] == "kappa.png"
    assert status("POST", "/api/emotes?filename=notes.txt", body=b"hello") == 400
    assert call("PUT", "/api/emotes/kappa.png/sound?sound=boom.mp3", b"ID3fake")["sound"] == "kappa.png.mp3"
    patch = lambda body: call("PATCH", "/api/emotes/kappa.png", json.dumps(body).encode(), {"Content-Type": "application/json"})
    got = patch({"animation": "shake", "volume": 40})
    assert (got["animation"], got["volume"], got["command"], got["color"], got["size"]) == ("shake", 40, "kappa", "none", None), got
    assert patch({"volume": 55})["animation"] == "shake"  # partial update keeps the rest
    assert status("PATCH", "/api/emotes/kappa.png", body=b'{"volume": 101}', headers={"Content-Type": "application/json"}) == 400
    assert status("PATCH", "/api/emotes/kappa.png", body=b'{"animation": "explode"}', headers={"Content-Type": "application/json"}) == 400
    [e] = call("GET", "/api/emotes")
    assert (e["sound"], e["animation"], e["volume"]) == ("kappa.png.mp3", "shake", 55), e

    # Overlay settings: validated, and sent with every spawn
    patch_settings = lambda body: call("PATCH", "/api/settings", json.dumps(body).encode(), {"Content-Type": "application/json"})
    assert patch_settings({"size": 320, "position": "random", "duration": 4.5})["duration"] == 4.5
    for bad in ({"size": 10}, {"position": "left"}, {"duration": 0}, {"duration": True}, {"bogus": 1}):
        assert status("PATCH", "/api/settings", body=json.dumps(bad).encode(), headers={"Content-Type": "application/json"}) == 400, bad

    # Overlay listener receives spawns with sound, animation and volume
    events, hello, ready = [], [], threading.Event()

    def listen():
        with urllib.request.urlopen(base + "/events", timeout=5) as r:
            ready.set()
            named = False
            for line in r:
                if line.startswith(b"event:"):
                    named = True
                elif line.startswith(b"data:") and named:
                    hello.append(line[5:].strip().decode())
                    named = False
                elif line.startswith(b"data:"):
                    events.append(json.loads(line[5:]))
                    if len(events) == 2:
                        return

    t = threading.Thread(target=listen, daemon=True)
    t.start()
    ready.wait(5)
    time.sleep(0.3)  # let the server register the queue
    assert call("GET", "/api/info")["overlays"] == 1
    token = call("GET", "/api/settings")["token"]
    assert status("GET", "/spawn/kappa.png", deck=False) == 403  # spawn links need the secret token
    assert status("GET", "/spawn/random?token=wrong", deck=False) == 403
    assert call("GET", f"/spawn/kappa.png?token={token}", deck=False)["overlays"] == 1
    assert call("POST", "/api/spawn/kappa.png")["filename"] == "kappa.png"  # the app's own buttons
    t.join(5)
    assert hello == [server._boot_id], hello  # overlay reload signal
    assert [(e["filename"], e["sound"], e["animation"], e["volume"]) for e in events] == [("kappa.png", "kappa.png.mp3", "shake", 55)] * 2, events
    assert all(isinstance(e["sound_version"], int) for e in events), events
    assert all((e["size"], e["position"], e["duration"]) == (320, "random", 4.5) for e in events), events

    # Per-emote look: its own size/position/duration win over the app-wide ones; null goes back to those
    patch({"size": 128, "position": "top-left", "color": "rainbow", "speed": 2, "count": 3, "mirror": True, "rotate": -15})
    ev = call("POST", "/api/spawn/kappa.png")
    assert ev["both_ways"] is True, ev  # crossing motions go either way unless turned off
    assert patch({"both_ways": False})["both_ways"] is False
    assert (ev["size"], ev["position"], ev["duration"], ev["color"], ev["speed"], ev["count"], ev["mirror"], ev["rotate"]) \
        == (128, "top-left", 4.5, "rainbow", 2, 3, True, -15), ev
    assert patch({"size": None, "position": None})["size"] is None
    ev = call("POST", "/api/spawn/kappa.png")
    assert (ev["size"], ev["position"], ev["color"]) == (320, "random", "rainbow"), ev
    for bad in ({"size": 10}, {"speed": 0}, {"count": 0}, {"count": 1.5}, {"mirror": 1}, {"both_ways": "no"}, {"rotate": 200}, {"position": "middle"},
                {"color": "plaid"}, {"animation": "flash"}, {"duration": None, "bogus": 1}, {"command": 5}):
        assert status("PATCH", "/api/emotes/kappa.png", body=json.dumps(bad).encode(), headers={"Content-Type": "application/json"}) == 400, bad
    library = server.library  # decks from 0.2.0 stored "flash" as an animation; it is a color effect now
    library._save_meta({**library._meta(), "old.png": {"animation": "flash", "volume": 30}})
    assert (lambda s: (s["animation"], s["color"], s["volume"]))(library.settings("old.png")) == ("none", "flash", 30)

    # Only images and sounds are served from the library folder: never settings.json (holds the token)
    assert status("GET", "/static/settings.json", deck=False) == 404
    assert status("GET", "/static/deck.json", deck=False) == 404

    # Library files must be revalidated (a replaced sound keeps its filename)
    assert urllib.request.urlopen(base + "/static/kappa.png").headers["Cache-Control"] == "no-cache"

    # Cooldowns block bot links (and chat), never the app's own presses
    patch_settings({"cooldown_global": 0, "cooldown_emote": 60})
    assert status("GET", f"/spawn/kappa.png?token={token}", deck=False) == 429  # kappa fired just now
    assert status("GET", f"/spawn/random?token={token}", deck=False) == 429  # the only emote is cooling down
    assert call("POST", "/api/spawn/kappa.png")["filename"] == "kappa.png"
    patch_settings({"cooldown_global": 60, "cooldown_emote": 0})
    assert status("GET", f"/spawn/kappa.png?token={token}", deck=False) == 429
    assert status("GET", f"/spawn/KAPPA.PNG?token={token}", deck=False) in (404, 429)  # other spelling: no bypass
    patch_settings({"cooldown_global": 0, "cooldown_emote": 0})
    assert call("GET", f"/spawn/kappa.png?token={token}", deck=False)["filename"] == "kappa.png"

    # Twitch chat: "!kappa" (any case) fires kappa, bare "!" is ignored, PING answered
    assert status("PATCH", "/api/emotes/kappa.png", body=b'{"command": "bad cmd"}', headers={"Content-Type": "application/json"}) == 400
    assert patch({"command": "!Kappa"})["command"] == "kappa"
    assert status("PATCH", "/api/settings", body=b'{"channel": "no spaces!"}', headers={"Content-Type": "application/json"}) == 400
    before = server._last_spawn["kappa.png"]
    patch_settings({"channel": "testchan"})
    for _ in range(50):
        if any(r.startswith("PONG") for r in irc_received):
            break
        time.sleep(0.1)
    assert "JOIN #testchan" in irc_received and "PONG :tmi.twitch.tv" in irc_received, irc_received
    assert server._last_spawn["kappa.png"] > before, "chat command did not fire the emote"
    patch_settings({"channel": ""})
    assert call("GET", "/api/info")["chat"] == "off"

    # Twitch login (device code) lets the app post the emote list: on !emotes, on the button, and every N minutes
    assert status("POST", "/api/chat/emote-list") == 409  # not logged in: chat is read-only
    assert call("GET", "/api/info")["twitch"]["login"] is None
    login = call("POST", "/api/twitch/login")
    assert login["code"] == "ABCD1234" and login["url"].startswith("https://www.twitch.tv/activate"), login
    for _ in range(50):
        if call("GET", "/api/info")["twitch"]["login"]:
            break
        time.sleep(0.1)
    assert call("GET", "/api/info")["twitch"] == {"login": "streamer", "status": ""}, oauth_polls
    assert len(oauth_polls) == 2 and oauth_polls[0]["client_id"] == "cid"  # kept polling while "pending"
    assert status("GET", "/static/twitch.json", deck=False) == 404  # tokens are never served
    import os
    assert os.name == "nt" or all((lib / f).stat().st_mode & 0o077 == 0 for f in ("twitch.json", "settings.json"))  # owner-only
    auth_port, auth_received = fake_logged_in_chat()
    Cfg.irc = ("127.0.0.1", auth_port, False)
    server._last_list = 0  # skip the !emotes cooldown that starts with the app
    patch_settings({"channel": "testchan"})
    call("POST", "/api/chat/emote-list")
    posts = lambda: [r for r in auth_received if r.startswith("PRIVMSG")]
    for _ in range(50):
        if len(posts()) == 2:
            break
        time.sleep(0.1)
    assert auth_received[:3] == ["PASS oauth:tok1", "NICK streamer", "JOIN #testchan"], auth_received
    assert posts() == ["PRIVMSG #testchan :Emotes: !kappa !random"] * 2, auth_received
    assert call("GET", "/api/info")["chat"] == "connected as streamer"
    assert status("PATCH", "/api/settings", body=b'{"emote_list_minutes": 7}', headers={"Content-Type": "application/json"}) == 400
    assert patch_settings({"emote_list_minutes": 10})["emote_list_minutes"] == 10
    real_list = server.library.list_images
    server.library.list_images = lambda: [{"command": f"emote{i:03}", "chat": True} for i in range(120)]
    long = server.emote_list()  # long lists are split at Twitch's 500-character limit, nothing lost
    server.library.list_images = real_list
    assert len(long) > 1 and all(len(m) <= 500 for m in long) and " ".join(long).count("!emote") == 120, long
    patch_settings({"cooldown_global": 0, "cooldown_emote": 0})
    assert call("PATCH", "/api/emotes/kappa.png", body=b'{"chat": false}', headers={"Content-Type": "application/json"})["chat"] is False
    assert server.emote_list() == ["Emotes: !random"]  # not offered to chat any more
    before = dict(server._last_spawn)
    server._on_chat("!kappa")
    server._on_chat("!random")
    assert server._last_spawn == before  # chat can't fire it, not even through !random
    assert status("PATCH", "/api/emotes/kappa.png", body=b'{"chat": 1}', headers={"Content-Type": "application/json"}) == 400
    call("POST", "/api/spawn/kappa.png")
    assert server._last_spawn["kappa.png"] > before.get("kappa.png", 0)  # the deck button still fires it
    call("PATCH", "/api/emotes/kappa.png", body=b'{"chat": true}', headers={"Content-Type": "application/json"})
    server._on_chat("!kappa")
    import asyncio
    assert asyncio.run(server.twitch.credentials(rejected=True)) == ("streamer", "tok2")  # refreshed
    assert asyncio.run(server.twitch.credentials(rejected=True)) is None  # refresh token "r2" refused: logged out
    assert not (lib / "twitch.json").exists() and "expired" in server.twitch.status
    call("POST", "/api/twitch/logout")
    patch_settings({"channel": "", "emote_list_minutes": 0})
    assert call("GET", "/api/info")["twitch"] == {"login": None, "status": ""}

    for bad in ("/spawn/nope.png", "/spawn/..%2Fsecret.png", "/spawn/kappa.png.mp3"):
        assert status("GET", f"{bad}?token={token}", deck=False) == 404, bad

    assert status("GET", "/spawn/random?token=%C3%A9", deck=False) == 403  # non-ASCII token: 403, not a crash

    # New token: old links stop working; token can't be set directly
    new = call("POST", "/api/settings/token")["token"]
    assert new != token and status("GET", f"/spawn/kappa.png?token={token}", deck=False) == 403
    assert status("PATCH", "/api/settings", body=b'{"token": "mine"}', headers={"Content-Type": "application/json"}) == 400

    # Hotkeys fire pads by deck position (thread-safe entry point)
    before = server._last_spawn["kappa.png"]
    server.fire_pad(0)
    server.fire_pad(42)  # no such pad: ignored
    time.sleep(0.3)
    assert server._last_spawn["kappa.png"] > before
    from emote_spawner.services.hotkeys import start_hotkeys
    assert isinstance(start_hotkeys(lambda i: None), str)  # never raises; on Linux reports "not supported"

    # Deck order and rename (sound, settings and position move along)
    assert call("POST", "/api/emotes?filename=zebra.png", png_bytes("blue"))["filename"] == "zebra.png"
    assert [e["filename"] for e in call("GET", "/api/emotes")] == ["kappa.png", "zebra.png"]
    call("PUT", "/api/order", json.dumps(["zebra.png", "kappa.png"]).encode(), {"Content-Type": "application/json"})
    assert [e["filename"] for e in call("GET", "/api/emotes")] == ["zebra.png", "kappa.png"]
    rename = lambda old, name: call("POST", f"/api/emotes/{old}/rename", json.dumps({"name": name}).encode(), {"Content-Type": "application/json"})
    assert rename("kappa.png", "Kappa Pride")["filename"] == "Kappa Pride.png"
    emotes = call("GET", "/api/emotes")
    assert [e["filename"] for e in emotes] == ["zebra.png", "Kappa Pride.png"], emotes
    assert (emotes[1]["sound"], emotes[1]["animation"]) == ("Kappa Pride.png.mp3", "shake"), emotes[1]
    for bad in ("ZEBRA", "../evil", "", "CON"):
        assert status("POST", "/api/emotes/Kappa%20Pride.png/rename", body=json.dumps({"name": bad}).encode(),
                      headers={"Content-Type": "application/json"}) == 400, bad
    rename("Kappa%20Pride.png", "kappa")
    call("DELETE", "/api/emotes/zebra.png")

    # Phone remote: separate listener with its own key, off by default
    def remote(method, path, headers=None, cookie=None):
        c = http.client.HTTPConnection("127.0.0.1", 8798, timeout=5)
        h = dict(headers or {})
        if cookie:
            h["Cookie"] = f"remote={cookie}"
        c.request(method, path, headers=h)
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read()

    def remote_closed():
        try:
            remote("GET", "/")
            return False
        except OSError:
            return True

    def wait_for(check, seconds=5):
        for _ in range(int(seconds * 20)):
            if check():
                return True
            time.sleep(0.05)
        return False

    assert remote_closed() and call("GET", "/api/info")["remote"] == "off"
    patch_settings({"remote_enabled": True})
    assert wait_for(lambda: call("GET", "/api/info")["remote"].startswith("Listening")), call("GET", "/api/info")
    assert b"Emote Deck remote" in remote("GET", "/")[2] and remote("GET", "/manifest.webmanifest")[0] == 200
    for method, path in (("GET", "/api/emotes"), ("POST", "/api/fire/kappa.png"), ("GET", "/img/kappa.png")):
        assert remote(method, path, headers={"X-Remote": "1"})[0] == 401, path  # not paired
    key = call("GET", "/api/settings")["remote_token"]
    assert key != call("GET", "/api/settings")["token"]
    assert remote("GET", "/pair?key=wrong")[0] == 403
    status_code, headers, _ = remote("GET", f"/pair?key={key}")
    cookie_header = headers.get("set-cookie", "")
    assert status_code == 303 and f"remote={key}" in cookie_header and "HttpOnly" in cookie_header and "SameSite=strict" in cookie_header, headers
    (lib / "folder.png").mkdir()  # a folder named like an image is not an emote
    listed = json.loads(remote("GET", "/api/emotes", cookie=key)[2])
    assert [e["filename"] for e in listed] == ["kappa.png"] and listed[0]["v"] < 2**53, listed
    assert remote("GET", "/img/folder.png", cookie=key)[0] == 404 and remote("POST", "/api/fire/folder.png", headers={"X-Remote": "1"}, cookie=key)[0] == 404
    (lib / "folder.png").rmdir()
    assert remote("GET", "/img/kappa.png", cookie=key)[2][:4] == b"\x89PNG"
    for hidden in ("settings.json", "deck.json", "kappa.png.mp3"):  # only emote images, never sounds or settings
        assert remote("GET", f"/img/{hidden}", cookie=key)[0] == 404, hidden
    assert remote("POST", "/api/fire/kappa.png", cookie=key)[0] == 403  # needs the X-Remote header
    patch_settings({"cooldown_global": 60, "cooldown_emote": 60})  # the phone is the streamer's device: no cooldown
    before = server._last_spawn["kappa.png"]
    assert remote("POST", "/api/fire/kappa.png", headers={"X-Remote": "1"}, cookie=key)[0] == 200
    assert server._last_spawn["kappa.png"] > before
    assert remote("POST", "/api/fire/nope.png", headers={"X-Remote": "1"}, cookie=key)[0] == 404
    patch_settings({"cooldown_global": 0, "cooldown_emote": 0})
    # Streamlabs scenes: a wrong token is reported, the right one lists scenes; switching works from the app and the phone
    assert call("GET", "/api/scenes") == {"status": "off", "scenes": [], "active": None}
    assert status("PATCH", "/api/settings", body=b'{"streamlabs_token": "no spaces"}', headers={"Content-Type": "application/json"}) == 400
    assert status("GET", "/api/scenes", deck=False) == 403 and status("POST", "/api/scenes/s2", deck=False) == 403
    patch_settings({"streamlabs_token": "bad"})
    assert wait_for(lambda: call("GET", "/api/info")["streamlabs"].startswith("Wrong token")), call("GET", "/api/info")
    assert call("GET", "/api/scenes")["scenes"] == []
    patch_settings({"streamlabs_token": "good"})
    assert wait_for(lambda: call("GET", "/api/info")["streamlabs"] == "Connected"), call("GET", "/api/info")
    assert call("GET", "/api/scenes") == {"status": "Connected", "active": "s1",
                                          "scenes": [{"id": "s1", "name": "Intro"}, {"id": "s2", "name": "Game"}]}
    assert [m["method"] for m in sl_received[-6:]] == ["auth", "sceneSwitched", "sceneAdded", "sceneRemoved", "getScenes", "activeSceneId"]
    assert sl_received[-6]["params"] == {"resource": "TcpServerService", "args": ["good"]}
    assert call("POST", "/api/scenes/s2")["active"] == "s2"
    assert sl_received[-1]["params"] == {"resource": "ScenesService", "args": ["s2"]} and sl_received[-1]["method"] == "makeSceneActive"
    assert status("POST", "/api/scenes/nope") == 409
    sl_push({"resourceId": "ScenesService.sceneSwitched", "data": {"id": "s1", "name": "Intro"}})
    assert wait_for(lambda: call("GET", "/api/scenes")["active"] == "s1")  # switched inside Streamlabs itself
    for method, path in (("GET", "/api/scenes"), ("POST", "/api/scenes/s2")):
        assert remote(method, path, headers={"X-Remote": "1"})[0] == 401, path  # not paired
    assert json.loads(remote("GET", "/api/scenes", cookie=key)[2])["active"] == "s1"
    assert remote("POST", "/api/scenes/s2", cookie=key)[0] == 403  # needs the X-Remote header
    assert remote("POST", "/api/scenes/s2", headers={"X-Remote": "1"}, cookie=key)[0] == 200
    assert call("GET", "/api/scenes")["active"] == "s2" and remote("POST", "/api/scenes/nope", headers={"X-Remote": "1"}, cookie=key)[0] == 409

    # Stream screens: the page is served, and its state follows the Streamlabs scene through the scene map
    page = urllib.request.urlopen(base + "/screens").read().decode()
    assert all(f'data-id="{s}"' in page for s in ("starting", "brb", "ending", "offline", "bar")), "screen missing from screens.html"
    screen_states = []

    def listen_screens():
        with urllib.request.urlopen(base + "/screen-events", timeout=10) as r:
            for line in r:
                if line.startswith(b"data:") and line[5:].strip().startswith(b"{"):
                    screen_states.append(json.loads(line[5:]))
                    if screen_states[-1]["recent"].get("donation"):  # the last thing checked: disconnect
                        return

    threading.Thread(target=listen_screens, daemon=True).start()
    assert wait_for(lambda: screen_states and call("GET", "/api/info")["screens"] == 1)
    assert screen_states[0]["screen"] == "none" and screen_states[0]["bar"] == ["cheer", "sub", "follow", "donation"], screen_states[0]
    patch_settings({"scene_map": {"s1": "brb", "s2": "bar"}, "schedule": [{"day": 5, "time": "15:00", "weeks": "odd"}],
                    "bar_items": {"cheer": True, "sub": True, "follow": True, "donation": False}, "ending_minutes": 10})
    assert wait_for(lambda: screen_states[-1]["screen"] == "bar")  # Streamlabs is on s2
    last = screen_states[-1]
    assert last["bar"] == ["cheer", "sub", "follow"] and last["ending_total"] == 600, last
    assert last["upcoming"] and all(u["day"] == "Sat" and u["time"] == "15:00" for u in last["upcoming"]), last  # any date: uses today
    assert last["puller"] == {"image": "", "size": 21, "x": 50, "y": 0}, last  # built-in mascot by default
    assert last["frame_size"] == 70 and last["frame_shape"] == "16:9" and last["frame_ratio"] == "16:9", last
    patch_settings({"frame_size": 60.5, "frame_ratio": "21:9", "frame_shape": "4:5", "scene_map": {"s1": "brb", "s2": "frame"}})
    assert wait_for(lambda: screen_states[-1]["frame_size"] == 60.5 and screen_states[-1]["frame_shape"] == "4:5"
                    and screen_states[-1]["frame_ratio"] == "21:9"
                    and screen_states[-1]["screen"] == "frame")
    patch_settings({"scene_ratio": {"s2": "4:3", "s1": "32:9"}})  # Streamlabs is on s2: its own shape wins over the default
    assert wait_for(lambda: screen_states[-1]["frame_ratio"] == "4:3")
    patch_settings({"scene_ratio": {"s1": "32:9"}})  # s2 back to the default
    assert wait_for(lambda: screen_states[-1]["frame_ratio"] == "21:9")
    patch_settings({"scene_shape": {"s2": "19.5:9"}})  # and its own vertical shape
    assert wait_for(lambda: screen_states[-1]["frame_shape"] == "19.5:9")
    patch_settings({"scene_shape": {}})
    assert wait_for(lambda: screen_states[-1]["frame_shape"] == "4:5")
    patch_settings({"puller": {"image": "", "size": 30, "x": 40.5, "y": -3}})
    assert wait_for(lambda: screen_states[-1]["puller"]["size"] == 30)
    from PIL import Image as PILImage, ImageDraw  # a GIF on a solid background, for the transition character upload
    gif, frames = io.BytesIO(), []
    for i in range(3):
        im = PILImage.new("RGB", (120, 120), (240, 240, 240))
        ImageDraw.Draw(im).ellipse([20 + i * 4, 20, 100 - i * 4, 100], fill=(200, 30, 30))
        frames.append(im)
    frames[0].save(gif, "GIF", save_all=True, append_images=frames[1:], duration=90, loop=0)
    up = call("POST", "/api/screens/character?filename=me.gif&remove_background=true", body=gif.getvalue())
    first = up["puller"]["image"]
    assert first.endswith(".gif") and up["puller"]["size"] == 30, up["puller"]  # placement is kept
    assert wait_for(lambda: screen_states[-1]["puller"]["image"] == first)
    with urllib.request.urlopen(base + "/screens/character/" + first) as r:
        with PILImage.open(io.BytesIO(r.read())) as im:
            assert im.n_frames == 3 and im.convert("RGBA").getpixel((0, 0))[3] == 0 and im.convert("RGBA").getpixel((60, 60))[3] == 255
    second = call("POST", "/api/screens/character?filename=me.gif", body=gif.getvalue())["puller"]["image"]
    assert second != first and status("GET", "/screens/character/" + first, deck=False) == 404  # the old one is gone
    assert urllib.request.urlopen(base + "/screens/character/" + second).status == 200
    assert status("POST", "/api/screens/character?filename=me.gif", body=b"not a gif") == 400
    assert status("POST", "/api/screens/character?filename=me.txt", body=gif.getvalue()) == 400
    assert status("POST", "/api/screens/character?filename=me.gif", body=gif.getvalue(), deck=False) == 403
    assert status("GET", "/screens/character/settings.json", deck=False) == 404
    sl_push({"resourceId": "ScenesService.sceneSwitched", "data": {"id": "s1", "name": "Intro"}})
    assert wait_for(lambda: screen_states[-1]["screen"] == "brb") and call("GET", "/api/info")["screen"] == "brb"
    assert call("POST", "/api/screen/ending")["screen"] == "ending"  # "Show now" in the deck
    assert wait_for(lambda: screen_states[-1]["screen"] == "ending")
    time.sleep(1.1)
    assert 590 < call("GET", "/screen-state", deck=False)["ending_left"] < 599.5  # counts down from when it came up
    assert status("POST", "/api/screen/party") == 404 and status("POST", "/api/screen/brb", deck=False) == 403
    sl_push({"resourceId": "ScenesService.sceneSwitched", "data": {"id": "s9", "name": "Unmapped"}})
    assert wait_for(lambda: screen_states[-1]["screen"] == "none")
    for bad in ({"scene_map": {"s1": "party"}}, {"scene_map": []}, {"transition_seconds": 0}, {"transition_seconds": 7},
                {"ending_minutes": 2.5}, {"ending_minutes": -1},
                {"frame_size": 39}, {"frame_size": 79}, {"frame_shape": "9:16"}, {"scene_shape": {"s1": "9:16"}}, {"scene_shape": "16:9"}, {"frame_shape": ""}, {"frame_ratio": "2:1"}, {"frame_ratio": None}, {"scene_ratio": {"s1": "9:16"}}, {"scene_ratio": ["16:9"]}, {"frame_size": "70"}, {"frame_size": True}, {"colors": {"ground": "#002ec1"}},
                {"colors": {"ground": "red", "night": "#170736", "accent": "#f80af8", "glow": "#01c9fd"}},
                {"bar_items": {"cheer": True}}, {"bar_items": {"cheer": 1, "sub": True, "follow": True, "donation": True}},
                {"schedule": [{"day": 7, "time": "19:00", "weeks": "every"}]}, {"schedule": [{"day": 1, "time": "24:00", "weeks": "every"}]},
                {"schedule": [{"day": 1, "time": "9:00", "weeks": "every"}]}, {"schedule": [{"day": 1, "time": "19:00", "weeks": "sometimes"}]},
                {"schedule": [{"day": 1, "time": "19:00", "weeks": "every", "x": 1}]}, {"socket_token": "has space"},
                {"recent": {"cheer": {"name": "x" * 41, "detail": ""}}}, {"recent": {"raid": {"name": "x", "detail": ""}}},
                {"puller": {"image": "../settings.json", "size": 21, "x": 50, "y": 0}}, {"puller": {"image": "", "size": 99, "x": 50, "y": 0}},
                {"puller": {"image": ""}}, {"puller": {"image": "a.gif", "size": 21, "x": True, "y": 0}}):
        assert status("PATCH", "/api/settings", body=json.dumps(bad).encode(), headers={"Content-Type": "application/json"}) == 400, bad
    colors = {"ground": "#112233", "night": "#000000", "accent": "#FF00FF", "glow": "#00ffff"}
    assert patch_settings({"colors": colors, "transition_seconds": 3.5})["colors"] == colors
    assert wait_for(lambda: screen_states[-1]["colors"] == colors and screen_states[-1]["transition"] == 3.5)

    # Top bar: the Socket API fills in the latest supporters (kept in settings.json, so they survive a restart)
    assert call("GET", "/api/info")["socket"] == "off"
    patch_settings({"socket_token": "wrong"})
    assert wait_for(lambda: call("GET", "/api/info")["socket"].startswith("Can't reach")), call("GET", "/api/info")
    patch_settings({"socket_token": "sock"})
    want = {"cheer": {"name": "pixelpanda", "detail": "500 bits"}, "sub": {"name": "mossy_frog", "detail": "tier 1, 3 months"},
            "follow": {"name": "<b>starlight</b>", "detail": ""}, "donation": {"name": "cozycat", "detail": "€5.00"}}
    assert wait_for(lambda: call("GET", "/api/settings")["recent"] == want), call("GET", "/api/settings")["recent"]
    assert call("GET", "/api/info")["socket"].startswith("Connected. Last event: "), call("GET", "/api/info")["socket"]
    assert wait_for(lambda: screen_states[-1]["recent"] == want)
    assert wait_for(lambda: "2" in socket_seen), socket_seen  # Engine.IO 3: the client keeps the connection alive
    assert 'querySelector("b").textContent = r ? r.name' in page  # viewer names go in as text, never as markup
    patch_settings({"socket_token": ""})
    assert call("GET", "/api/info")["socket"] == "off"
    patch_settings({"scene_map": {}, "colors": {"ground": "#002ec1", "night": "#170736", "accent": "#f80af8", "glow": "#01c9fd"}})

    # Alerts: their own browser source; Twitch events come over EventSub with the Twitch login
    alerts_page = urllib.request.urlopen(base + "/alerts").read().decode()
    assert "/art.js" in alerts_page and 'querySelector(".name").textContent = a.name' in alerts_page  # names as text
    art = urllib.request.urlopen(base + "/art.js").read().decode()
    from emote_spawner.services.library import ALERT_KINDS
    assert all(f"{k}: [" in alerts_page and (k == "bits" or f"    {k}: `" in art) for k in ALERT_KINDS), "alert without a look or icon"
    alert_msgs = []

    def listen_alerts():
        with urllib.request.urlopen(base + "/alert-events", timeout=30) as r:
            for line in r:
                if line.startswith(b"data:") and line[5:].strip().startswith(b"{"):
                    alert_msgs.append(json.loads(line[5:]))
                    if alert_msgs[-1].get("alert", {}).get("name") == "tipper":  # the last one checked: disconnect
                        return

    threading.Thread(target=listen_alerts, daemon=True).start()
    assert wait_for(lambda: alert_msgs and call("GET", "/api/info")["alert_pages"] == 1)
    assert alert_msgs[0] == {"colors": {"ground": "#002ec1", "night": "#170736", "accent": "#f80af8", "glow": "#01c9fd"}}, alert_msgs
    assert call("GET", "/api/info")["eventsub"].startswith("Log in to Twitch")
    shown = lambda: [m["alert"] for m in alert_msgs if "alert" in m]
    assert call("POST", "/api/alerts/test/raid")["alert_pages"] == 1
    assert wait_for(lambda: shown() and shown()[-1]["kind"] == "raid"), alert_msgs
    assert shown()[-1] == {"kind": "raid", "title": "Raid", "name": "TestViewer", "detail": "42 viewers", "big": False,
                           "sound": "", "volume": 80, "duration": 6}, shown()
    call("POST", "/api/alerts/test/bits?big=true")
    assert wait_for(lambda: shown()[-1]["big"] and shown()[-1]["detail"] == "10000 bits")
    assert status("POST", "/api/alerts/test/party") == 404 and status("POST", "/api/alerts/test/raid", deck=False) == 403
    got = call("POST", "/api/alerts/sound/follow?filename=ding.mp3", b"ID3fake")["alerts"]["follow"]
    assert got["sound"].endswith(".mp3") and got["on"], got
    assert urllib.request.urlopen(f"{base}/alerts/sound/follow/{got['sound']}").read() == b"ID3fake"
    assert status("POST", "/api/alerts/sound/follow?filename=ding.exe", body=b"x") == 400
    assert status("POST", "/api/alerts/sound/party?filename=ding.mp3", body=b"x") == 404
    assert status("GET", "/alerts/sound/follow/settings.json", deck=False) == 404
    patch_settings({"alerts": {**call("GET", "/api/settings")["alerts"], "duration": 4, "big_bits": 1200}})
    call("POST", "/api/alerts/test/follow")
    assert wait_for(lambda: shown()[-1]["kind"] == "follow")
    assert shown()[-1]["sound"] == f"/alerts/sound/follow/{got['sound']}" and shown()[-1]["duration"] == 4, shown()[-1]
    assert call("DELETE", "/api/alerts/sound/follow")["alerts"]["follow"]["sound"] == ""
    assert status("GET", f"/alerts/sound/follow/{got['sound']}", deck=False) == 404 and not list((lib / "alerts" / "follow").iterdir())
    good = call("GET", "/api/settings")["alerts"]
    for bad in ({**good, "duration": 1}, {**good, "big_bits": 1.5}, {**good, "big_bits": 1}, {**good, "follow": {"on": True}},
                {**good, "raid": {"on": 1, "sound": "", "volume": 80}}, {**good, "raid": {"on": True, "sound": "../x.mp3", "volume": 80}},
                {**good, "raid": {"on": True, "sound": "", "volume": 101}}, {k: v for k, v in good.items() if k != "streak"}):
        assert status("PATCH", "/api/settings", body=json.dumps({"alerts": bad}).encode(), headers={"Content-Type": "application/json"}) == 400, bad
    patch_settings({"alerts": {**good, "follow": {**good["follow"], "on": False}}})  # turned off: no follow alerts
    before = len(shown())
    login = call("POST", "/api/twitch/login")
    assert wait_for(lambda: call("GET", "/api/info")["eventsub"].startswith("Connected, but charity_campaign.donate alerts are off")), \
        call("GET", "/api/info")["eventsub"]
    assert {s["type"] for s in eventsub_subs} >= {"channel.follow", "channel.bits.use", "channel.chat.notification"}, eventsub_subs
    follow = next(s for s in eventsub_subs if s["type"] == "channel.follow")
    assert follow["condition"] == {"broadcaster_user_id": "42", "moderator_user_id": "42"} and follow["version"] == "2"
    assert follow["transport"] == {"method": "websocket", "session_id": "s1"}, follow
    assert wait_for(lambda: any(a["kind"] == "streak" for a in shown())), shown()  # arrived after the move to /moved
    new = [(a["kind"], a["title"], a["name"], a["detail"], a["big"]) for a in shown()[before:]]
    assert new == [("bits", "Cheer", "big_spender", "1500 bits", True), ("power_up", "Power-up", "zapper", "Gigantify Kappa, 50 bits", False),
                   ("sub", "Gifted subs", "Anonymous", "5 gift subs, tier 2", False), ("raid", "Raid", "friendly_streamer", "42 viewers", False),
                   ("streak", "Watch streak", "loyal_owl", "7 streams in a row", False)], new
    assert len(eventsub_subs) % 8 == 0 and all(s["transport"]["session_id"] == "s1" for s in eventsub_subs)  # the move kept them
    recent = call("GET", "/api/settings")["recent"]
    assert recent["follow"] == {"name": "new_fan", "detail": ""} and recent["cheer"] == {"name": "big_spender", "detail": "1500 bits"}, recent
    assert recent["sub"] == {"name": "Anonymous", "detail": "5 gift subs, tier 2"}, recent  # top bar follows the alerts
    server._loop.call_soon_threadsafe(server._on_supporter, "follow", {"name": "via_streamlabs", "detail": ""})
    server._loop.call_soon_threadsafe(server._on_supporter, "donation", {"name": "tipper", "detail": "€3.00"})
    assert wait_for(lambda: shown()[-1]["name"] == "tipper")
    assert call("GET", "/api/settings")["recent"]["follow"]["name"] == "new_fan"  # EventSub has the Twitch ones: no doubles
    call("POST", "/api/twitch/logout")
    assert wait_for(lambda: call("GET", "/api/info")["eventsub"].startswith("Log in to Twitch"))
    patch_settings({"alerts": good, "recent": {}})
    stored = json.loads((lib / "settings.json").read_text())  # an older settings.json: a kind and a field missing
    stored["alerts"] = {"duration": 5, "follow": {"on": False}}
    (lib / "settings.json").write_text(json.dumps(stored))
    old = call("GET", "/api/settings")["alerts"]
    assert old["duration"] == 5 and old["follow"] == {"on": False, "sound": "", "volume": 80} and old["streak"]["on"], old
    patch_settings({"alerts": old})  # and it saves again

    patch_settings({"streamlabs_token": ""})
    assert call("GET", "/api/scenes")["status"] == "off" and status("POST", "/api/scenes/s2") == 409

    info = call("GET", "/api/remote")
    assert info["enabled"] and info["status"].startswith("Listening") and "address" in info
    assert info["address"] is None or info["qr"].startswith("data:image/svg+xml"), info
    from emote_spawner.server import lan_ip
    assert lan_ip() is None or lan_ip().count(".") == 3
    assert status("PATCH", "/api/settings", body=b'{"remote_token": "mine"}', headers={"Content-Type": "application/json"}) == 400
    call("POST", "/api/settings/remote-token")  # unpair: the old cookie stops working
    assert remote("GET", "/api/emotes", cookie=key)[0] == 401 and remote("GET", f"/pair?key={key}")[0] == 403
    task = server._remote_task
    patch_settings({"remote_enabled": True})  # unchanged value: must not restart the listener
    assert server._remote_task is task and not task.done()
    patch_settings({"remote_enabled": False})
    assert remote_closed() and call("GET", "/api/info")["remote"] == "off"
    # Busy port: reported, and the main server keeps working
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 8798))
    blocker.listen(1)
    patch_settings({"remote_enabled": True})
    assert wait_for(lambda: call("GET", "/api/info")["remote"].startswith("Can't listen")), call("GET", "/api/info")
    assert call("GET", "/health", deck=False)["status"] == "ok"
    blocker.close()
    patch_settings({"remote_enabled": False})

    # Remove sound, then emote (cleans settings)
    call("DELETE", "/api/emotes/kappa.png/sound")
    assert not (lib / "kappa.png.mp3").exists()
    call("DELETE", "/api/emotes/kappa.png")
    assert call("GET", "/api/emotes") == [] and "kappa.png" not in server.library._meta()

    # Self-update: newest GitHub release, only with a checksum; the download is verified before the exe is swapped
    from emote_spawner.services import updater
    assert updater.newer("v1.10.0", "1.9.2") and updater.newer("0.1.0", "dev") and not updater.newer("1.0.0", "1.0.0")
    payload = b"MZ new exe"
    release = {"tag_name": "v9.0.0", "assets": [{"name": "notes.txt"}, {"name": "EmoteDeck.exe", "digest": "",
               "browser_download_url": ""}]}

    class Releases(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(release).encode() if self.path.endswith("/latest") else payload)

    gh = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Releases)
    threading.Thread(target=gh.serve_forever, daemon=True).start()
    gh_url = f"http://127.0.0.1:{gh.server_port}"
    assert updater.latest_release("me/app", gh_url, gh_url) is None  # no checksum: never offered
    release["assets"][1].update(digest="sha256:" + hashlib.sha256(payload).hexdigest(), browser_download_url=gh_url + "/evil/dl")
    assert updater.latest_release("me/app", gh_url, gh_url) is None  # file outside this repo's releases: never offered
    dl = gh_url + "/me/app/releases/download/v9.0.0/EmoteDeck.exe"
    release["assets"][1]["browser_download_url"] = dl
    found = updater.latest_release("me/app", gh_url, gh_url)
    assert found == {"version": "9.0.0", "url": dl, "sha256": hashlib.sha256(payload).hexdigest()}, found
    exe = lib / "EmoteDeck.exe"
    exe.write_bytes(b"MZ old exe")
    try:
        updater.install(exe, found["url"], "0" * 64)
        raise AssertionError("a damaged download must not be installed")
    except ValueError:
        assert exe.read_bytes() == b"MZ old exe" and not (lib / "EmoteDeck.exe.new").exists()
    updater.install(exe, found["url"], found["sha256"])
    assert exe.read_bytes() == payload and (lib / "EmoteDeck.exe.old").read_bytes() == b"MZ old exe"
    updater.cleanup(exe)
    assert not (lib / "EmoteDeck.exe.old").exists() and exe.exists()
    exe.unlink()
    gh.shutdown()
    assert call("GET", "/api/info")["version"] == "dev" and call("GET", "/api/info")["update"] is None
    assert status("POST", "/api/update") == 409

    # Startup crashes of the windowed app are kept in a log file (and shown in a dialog) instead of vanishing
    import emote_spawner.__main__ as entry
    log = entry.report_crash("Traceback (most recent call last):\nModuleNotFoundError: No module named 'segno'",
                             log=lib / "crash.log", show=False)
    assert "segno" in log.read_text()
    shown = []
    entry.report_crash = lambda details, **kw: shown.append(details)
    entry.run = lambda: (_ for _ in ()).throw(ImportError("No module named 'segno'"))
    try:
        entry.main()
        raise AssertionError("main() should exit after a startup crash")
    except SystemExit as e:
        assert e.code == 1 and "ImportError" in shown[0], shown

    # PNGtuber: page, frame uploads, talking from the mic level (a fake mic: the test machine may have a real one), hops
    from emote_spawner.services.pngtuber import level_of
    import array, math
    assert level_of(b"") == 0 and level_of(bytes(2048)) == 0
    assert level_of(array.array("h", [32767, -32767] * 512).tobytes()) > 99
    quiet = array.array("h", [int(32767 * 10 ** (-30 / 20) * math.sqrt(2) * math.sin(i / 5)) for i in range(4096)]).tobytes()
    assert 45 < level_of(quiet) < 55, level_of(quiet)  # -30 dBFS sine: halfway between -60 and 0
    page = urllib.request.urlopen(base + "/pngtuber").read().decode()
    assert all(f'data-frame="{f}"' in page for f in ("idle", "talk", "idle_blink", "talk_blink")), "frame missing from pngtuber.html"
    from emote_spawner.services.library import PNGTUBER_MOTIONS
    missing = [m for m in PNGTUBER_MOTIONS if f"\n  {m}: [" not in page]
    assert not missing, f"PNGtuber motions without a MOTIONS entry: {missing}"
    from emote_spawner.services.library import PNGTUBER_RINGS
    missing = [r for r in PNGTUBER_RINGS[1:] if f".ring-{r} #ring" not in page]
    assert not missing, f"PNGtuber rings without a style: {missing}"

    class FakeMic:
        level, status, opened = 0.0, "off", []
        def start(self, device): self.opened.append(device); self.status = "Listening."
        def stop(self): self.level, self.status = 0.0, "off"

    server.mic = mic = FakeMic()
    tuber = []

    def listen_tuber():
        with urllib.request.urlopen(base + "/pngtuber-events", timeout=10) as r:
            for line in r:
                if line.startswith(b"data:") and line[5:].strip().startswith(b"{"):
                    tuber.append(json.loads(line[5:]))
                    if tuber[-1].get("hop"):  # the last thing checked: disconnect
                        return

    threading.Thread(target=listen_tuber, daemon=True).start()
    assert wait_for(lambda: tuber and call("GET", "/api/info")["pngtubers"] == 1)
    assert tuber[0] == {"frames": {"idle": "", "talk": "", "idle_blink": "", "talk_blink": ""}, "motion": "bounce", "intensity": 100, "speed": 1, "sparkles": False,
                        "ring": "off", "ring_color": "#ffd84a", "ring_size": 44, "ring_y": 25, "talking": False}, tuber[0]
    assert not mic.opened and call("GET", "/api/info")["mic"] == "off"  # never opened while off
    idle = call("POST", "/api/pngtuber/frame/idle?filename=me.png", body=png_bytes("blue"))["pngtuber"]["idle"]
    assert wait_for(lambda: tuber[-1].get("frames", {}).get("idle") == f"/pngtuber/frame/idle/{idle}")
    assert urllib.request.urlopen(base + tuber[-1]["frames"]["idle"]).status == 200
    idle2 = call("POST", "/api/pngtuber/frame/idle?filename=me.png", body=png_bytes("green"))["pngtuber"]["idle"]
    assert idle2 != idle and status("GET", f"/pngtuber/frame/idle/{idle}", deck=False) == 404  # the old one is gone
    assert status("GET", f"/pngtuber/frame/talk/{idle2}", deck=False) == 404  # only under its own frame
    assert status("POST", "/api/pngtuber/frame/mouth?filename=me.png", body=png_bytes("red")) == 404
    assert status("POST", "/api/pngtuber/frame/talk?filename=me.png", body=b"nope") == 400
    assert status("POST", "/api/pngtuber/frame/talk?filename=me.png", body=png_bytes("red"), deck=False) == 403
    tcfg = call("GET", "/api/settings")["pngtuber"]
    stored = json.loads((lib / "settings.json").read_text())  # settings.json from 0.7.0: bounce on/off, no motion or sparkles
    stored["pngtuber"] = {**{k: v for k, v in tcfg.items() if k not in ("motion", "intensity", "speed", "sparkles")}, "bounce": False}
    (lib / "settings.json").write_text(json.dumps(stored))
    tcfg = call("GET", "/api/settings")["pngtuber"]
    assert (tcfg["motion"], tcfg["intensity"], tcfg["sparkles"]) == ("none", 100, False) and "bounce" not in tcfg, tcfg
    assert patch_settings({"pngtuber": {**tcfg, "motion": "dance", "intensity": 150, "speed": 1.5}})["pngtuber"]["motion"] == "dance"
    assert wait_for(lambda: tuber[-1].get("motion") == "dance" and tuber[-1]["speed"] == 1.5)
    assert patch_settings({"pngtuber": {**tcfg, "sparkles": True}})["pngtuber"]["sparkles"]
    assert wait_for(lambda: tuber[-1].get("sparkles") is True)
    assert patch_settings({"pngtuber": {**tcfg, "ring": "neon", "ring_color": "#FF00aa", "ring_size": 60.5, "ring_y": 0}})["pngtuber"]["ring"] == "neon"
    assert wait_for(lambda: tuber[-1].get("ring") == "neon" and tuber[-1]["ring_color"] == "#FF00aa" and tuber[-1]["ring_y"] == 0)
    tcfg = {**tcfg, "sparkles": False}
    for bad in ({**tcfg, "ring": "square"}, {**tcfg, "ring_color": "red"}, {**tcfg, "ring_color": "#fff;}body{x"},
                {**tcfg, "ring_size": 5}, {**tcfg, "ring_y": 101}, {**tcfg, "ring_size": True}):
        assert status("PATCH", "/api/settings", body=json.dumps({"pngtuber": bad}).encode(), headers={"Content-Type": "application/json"}) == 400, bad
    for bad in ({**tcfg, "motion": "spin"}, {**tcfg, "intensity": 5}, {**tcfg, "speed": 3}, {**tcfg, "bounce": True},
                {**tcfg, "threshold": 101}, {**tcfg, "threshold": 0}, {**tcfg, "enabled": "yes"}, {**tcfg, "idle": "../settings.json"}, {"enabled": True}):
        assert status("PATCH", "/api/settings", body=json.dumps({"pngtuber": bad}).encode(), headers={"Content-Type": "application/json"}) == 400, bad
    patch_settings({"pngtuber": {**tcfg, "enabled": True, "mic": "USB mic", "threshold": 40}})
    assert mic.opened == ["USB mic"] and call("GET", "/api/info")["mic"] == "Listening."
    mic.level = 39
    time.sleep(0.2)
    assert not call("GET", "/api/pngtuber/level")["talking"]
    mic.level = 41
    assert wait_for(lambda: {"talking": True} in tuber) and call("GET", "/api/pngtuber/level") == {"level": 41, "talking": True, "status": "Listening."}
    mic.level = 71
    assert wait_for(lambda: {"voice": 1.0} in tuber)  # 30 above the threshold: full voice
    mic.level = 5
    time.sleep(0.1)
    assert call("GET", "/api/pngtuber/level")["talking"]  # held for a moment between words
    assert wait_for(lambda: {"talking": False} in tuber and {"voice": 0.0} in tuber)
    patch_settings({"pngtuber": {**tcfg, "enabled": False}})
    assert call("GET", "/api/info")["mic"] == "off"
    call("POST", "/api/emotes?filename=hop.png", png_bytes("red"))
    call("POST", "/api/spawn/hop.png")
    assert wait_for(lambda: tuber[-1] == {"hop": True})

    server.stop()
    assert not server._thread.is_alive(), "server did not shut down with an overlay connected"
    print("OK")


if __name__ == "__main__":
    main()
