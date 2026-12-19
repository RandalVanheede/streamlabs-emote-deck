"""The streamer's Twitch login (device-code flow: no client secret, no redirect server), so the app can post in chat
and get alerts (follows, subs, bits, …) for the streamer's channel."""

import asyncio
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import certifi

from emote_spawner.services.library import _write_json

OAUTH = "https://id.twitch.tv/oauth2"
# chat, plus what the alerts read through EventSub (services/eventsub.py)
SCOPES = ("chat:read chat:edit moderator:read:followers channel:read:subscriptions bits:read channel:read:charity"
          " user:read:chat")
_SSL = ssl.create_default_context(cafile=certifi.where())


class TwitchAuthError(Exception):
    def __init__(self, message: str, code: int = 0):
        super().__init__(message)
        self.code = code


def _request(url: str, data: dict | None = None, token: str | None = None) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data else None,
                                 headers={"Authorization": f"OAuth {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=10, context=_SSL if url.startswith("https") else None) as r:
            return json.loads(r.read())
    except ValueError:
        raise TwitchAuthError("Twitch sent an unreadable answer") from None
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read()).get("message", "")
        except ValueError:
            message = ""
        raise TwitchAuthError(message or f"Twitch answered {e.code}", e.code) from None


class TwitchAccount:
    """Tokens live in twitch.json in the library folder (never served: LibraryFiles only serves images and sounds)."""

    def __init__(self, path: Path, client_id: str, api: str = OAUTH):
        self.path, self.client_id, self.api = path, client_id, api
        self.status = ""  # shown in the app: login progress or the last problem

    def _load(self) -> dict | None:
        try:
            return json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            return None

    def _save(self, token: dict, login: str):
        _write_json(self.path, {"login": login, "access_token": token["access_token"],
                                "refresh_token": token["refresh_token"], "expires_at": time.time() + token["expires_in"]})

    @property
    def login(self) -> str | None:
        return (self._load() or {}).get("login")

    def logout(self):
        self.path.unlink(missing_ok=True)

    async def start_login(self) -> dict:
        """Ask Twitch for a code the streamer confirms on twitch.tv. Returns user_code, verification_uri, …"""
        if not self.client_id:
            raise TwitchAuthError("This build has no Twitch client ID, so it can't log in to Twitch.")
        return await asyncio.to_thread(_request, f"{self.api}/device", {"client_id": self.client_id, "scopes": SCOPES})

    async def finish_login(self, device: dict) -> str:
        """Wait until the streamer approved the code on twitch.tv; stores the tokens and returns the login name."""
        deadline, interval = time.monotonic() + device["expires_in"], device.get("interval", 5)
        while time.monotonic() < deadline:
            await asyncio.sleep(interval)
            try:
                token = await asyncio.to_thread(_request, f"{self.api}/token", {
                    "client_id": self.client_id, "scopes": SCOPES, "device_code": device["device_code"],
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
            except TwitchAuthError as e:
                if str(e) == "slow_down":
                    interval += 5
                if str(e) in ("authorization_pending", "slow_down"):
                    continue
                raise
            login = (await asyncio.to_thread(_request, f"{self.api}/validate", token=token["access_token"]))["login"]
            self._save(token, login)
            return login
        raise TwitchAuthError("The code expired. Click Connect again.")

    async def credentials(self, rejected: bool = False) -> tuple[str, str] | None:
        """(login, access token) for the chat connection, refreshed when about to expire or when chat rejected it."""
        data = self._load()
        if not data:
            return None
        if rejected or data["expires_at"] - time.time() < 600:
            try:
                token = await asyncio.to_thread(_request, f"{self.api}/token", {
                    "client_id": self.client_id, "grant_type": "refresh_token", "refresh_token": data["refresh_token"]})
            except TwitchAuthError as e:
                if e.code in (400, 401):  # revoked or expired for good: only a new login helps
                    self.logout()
                    self.status = "Twitch login expired. Click Connect Twitch again."
                    return None
                return data["login"], data["access_token"]  # Twitch hiccup: try the old token, refresh next reconnect
            except OSError:  # offline: the connect fails anyway and retries
                return data["login"], data["access_token"]
            self._save(token, data["login"])
            data = self._load()
        return data["login"], data["access_token"]
