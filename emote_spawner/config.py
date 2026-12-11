"""Application configuration."""

import os
import sys
from pathlib import Path


def get_config():
    app_dir = Path(__file__).resolve().parent.parent
    # Packaged app: the per-user app-data folder of the OS
    if getattr(sys, "frozen", False):
        if sys.platform == "win32":
            base = Path(os.environ["APPDATA"])
        elif sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support"
        else:
            base = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local" / "share")
        data_dir = base / "StreamLabsEmoteSpawner"
    else:
        data_dir = app_dir / "emotes"
    data_dir.mkdir(parents=True, exist_ok=True)

    class Config:
        library_dir = data_dir
        host = "127.0.0.1"
        port = 8765  # fixed so the OBS Browser Source URL stays valid
        remote_host = "0.0.0.0"  # phone remote: only listens while switched on in Settings
        remote_port = 8766
        streamlabs_url = "ws://127.0.0.1:59650/api/websocket"  # Streamlabs Desktop's Remote Control (raw WebSocket of its SockJS API)
        streamlabs_socket_url = "wss://sockets.streamlabs.com/socket.io/"  # Streamlabs Socket API: cheers, subs, follows, donations
        # Public client ID of the app registered on dev.twitch.tv (client type "Public": no secret ships with the app)
        twitch_client_id = os.getenv("EMOTE_DECK_TWITCH_CLIENT_ID", "6setycqzeuakcl2my6pb4kvz02hxem")
        update_repo = "RandalVanheede/streamlabs-emote-deck"  # its GitHub releases are the app's updates
        can_update = getattr(sys, "frozen", False) and sys.platform == "win32"  # the packaged exe swaps itself
        spawn_prefix = "spawn_"
        max_library_size_mb = 500

    return Config
