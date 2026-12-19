"""Image library service — copy, list, delete images."""

import copy
import json
import os
import re
import secrets
import time
from pathlib import Path
from PIL import Image as PILImage
import shutil

ALLOWED_EXTENSIONS = {".png", ".gif", ".jpg", ".jpeg", ".webp"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg"}
ANIMATIONS = (
    "none", "shake", "bounce", "spin", "spin-slow", "pulse", "heartbeat", "wobble", "jelly",
    "swing", "grow", "shrink", "zoom", "float", "walk", "run",
    "drop", "peek", "throw", "spiral-out", "fly-by",
)  # must match .fx-* classes in the overlay
COLORS = ("none", "rainbow", "flash")  # must match .c-* classes in the overlay
POSITIONS = ("center", "random", "top", "bottom", "left", "right", "top-left", "top-right", "bottom-left", "bottom-right")
MAX_FILE_SIZE_MB = 10  # max single file size
SCREENS = ("starting", "brb", "ending", "offline", "bar", "frame")  # must match the screens in ui/screens.html
BAR_ITEMS = ("cheer", "sub", "follow", "donation")
# The Border's game window shapes, width:height, for the normal and the vertical layout (must match FRAME_RATIOS in ui/deck.html)
FRAME_RATIOS = ("4:5", "3:4", "1:1", "5:4", "4:3", "3:2", "16:10", "16:9", "18:9", "19:9", "19.5:9", "20:9", "21:9", "32:9")
DEFAULT_PULLER = {"image": "", "size": 21, "x": 50, "y": 0}  # transition character: uploaded file ("" = built-in mascot), vw / % / vw
DEFAULT_COLORS = {"ground": "#002ec1", "night": "#170736", "accent": "#f80af8", "glow": "#01c9fd"}
PNGTUBER_FRAMES = ("idle", "talk", "idle_blink", "talk_blink")  # uploaded file names, "" = none
PNGTUBER_RINGS = ("off", "thin", "neon", "double", "disc")  # must match the .ring-* styles in ui/pngtuber.html
PNGTUBER_MOTIONS = ("bounce", "hop", "jelly", "squash", "bob", "tilt", "nod", "pop", "shake", "float", "dance", "none")  # must match MOTIONS in ui/pngtuber.html
# enabled opens the mic; mic "" = system default; motion while talking at intensity % and speed ×; hop when an emote fires;
# a ring behind the avatar, ring_size wide and centred ring_y down, both in % of the source's height
ALERT_KINDS = ("follow", "sub", "bits", "power_up", "raid", "streak", "donation")  # must match KINDS in ui/alerts.html
# Alerts: seconds on screen, the cheer size that gets the big alert, and per kind on/off, an uploaded sound ("" = none), volume %
DEFAULT_ALERTS = {"duration": 6, "big_bits": 1000, **{k: {"on": True, "sound": "", "volume": 80} for k in ALERT_KINDS}}
DEFAULT_PNGTUBER = {**{f: "" for f in PNGTUBER_FRAMES}, "enabled": False, "mic": "", "threshold": 30,
                    "motion": "bounce", "intensity": 100, "speed": 1, "sparkles": False, "hop": True,
                    "ring": "off", "ring_color": "#ffd84a", "ring_size": 44, "ring_y": 25}


# App-wide settings (settings.json): default value and validator per key. "token" is managed by the library itself.
def _number(lo, hi):
    return lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi


def _schedule(v):
    """[{"day": 0-6 (Monday first), "time": "HH:MM", "weeks": "every" | "even" | "odd"}], at most 21."""
    return isinstance(v, list) and len(v) <= 21 and all(
        isinstance(e, dict) and set(e) == {"day", "time", "weeks"}
        and isinstance(e["day"], int) and not isinstance(e["day"], bool) and 0 <= e["day"] <= 6
        and isinstance(e["time"], str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", e["time"]) is not None
        and e["weeks"] in ("every", "even", "odd") for e in v)


def _recent(v):
    return isinstance(v, dict) and set(v) <= set(BAR_ITEMS) and all(
        isinstance(x, dict) and set(x) == {"name", "detail"} and all(isinstance(s, str) and len(s) <= 40 for s in x.values())
        for x in v.values())


def _scene_shapes(v):
    return isinstance(v, dict) and len(v) <= 200 and all(isinstance(k, str) and len(k) <= 200 and x in FRAME_RATIOS for k, x in v.items())


SETTINGS = {
    "size": (256, _number(64, 1024), "Size must be 64 to 1024 pixels"),
    "position": ("center", lambda v: v in ("center", "random"), "Position must be 'center' or 'random'"),
    "duration": (3, _number(1, 15), "Display time must be 1 to 15 seconds"),
    "cooldown_global": (2, _number(0, 600), "Cooldown must be 0 to 600 seconds"),
    "cooldown_emote": (5, _number(0, 600), "Cooldown must be 0 to 600 seconds"),
    "channel": ("", lambda v: isinstance(v, str) and (v == "" or re.fullmatch(r"\w{3,25}", v) is not None),
                "Twitch channel names are 3 to 25 letters, digits or underscores"),
    "emote_list_minutes": (0, lambda v: v in (0, 5, 10, 15, 30, 60), "Auto-post must be off, 5, 10, 15, 30 or 60 minutes"),
    "remote_enabled": (False, lambda v: isinstance(v, bool), "Phone remote must be on or off"),
    "streamlabs_token": ("", lambda v: isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.\-]{0,200}", v) is not None,
                         "The Streamlabs token has only letters, digits, . - and _ (at most 200)"),
    "order": ([], lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v), "Order must be a list of file names"),
    # Stream screens (ui/screens.html)
    "scene_map": ({}, lambda v: isinstance(v, dict) and len(v) <= 200 and all(isinstance(k, str) and len(k) <= 200 and x in SCREENS
                                                                               for k, x in v.items()),
                  "Each Streamlabs scene shows one of the screens, or nothing"),
    "transition_seconds": (2, _number(0.5, 6), "The transition takes 0.5 to 6 seconds"),
    "colors": (DEFAULT_COLORS, lambda v: isinstance(v, dict) and set(v) == set(DEFAULT_COLORS)
               and all(isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c) for c in v.values()),
               "Colours are #rrggbb values for ground, night, accent and glow"),
    "ending_minutes": (5, lambda v: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 120,
                       "The Ending soon timer is 0 (off) to 120 whole minutes"),
    "frame_size": (70, _number(40, 78), "The game window on the Border screen is 40 to 78% of the screen width"),
    "frame_ratio": ("16:9", lambda v: v in FRAME_RATIOS, "The Border's game window is one of the listed shapes, from 4:5 to 32:9"),
    "frame_shape": ("16:9", lambda v: v in FRAME_RATIOS, "The vertical Border's game window is one of the listed shapes, from 4:5 to 32:9"),
    # Per Streamlabs scene id, else frame_ratio / frame_shape
    "scene_ratio": ({}, _scene_shapes, "Each Border scene's game window is one of the listed shapes, from 4:5 to 32:9"),
    "scene_shape": ({}, _scene_shapes, "Each Border scene's vertical game window is one of the listed shapes, from 4:5 to 32:9"),
    "schedule": ([], _schedule, "Each stream needs a day, a time (HH:MM) and every, even or odd weeks; at most 21"),
    "bar_items": ({item: True for item in BAR_ITEMS},
                  lambda v: isinstance(v, dict) and set(v) == set(BAR_ITEMS) and all(isinstance(x, bool) for x in v.values()),
                  "Top bar items are on or off: cheer, sub, follow and donation"),
    "socket_token": ("", lambda v: isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.\-]{0,2000}", v) is not None,
                     "The socket token has only letters, digits, . - and _"),
    "puller": (DEFAULT_PULLER, lambda v: isinstance(v, dict) and set(v) == set(DEFAULT_PULLER)
               and isinstance(v["image"], str) and len(v["image"]) <= 200 and "/" not in v["image"] and "\\" not in v["image"]
               and _number(5, 60)(v["size"]) and _number(0, 100)(v["x"]) and _number(-40, 40)(v["y"]),
               "Transition character: an uploaded image (or none), size 5 to 60, left 0 to 100, up/down -40 to 40"),
    "alerts": (DEFAULT_ALERTS, lambda v: isinstance(v, dict) and set(v) == set(DEFAULT_ALERTS)
               and _number(2, 30)(v["duration"]) and isinstance(v["big_bits"], int) and _number(2, 1000000)(v["big_bits"])
               and all(isinstance(v[k], dict) and set(v[k]) == {"on", "sound", "volume"} and isinstance(v[k]["on"], bool)
                       and isinstance(v[k]["sound"], str) and len(v[k]["sound"]) <= 200 and "/" not in v[k]["sound"]
                       and "\\" not in v[k]["sound"] and _number(0, 100)(v[k]["volume"]) for k in ALERT_KINDS),
               "Alerts: 2 to 30 seconds, big cheers from 2 to 1000000 whole bits, and per alert on/off, an uploaded sound (or none) and volume 0 to 100"),
    "recent": ({}, _recent, "Latest supporters are names and details of at most 40 characters"),
    "pngtuber": (DEFAULT_PNGTUBER, lambda v: isinstance(v, dict) and set(v) == set(DEFAULT_PNGTUBER)
                 and all(isinstance(v[f], str) and len(v[f]) <= 200 and "/" not in v[f] and "\\" not in v[f] for f in PNGTUBER_FRAMES)
                 and isinstance(v["mic"], str) and len(v["mic"]) <= 200 and _number(1, 100)(v["threshold"])
                 and v["motion"] in PNGTUBER_MOTIONS and _number(10, 200)(v["intensity"]) and _number(0.5, 2)(v["speed"])
                 and all(isinstance(v[k], bool) for k in ("enabled", "sparkles", "hop"))
                 and v["ring"] in PNGTUBER_RINGS and isinstance(v["ring_color"], str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v["ring_color"])
                 and _number(10, 150)(v["ring_size"]) and _number(0, 100)(v["ring_y"]),
                 "PNGtuber: uploaded images (or none), a microphone name, a known motion, intensity 10 to 200, speed 0.5 to 2, threshold 1 to 100 (0 would count silence as talking), on/off switches, a known ring style in #rrggbb, ring size 10 to 150 and height 0 to 100"),
}

def _optional(valid):
    return lambda v: v is None or valid(v)


def _whole(lo, hi):
    return lambda v: isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


# Per-emote settings (deck.json). None for size/position/duration means "use the app-wide setting".
EMOTE_SETTINGS = {
    "animation": ("none", lambda v: v in ANIMATIONS, "Unknown animation"),
    "color": ("none", lambda v: v in COLORS, "Unknown color effect"),
    "volume": (100, _whole(0, 100), "Volume must be a whole number from 0 to 100"),
    "speed": (1, _number(0.25, 4), "Speed must be 0.25 to 4 times"),
    "count": (1, _whole(1, 10), "Count must be 1 to 10"),
    "mirror": (False, lambda v: isinstance(v, bool), "Mirror must be on or off"),
    "both_ways": (True, lambda v: isinstance(v, bool), "Both ways must be on or off"),  # off: crossing motions only go left to right
    "chat": (True, lambda v: isinstance(v, bool), "Chat use must be on or off"),  # off: only the deck (and hotkeys, links) fire it
    "rotate": (0, _number(-180, 180), "Tilt must be -180 to 180 degrees"),
    "size": (None, _optional(SETTINGS["size"][1]), SETTINGS["size"][2]),
    "position": (None, _optional(lambda v: v in POSITIONS), "Unknown position"),
    "duration": (None, _optional(SETTINGS["duration"][1]), SETTINGS["duration"][2]),
}
COMMAND_RE = re.compile(r"[a-z0-9_]{1,25}")


def default_command(filename: str) -> str:
    return re.sub(r"[^a-z0-9_]", "", Path(filename).stem.lower())[:25]


class LibraryError(Exception):
    pass


def _write_json(path: Path, data):
    """Write via a temp file so a crash mid-write can't leave a truncated file (and e.g. a lost spawn token).
    Owner-only: settings.json and twitch.json hold tokens."""
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)  # O_CREAT keeps an existing file's mode
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(json.dumps(data, indent=2))
    os.replace(tmp, path)


class Library:
    def __init__(self, library_dir: Path):
        library_dir.mkdir(parents=True, exist_ok=True)
        self.library_dir = library_dir.resolve()  # resolved, so get_path's containment check survives symlinks/junctions

    def _validate_image(self, src: Path) -> tuple[str, int]:
        """Validate an image file. Returns (name, size_kb)."""
        if src.suffix.lower() not in ALLOWED_EXTENSIONS:
            raise LibraryError(
                f"Unsupported format '{src.suffix}'. "
                f"Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
            )
        size = src.stat().st_size
        if size > MAX_FILE_SIZE_MB * 1024 * 1024:
            raise LibraryError(f"File too large: {size // 1024}KB (max {MAX_FILE_SIZE_MB}MB)")
        # Quick open test
        try:
            with PILImage.open(src) as img:
                img.verify()
        except Exception:
            raise LibraryError(f"Invalid image file: {src.name}")
        # Use a sanitized name to avoid conflicts
        base = src.stem
        ext = src.suffix
        dest = self.library_dir / f"{base}{ext}"
        if dest.exists():
            counter = 1
            while (self.library_dir / f"{base}_{counter}{ext}").exists():
                counter += 1
            dest = self.library_dir / f"{base}_{counter}{ext}"
            base = f"{base}_{counter}"
        return f"{base}{ext}", size // 1024

    def add_image(self, src: Path) -> str:
        """Copy an image into the library. Returns the new filename."""
        if not src.is_file():
            raise LibraryError(f"Source not found: {src}")
        name, _ = self._validate_image(src)
        dest = self.library_dir / name
        shutil.copy2(src, dest)
        return name

    def list_images(self) -> list[dict]:
        """Image info dicts in deck order (settings "order"; emotes not in it go last, by name)."""
        order = {name: i for i, name in enumerate(self.app_settings()["order"])}
        images = []
        for p in sorted(self.library_dir.iterdir(), key=lambda p: (order.get(p.name, len(order)), p.name)):
            if p.suffix.lower() not in ALLOWED_EXTENSIONS:
                continue
            try:
                if not p.is_file():  # a folder called "x.png" is not an emote
                    continue
                images.append({
                    "filename": p.name,
                    "size_kb": p.stat().st_size // 1024,
                    "sound": self.sound_for(p.name),
                    "sound_version": self.sound_version(p.name),
                    **self.settings(p.name),
                })
            except OSError:  # deleted while listing
                continue
        return images

    def delete_image(self, filename: str) -> bool:
        """Remove an image from the library."""
        target = self.get_path(filename)  # traversal-safe
        if target is None:
            return False
        self.remove_sound(target.name)
        meta = self._meta()
        if meta.pop(target.name, None) is not None:
            self._save_meta(meta)
        target.unlink()
        return True

    def rename_image(self, filename: str, new_stem: str) -> str:
        """Rename an emote (keeps its extension); its sound, settings and deck position move along."""
        target = self.get_path(filename)
        if target is None:
            raise LibraryError(f"Emote not found: {filename}")
        new_stem = new_stem.strip()
        if not re.fullmatch(r"[\w][\w\- ]{0,39}", new_stem):
            raise LibraryError("Names are 1 to 40 letters, digits, spaces, - or _")
        if new_stem.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
            raise LibraryError(f"'{new_stem}' is a reserved name on Windows")
        new = new_stem + target.suffix
        if new == target.name:
            return new
        sound = self.sound_for(target.name)
        new_sound = new + sound[len(target.name):] if sound else None
        taken = {p.name.casefold() for p in self.library_dir.iterdir()} - {target.name.casefold(), (sound or "").casefold()}
        if new.casefold() in taken or (new_sound and new_sound.casefold() in taken):
            raise LibraryError(f"There already is an emote called {new_stem}")
        target.rename(self.library_dir / new)
        if sound:
            (self.library_dir / sound).rename(self.library_dir / new_sound)
        meta = self._meta()
        if target.name in meta:
            meta[new] = meta.pop(target.name)
            self._save_meta(meta)
        order = self.app_settings()["order"]
        if target.name in order:
            self.update_app_settings({"order": [new if n == target.name else n for n in order]})
        return new

    # Per-emote settings live in deck.json: {"kappa.png": {"animation": "shake", "volume": 80}}
    def _meta(self) -> dict:
        try:
            return json.loads((self.library_dir / "deck.json").read_text())
        except (FileNotFoundError, ValueError):
            return {}

    def _save_meta(self, meta: dict):
        _write_json(self.library_dir / "deck.json", meta)

    def settings(self, filename: str) -> dict:
        stored = self._meta().get(Path(filename).name, {})
        if stored.get("animation") == "flash":  # flash moved from the animations to the color effects (0.2.0 decks)
            stored = {"color": "flash", **stored, "animation": "none"}
        return {**{k: default for k, (default, _, _) in EMOTE_SETTINGS.items()},
                "command": default_command(filename), **stored}

    def update_settings(self, filename: str, changes: dict):
        """Partial update; size, position and duration take None to go back to the app-wide setting."""
        target = self.get_path(filename)
        if target is None:
            raise LibraryError(f"Emote not found: {filename}")
        changes = dict(changes)
        for key, value in changes.items():
            if key == "command":
                if not isinstance(value, str) or not COMMAND_RE.fullmatch(value := value.lower().removeprefix("!")):
                    raise LibraryError("Chat commands are 1 to 25 letters, digits or underscores")
                changes[key] = value
            elif key not in EMOTE_SETTINGS:
                raise LibraryError(f"Unknown setting '{key}'")
            elif not EMOTE_SETTINGS[key][1](value):
                raise LibraryError(EMOTE_SETTINGS[key][2])
        meta = self._meta()
        meta.setdefault(target.name, {}).update(changes)
        self._save_meta(meta)

    # App-wide settings live in settings.json
    def app_settings(self) -> dict:
        path = self.library_dir / "settings.json"
        try:
            stored = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            stored = {}
        missing = [k for k in ("token", "remote_token") if not stored.get(k)]
        for key in missing:
            stored[key] = secrets.token_urlsafe(16)
        if missing:
            _write_json(path, stored)
        merged = {**{k: copy.deepcopy(default) for k, (default, _, _) in SETTINGS.items()}, **stored}  # callers may edit dicts
        for k in ("pngtuber", "alerts"):  # keys added in a later version get their default, so older settings.json stays valid
            if isinstance(stored.get(k), dict):
                merged[k] = {**copy.deepcopy(SETTINGS[k][0]), **{a: b for a, b in stored[k].items() if a in SETTINGS[k][0]}}
                for a, default in SETTINGS[k][0].items():  # one level deeper too: each alert kind's own settings
                    if isinstance(default, dict) and isinstance(merged[k][a], dict):
                        merged[k][a] = {**default, **{x: y for x, y in merged[k][a].items() if x in default}}
        old = stored.get("pngtuber")
        if isinstance(old, dict) and old.get("bounce") is False and "motion" not in old:  # 0.7.0 had a bounce on/off
            merged["pngtuber"]["motion"] = "none"
        return merged

    def update_app_settings(self, changes: dict) -> dict:
        current = self.app_settings()
        for key, value in changes.items():
            if key not in SETTINGS:
                raise LibraryError(f"Unknown setting '{key}'")
            _, valid, message = SETTINGS[key]
            if not valid(value):
                raise LibraryError(message)
            current[key] = value
        _write_json(self.library_dir / "settings.json", current)
        return current

    def regenerate_token(self, key: str = "token") -> str:
        """New random key: "token" (bot spawn links) or "remote_token" (paired phones)."""
        assert key in ("token", "remote_token")
        current = self.app_settings()
        current[key] = secrets.token_urlsafe(16)
        _write_json(self.library_dir / "settings.json", current)
        return current[key]

    def store_alert_sound(self, kind: str, src: Path) -> str:
        """Save an uploaded alert sound in alerts/<kind>/ (replacing the previous one); returns its new file name."""
        ext = src.suffix.lower()
        if ext not in AUDIO_EXTENSIONS:
            raise LibraryError(f"Unsupported sound '{src.suffix}'. Allowed: {', '.join(sorted(AUDIO_EXTENSIONS))}")
        folder = self.library_dir / "alerts" / kind
        folder.mkdir(parents=True, exist_ok=True)
        name = f"sound-{time.time_ns()}{ext}"  # a new name per upload, so the browser source never plays a cached old one
        shutil.copyfile(src, folder / name)
        for old in folder.iterdir():
            if old.name != name:
                old.unlink(missing_ok=True)
        return name

    # A sound is stored next to its emote as "<emote filename><audio ext>", e.g. kappa.png.mp3
    def sound_for(self, filename: str) -> str | None:
        for ext in AUDIO_EXTENSIONS:
            if (self.library_dir / f"{Path(filename).name}{ext}").is_file():
                return f"{Path(filename).name}{ext}"
        return None

    def sound_version(self, filename: str) -> int | None:
        """Changes whenever the sound is replaced, so overlays know to reload their decoded copy."""
        sound = self.sound_for(filename)
        return (self.library_dir / sound).stat().st_mtime_ns if sound else None

    def set_sound(self, filename: str, src: Path) -> str:
        """Attach (or replace) the sound effect for an emote. Returns the stored sound filename."""
        target = self.get_path(filename)
        if target is None:
            raise LibraryError(f"Emote not found: {filename}")
        ext = src.suffix.lower()
        if ext not in AUDIO_EXTENSIONS:
            raise LibraryError(f"Unsupported sound '{src.suffix}'. Allowed: {', '.join(sorted(AUDIO_EXTENSIONS))}")
        if src.stat().st_size > MAX_FILE_SIZE_MB * 1024 * 1024:
            raise LibraryError(f"Sound too large (max {MAX_FILE_SIZE_MB}MB)")
        self.remove_sound(target.name)
        shutil.copy(src, self.library_dir / f"{target.name}{ext}")  # not copy2: mtime must be "now" for sound_version
        return f"{target.name}{ext}"

    def remove_sound(self, filename: str):
        sound = self.sound_for(filename)
        if sound:
            (self.library_dir / sound).unlink()

    def get_path(self, filename: str) -> Path | None:
        """Resolve a filename to an absolute path (use with caution)."""
        # Prevent directory traversal
        safe = Path(filename).name
        resolved = (self.library_dir / safe).resolve()
        if not resolved.is_file() or not resolved.is_relative_to(self.library_dir):
            return None
        return resolved
