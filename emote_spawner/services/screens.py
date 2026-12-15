"""Stream screens: the upcoming-streams schedule and the Streamlabs Socket API (latest cheer, sub, follow, donation)."""

import asyncio
import json
import shutil
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageDraw, ImageSequence

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
PLANS = {"1000": "tier 1", "2000": "tier 2", "3000": "tier 3", "Prime": "Prime"}
ITEMS = {"bits": "cheer", "subscription": "sub", "resub": "sub", "follow": "follow", "donation": "donation"}  # Streamlabs type -> bar item

CHARACTER_EXT = {".png", ".gif", ".webp", ".jpg", ".jpeg"}
MAX_SIDE, MAX_FRAMES, KEY_TOLERANCE, MAX_PIXELS = 800, 300, 48, 2000 * 2000


def store_character(src: Path, folder: Path, remove_background: bool) -> str:
    """Save the uploaded transition character in `folder` (replacing the previous one); returns its new file name.
    remove_background makes the background colour see-through in every frame: whatever touches the edges and is
    close to the top-left pixel's colour (connected areas only, so the same colour inside the character stays)."""
    ext = src.suffix.lower()
    if ext not in CHARACTER_EXT:
        raise ValueError("Use a GIF, PNG, WebP or JPG image")
    try:
        with Image.open(src) as img:
            too_big = img.width * img.height > MAX_PIXELS  # checked before decoding: a small file can unpack huge
            img.verify()
    except Exception:
        raise ValueError("That file is not an image Emote Deck can read")
    if too_big:
        raise ValueError("That image is too large; keep it under 2000 by 2000 pixels")
    folder.mkdir(parents=True, exist_ok=True)
    name = f"character-{time.time_ns()}"  # a new name per upload, so the browser source never shows a cached old one
    if remove_background:
        with Image.open(src) as img:
            frames, durations = [], []
            for i, frame in enumerate(ImageSequence.Iterator(img)):
                if i == MAX_FRAMES:
                    raise ValueError(f"That GIF has more than {MAX_FRAMES} frames")
                rgba = frame.convert("RGBA")
                rgba.thumbnail((MAX_SIDE, MAX_SIDE))
                _key_out(rgba)
                frames.append(rgba)
                durations.append(frame.info.get("duration", 100))
        name += ".gif" if len(frames) > 1 else ".png"
        if len(frames) > 1:
            frames[0].save(folder / name, save_all=True, append_images=frames[1:], duration=durations, loop=0, disposal=2)
        else:
            frames[0].save(folder / name)
    else:
        name += ext
        shutil.copyfile(src, folder / name)
    for old in folder.iterdir():
        if old.name != name:
            old.unlink(missing_ok=True)
    return name


def _key_out(img):
    """Flood the background (from the corners and edge middles) with transparent pixels, in place."""
    w, h = img.size
    bg = img.getpixel((0, 0))
    for seed in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w // 2, 0), (w // 2, h - 1), (0, h // 2), (w - 1, h // 2)):
        px = img.getpixel(seed)
        if px[3] and all(abs(a - b) <= KEY_TOLERANCE for a, b in zip(px[:3], bg[:3])):
            ImageDraw.floodfill(img, seed, (0, 0, 0, 0), thresh=KEY_TOLERANCE)


def week_matches(day: date, weeks: str) -> bool:
    """"every", or "even"/"odd" ISO week number (a 53-week year has two odd weeks in a row, 53 and 1)."""
    return weeks == "every" or (day.isocalendar()[1] % 2 == 0) == (weeks == "even")


def upcoming(schedule: list[dict], now: datetime, count: int = 3) -> list[dict]:
    """The next `count` planned streams after `now`, e.g. [{"day": "Sat", "date": "19 Dec", "time": "15:00"}]."""
    found = []
    for offset in range(29):  # around a 53-week year the next even/odd week can be three weeks away (52 -> 2)
        day = now.date() + timedelta(days=offset)
        for entry in schedule:
            hour, minute = map(int, entry["time"].split(":"))
            start = datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)
            if entry["day"] == day.weekday() and week_matches(day, entry["weeks"]) and start > now:
                found.append(start)
    return [{"day": DAYS[s.weekday()], "date": f"{s.day} {s:%b}", "time": f"{s:%H:%M}"} for s in sorted(set(found))[:count]]


def parse_event(data) -> list[tuple[str, dict]]:
    """A Socket API "event" payload -> [(bar item, {"name", "detail"})]. Unknown or malformed events give []."""
    if not isinstance(data, dict) or not isinstance(data.get("message"), list):
        return []
    kind, platform = data.get("type"), data.get("for")
    if kind == "donation" and platform not in (None, "streamlabs"):
        return []
    if kind != "donation" and platform != "twitch_account":
        return []
    result = []
    for m in data["message"]:
        if not isinstance(m, dict) or kind not in ITEMS or m.get("isTest") or m.get("repeat"):
            continue  # Streamlabs test alerts and replays must not replace the real latest supporter
        name = str(m.get("name") or m.get("from") or "").strip()[:40]
        if not name:
            continue
        if kind == "donation":
            detail = str(m.get("formatted_amount") or m.get("formattedAmount") or m.get("amount") or "")
        elif kind == "bits":
            amount = m.get("amount")
            detail = f"{amount} bit{'' if str(amount) == '1' else 's'}" if amount is not None else "bits"
        elif kind in ("subscription", "resub"):
            months = m.get("months") if isinstance(m.get("months"), int) else 1
            parts = [PLANS.get(str(m.get("sub_plan")), ""), f"{months} months" if months > 1 else ""]
            detail = ", ".join(p for p in parts if p) or "new sub"
        else:
            detail = ""
        result.append((ITEMS[kind], {"name": name, "detail": detail[:40]}))
    return result


class StreamlabsSocket:
    """Streamlabs Socket API client. It speaks Socket.IO v2 (Engine.IO 3) directly over a WebSocket,
    which is all the API needs: a ping every pingInterval and "42" event packets."""

    def __init__(self):
        self.status = "off"
        self.last_event = ""  # shown in the deck, so the streamer can see events arrive (and why one was skipped)

    async def run(self, url: str, token: str, on_event):
        delay = 2
        while True:
            self.status = "connecting"
            try:
                async with connect(f"{url}?token={quote(token)}&EIO=3&transport=websocket", open_timeout=10) as ws:
                    opened = await asyncio.wait_for(ws.recv(), 10)
                    if not opened.startswith("0"):
                        raise ConnectionError("no Engine.IO handshake")
                    interval = json.loads(opened[1:]).get("pingInterval", 25000) / 1000
                    pinger = asyncio.create_task(self._ping(ws, interval))
                    try:
                        async for raw in ws:
                            if not isinstance(raw, str):  # the API only sends text frames
                                continue
                            if raw == "2":  # a server ping (Engine.IO 4 style): answer it
                                await ws.send("3")
                            elif raw.startswith("40"):
                                self.status, delay = "Connected", 2
                            elif raw.startswith("44"):
                                self.status = "Streamlabs refused the socket token. Copy it again."
                                return
                            elif raw.startswith("42"):
                                try:
                                    name, payload = json.loads(raw[2:])[:2]
                                except (ValueError, TypeError):
                                    continue
                                if name == "event":
                                    items = parse_event(payload)
                                    kind = payload.get("type") if isinstance(payload, dict) else None
                                    kind = kind[:40] if isinstance(kind, str) else "?"  # external data, shown in the deck
                                    messages = payload.get("message") if isinstance(payload, dict) else None
                                    tests = isinstance(messages, list) and any(
                                        isinstance(m, dict) and (m.get("isTest") or m.get("repeat")) for m in messages)
                                    self.last_event = f"{kind}" + ("" if items else " (skipped: a test alert or replay)" if tests
                                                                   else " (not shown on the bar)")
                                    for item, info in items:
                                        try:
                                            on_event(item, info)
                                        except Exception as e:  # e.g. settings.json not writable: not a connection problem
                                            print(f"Socket API event not saved: {e!r}", file=sys.stderr)
                    finally:
                        pinger.cancel()
                self.status = "Disconnected from Streamlabs, retrying"
            except Exception:  # offline, wrong token (the server just closes), DNS; CancelledError still stops the loop
                self.status = "Can't reach the Streamlabs Socket API. Check the token and your internet connection."
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    @staticmethod
    async def _ping(ws, interval: float):
        try:
            while True:
                await asyncio.sleep(interval)
                await ws.send("2")
        except ConnectionClosed:  # the read loop notices and reconnects
            pass
