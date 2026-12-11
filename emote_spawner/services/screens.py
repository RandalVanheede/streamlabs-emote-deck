"""Stream screens: the upcoming-streams schedule and the Streamlabs Socket API (latest cheer, sub, follow, donation)."""

import asyncio
import json
import sys
from datetime import date, datetime, timedelta
from urllib.parse import quote

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
PLANS = {"1000": "tier 1", "2000": "tier 2", "3000": "tier 3", "Prime": "Prime"}
ITEMS = {"bits": "cheer", "subscription": "sub", "follow": "follow", "donation": "donation"}  # Streamlabs type -> bar item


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
        elif kind == "subscription":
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
                                    for item, info in parse_event(payload):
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
