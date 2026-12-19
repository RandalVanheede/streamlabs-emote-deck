"""Twitch EventSub over WebSocket: follows, subs, bits and power-ups, raids, watch streaks and charity donations
for the alerts. Uses the streamer's Twitch login (see twitch.py), so it always follows the logged-in account's channel."""

import asyncio
import json
import sys
import urllib.error
import urllib.request
from collections import deque

from websockets.asyncio.client import connect

from emote_spawner.services.twitch import _SSL

EVENTSUB_URL = "wss://eventsub.wss.twitch.tv/ws"
HELIX = "https://api.twitch.tv/helix"
# (type, version, condition): "me" is the logged-in user's id. Charity and power-ups only exist here, not in Streamlabs.
SUBSCRIPTIONS = (
    ("channel.follow", "2", ("broadcaster_user_id", "moderator_user_id")),
    ("channel.subscribe", "1", ("broadcaster_user_id",)),
    ("channel.subscription.message", "1", ("broadcaster_user_id",)),
    ("channel.subscription.gift", "1", ("broadcaster_user_id",)),
    ("channel.bits.use", "1", ("broadcaster_user_id",)),
    ("channel.raid", "1", ("to_broadcaster_user_id",)),
    ("channel.charity_campaign.donate", "1", ("broadcaster_user_id",)),
    ("channel.chat.notification", "1", ("broadcaster_user_id", "user_id")),  # only for watch streaks
)
TIERS = {"1000": "tier 1", "2000": "tier 2", "3000": "tier 3"}
POWER_UPS = {"message_effect": "Message effect", "celebration": "On-screen celebration", "gigantify_an_emote": "Gigantify"}


def _text(value, limit=40) -> str:
    return str(value or "").strip()[:limit]  # viewer-made: shown as text only, cut to fit the top bar validator


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def alert_from(kind: str, event: dict, big_bits: int) -> dict | None:
    """An EventSub notification -> {"kind", "title", "name", "detail", "big"}, or None for events that make no alert."""
    if not isinstance(event, dict):
        return None
    tier = TIERS.get(str(event.get("tier")), "")
    name = _text(event.get("user_name")) or "Anonymous"
    alert = None
    if kind == "channel.follow":
        alert = ("follow", "New follower", name, "")
    elif kind == "channel.subscribe" and not event.get("is_gift"):  # gifted ones: the gift event already says who gave them
        alert = ("sub", "New subscriber", name, tier)
    elif kind == "channel.subscription.message":
        months = event.get("cumulative_months")
        alert = ("sub", "Resub", name, ", ".join(p for p in (_plural(months, "month") if isinstance(months, int) else "", tier) if p))
    elif kind == "channel.subscription.gift":
        total = event.get("total") if isinstance(event.get("total"), int) else 1
        alert = ("sub", "Gifted subs", name if not event.get("is_anonymous") else "Anonymous", ", ".join(p for p in (_plural(total, "gift sub"), tier) if p))
    elif kind == "channel.bits.use":
        bits = event.get("bits") if isinstance(event.get("bits"), int) else 0
        if event.get("type") == "cheer":
            return {"kind": "bits", "title": "Cheer", "name": name, "detail": _plural(bits, "bit"), "big": bits >= big_bits}
        if event.get("type") not in ("power_up", "custom_power_up"):
            return None  # a bits type we don't know (yet): no guessing
        power = event.get("power_up") or {}
        custom = event.get("custom_power_up") or {}
        what = _text(custom.get("title")) if isinstance(custom, dict) and custom.get("title") else POWER_UPS.get(
            power.get("type") if isinstance(power, dict) else None, "Power-up")
        emote = power.get("emote") if isinstance(power, dict) else None
        if isinstance(emote, dict) and emote.get("name"):
            what = f"{what} {_text(emote['name'], 25)}"
        alert = ("power_up", "Power-up", name, f"{what}, {_plural(bits, 'bit')}")
    elif kind == "channel.raid":
        viewers = event.get("viewers") if isinstance(event.get("viewers"), int) else 0
        alert = ("raid", "Raid", _text(event.get("from_broadcaster_user_name")) or "Someone", _plural(viewers, "viewer"))
    elif kind == "channel.charity_campaign.donate":
        amount = event.get("amount") or {}
        try:
            value = f"{amount['value'] / 10 ** amount['decimal_places']:.{amount['decimal_places']}f} {_text(amount['currency'], 3)}"
        except (KeyError, TypeError, ValueError):
            value = ""
        charity = _text(event.get("charity_name"))
        alert = ("donation", "Charity donation", name, (f"{value} for {charity}" if charity else value).strip()[:40])
    elif kind == "channel.chat.notification" and event.get("notice_type") in ("watch_streak", "viewer_milestone"):
        # shortcut: the docs read showed "watch_streak" {streak_count}; "viewer_milestone" {category, value} mirrors IRC's
        # viewermilestone. Both are accepted until a real stream confirms which one Twitch sends.
        streak = event.get("watch_streak") or event.get("viewer_milestone") or {}
        if not isinstance(streak, dict) or streak.get("category", "watch-streak") not in ("watch-streak", "watch_streak"):
            return None
        count = next((v for v in (streak.get("streak_count"), streak.get("value")) if isinstance(v, int)), 0)
        alert = ("streak", "Watch streak", _text(event.get("chatter_user_name")) or "Someone", f"{_plural(count, 'stream')} in a row")
    if not alert:
        return None
    return dict(zip(("kind", "title", "name", "detail"), alert), big=False)


def _helix(method: str, url: str, token: str, client_id: str, body: dict | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {token}", "Client-Id": client_id, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10, context=_SSL if url.startswith("https") else None) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


class EventSub:
    def __init__(self):
        self.status = "off"
        self.active: set[str] = set()  # subscribed types: the Streamlabs socket skips what these already bring

    async def run(self, credentials, client_id: str, on_alert, big_bits, url: str = EVENTSUB_URL, helix: str = HELIX):
        """Connect, subscribe and pass alerts on until cancelled. credentials: TwitchAccount.credentials;
        big_bits: () -> the cheer size that gets the big alert (read per event, so the setting applies at once)."""
        delay, rejected, seen = 2, False, deque(maxlen=100)  # Twitch may deliver a message twice
        while True:
            self.active = set()
            try:
                creds = await credentials(rejected)
                rejected = False
                if not creds:
                    self.status = "Log in to Twitch (Settings, Twitch chat) to get alerts from Twitch."
                    return
                token = creds[1]
                code, me = await asyncio.to_thread(_helix, "GET", f"{helix}/users", token, client_id)
                if code == 401:
                    rejected = True
                    raise ConnectionError("Twitch rejected the login")
                me = me["data"][0]["id"]
                self.status = "connecting"
                missing = []
                ws = await connect(url, open_timeout=10)
                try:
                    session, keepalive = await self._welcome(ws)
                    for kind, version, keys in SUBSCRIPTIONS:
                        code, _ = await asyncio.to_thread(_helix, "POST", f"{helix}/eventsub/subscriptions", token, client_id, {
                            "type": kind, "version": version, "condition": {k: me for k in keys},
                            "transport": {"method": "websocket", "session_id": session}})
                        if code == 401:
                            rejected = True
                            raise ConnectionError("Twitch rejected the login")
                        if code in (202, 409):
                            self.active.add(kind)
                        elif code in (400, 403):  # missing scope, or not eligible (e.g. charity): the other alerts still work
                            missing.append(kind)
                        else:  # 429, 5xx: try again later
                            raise ConnectionError(f"Twitch refused the {kind} alerts ({code})")
                    delay = 2
                    self._set_status(missing)
                    while True:
                        reconnect = await self._listen(ws, keepalive, seen, on_alert, big_bits, missing)
                        # session_reconnect: the new connection keeps the subscriptions; switch once it says welcome
                        new = await connect(reconnect, open_timeout=10)
                        try:
                            _, keepalive = await self._welcome(new)
                        except BaseException:
                            await new.close()
                            raise
                        await ws.close()
                        ws = new
                finally:
                    await ws.close()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # offline, Twitch hiccup, odd answers: retry with backoff
                self.status = f"Can't reach Twitch EventSub ({e.__class__.__name__}), retrying"
                print(f"EventSub: {e!r}", file=sys.stderr)
            self.active = set()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    def _set_status(self, missing):
        self.status = "Connected" if not missing else (
            f"Connected, but {', '.join(k.split('.', 1)[1] for k in missing)} alerts are off: click Disconnect, "
            "then Connect Twitch again to allow them")

    @staticmethod
    async def _welcome(ws) -> tuple[str, float]:
        msg = json.loads(await asyncio.wait_for(ws.recv(), 10))
        if msg["metadata"]["message_type"] != "session_welcome":
            raise ConnectionError("no EventSub welcome")
        session = msg["payload"]["session"]
        return session["id"], session.get("keepalive_timeout_seconds") or 10

    async def _listen(self, ws, keepalive, seen, on_alert, big_bits, missing) -> str:
        """Pass notifications on until Twitch asks to move; returns the reconnect URL. Silence past keepalive = dead."""
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), keepalive + 5))
            meta, payload = msg.get("metadata", {}), msg.get("payload", {})
            kind = meta.get("message_type")
            if kind == "session_reconnect":
                return payload["session"]["reconnect_url"]
            if kind == "revocation":  # login revoked or type retired: stop counting on it, so Streamlabs fills in
                gone = (payload.get("subscription") or {}).get("type")
                self.active.discard(gone)
                missing.append(gone)
                self._set_status(missing)
                continue
            if kind != "notification" or meta.get("message_id") in seen:
                continue
            seen.append(meta.get("message_id"))
            alert = alert_from(meta.get("subscription_type"), payload.get("event"), big_bits())
            if alert:
                try:
                    on_alert(alert)
                except Exception as e:  # e.g. settings.json not writable: not a connection problem
                    print(f"EventSub alert not shown: {e!r}", file=sys.stderr)
