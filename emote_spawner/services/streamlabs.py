"""Streamlabs Desktop remote control: list the scenes and switch the active one (JSON-RPC over a WebSocket)."""

import asyncio
import itertools
import json
import sys
import traceback

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

CALL_TIMEOUT = 3  # seconds to wait for Streamlabs to answer one request; below the phone's 4 s fetch timeout
EVENTS = ("sceneSwitched", "sceneAdded", "sceneRemoved")


class StreamlabsError(Exception):
    pass


class Streamlabs:
    def __init__(self, on_change=lambda: None):
        self.scenes: list[dict] = []  # [{"id", "name"}]
        self._active: str | None = None
        self._on_change = on_change  # called on the server loop whenever the active scene changes
        self.status = "off"
        self._ws = None  # set while connected and ready
        self._pending: dict[int, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self._refresh_task: asyncio.Task | None = None

    @property
    def active(self) -> str | None:
        return self._active

    @active.setter
    def active(self, scene_id: str | None):
        if scene_id != self._active:
            self._active = scene_id
            try:
                self._on_change()
            except Exception:  # a stream screens bug must not drop the Streamlabs connection
                traceback.print_exc()

    async def run(self, url: str, token: str):
        """Connect with the Remote Control token and keep the scene list current. Reconnects until cancelled."""
        delay = 2
        while True:
            self.status, step = "connecting", "opening the WebSocket"
            try:
                async with connect(url) as ws:
                    step = "auth"
                    reader = asyncio.create_task(self._read(ws))
                    try:
                        try:
                            if await self._call(ws, "auth", token, resource="TcpServerService") is False:
                                raise StreamlabsError("auth refused")
                        except StreamlabsError:
                            self.status = "Wrong token. Copy it again from Streamlabs: Settings, Remote Control."
                            return  # retrying a refused token is pointless; changing it restarts this
                        for event in EVENTS:
                            step = f"subscribing to {event}"
                            await self._call(ws, event)
                        step = "reading the scenes"
                        await self._fetch(ws)
                        step = "connected"
                        self._ws, self.status, delay = ws, "Connected", 2
                        await reader
                    finally:
                        self._ws = None
                        reader.cancel()
                        if self._refresh_task:
                            self._refresh_task.cancel()
                self.status = "Disconnected from Streamlabs Desktop, retrying"
            except StreamlabsError as e:
                self.status = f"Streamlabs Desktop refused a request: {e}"
            except Exception as e:  # not running / Remote Control off / dropped; CancelledError still stops the loop
                print(f"Streamlabs ({step}): {e!r}", file=sys.stderr)
                self.status = f"Can't reach Streamlabs Desktop. Is it running, with Remote Control on? ({type(e).__name__} while {step}: {e})"
            self.scenes, self.active = [], None
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    async def switch(self, scene_id: str):
        ws = self._ws
        if not ws:
            raise StreamlabsError("Not connected to Streamlabs Desktop.")
        if not any(s["id"] == scene_id for s in self.scenes):
            raise StreamlabsError("That scene no longer exists in Streamlabs Desktop.")
        try:
            await self._call(ws, "makeSceneActive", scene_id)
        except (ConnectionError, ConnectionClosed, asyncio.TimeoutError):
            raise StreamlabsError("Lost the connection to Streamlabs Desktop, or it did not answer.")
        self.active = scene_id  # the sceneSwitched event confirms (or corrects) it

    async def _call(self, ws, method: str, *args, resource: str = "ScenesService"):
        request_id = next(self._ids)
        future = self._pending[request_id] = asyncio.get_running_loop().create_future()
        try:
            await ws.send(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method,
                                      "params": {"resource": resource, "args": list(args)}}))
            return await asyncio.wait_for(future, CALL_TIMEOUT)
        finally:
            self._pending.pop(request_id, None)

    async def _fetch(self, ws):
        scenes = await self._call(ws, "getScenes")
        self.scenes = [{"id": s["id"], "name": str(s.get("name") or s["id"])}
                       for s in scenes if isinstance(s, dict) and isinstance(s.get("id"), str)]
        self.active = await self._call(ws, "activeSceneId")

    async def _read(self, ws):
        """Hand answers to the waiting request (matched by id) and apply events (they have no id)."""
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                future = self._pending.get(msg.get("id"))
                if future and not future.done():
                    if "error" in msg:
                        error = msg["error"]
                        message = error.get("message") if isinstance(error, dict) else None
                        future.set_exception(StreamlabsError(message or "unknown error"))
                    else:
                        future.set_result(msg.get("result"))
                    continue
                event = msg.get("result")
                if not isinstance(event, dict) or event.get("_type") != "EVENT":
                    continue
                if str(event.get("resourceId")).endswith(".sceneSwitched") and isinstance(event.get("data"), dict):
                    self.active = event["data"].get("id")
                else:  # scenes added or removed (or anything we don't know): just ask again
                    if self._refresh_task:  # only the newest refetch may write the list
                        self._refresh_task.cancel()
                    self._refresh_task = asyncio.create_task(self._refetch(ws))
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("closed"))

    async def _refetch(self, ws):
        try:
            await self._fetch(ws)
        except Exception:  # the connection loop reports real trouble
            pass
