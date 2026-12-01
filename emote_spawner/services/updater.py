"""Self-update of the packaged Windows app from the repo's GitHub releases."""

import hashlib
import json
import re
import ssl
import urllib.request
from pathlib import Path

import certifi

ASSET = "EmoteDeck.exe"
_SSL = ssl.create_default_context(cafile=certifi.where())


def _open(url: str):
    return urllib.request.urlopen(url, timeout=30, context=_SSL if url.startswith("https") else None)


def newer(version: str, than: str) -> bool:
    """"v1.10.0" is newer than "1.9.2"; anything is newer than a dev build."""
    parse = lambda v: tuple(int(n) for n in re.findall(r"\d+", v))
    return parse(version) > parse(than)


def latest_release(repo: str, api: str = "https://api.github.com", downloads: str = "https://github.com") -> dict | None:
    """{"version", "url", "sha256"} of the latest release's exe, or None when it has none."""
    with _open(f"{api}/repos/{repo}/releases/latest") as r:
        release = json.loads(r.read())
    asset = next((a for a in release.get("assets", []) if a["name"] == ASSET), None)
    if not asset or not (asset.get("digest") or "").startswith("sha256:"):
        return None  # no checksum, no update: never run a file we can't verify
    if not asset["browser_download_url"].startswith(f"{downloads}/{repo}/releases/download/"):
        return None  # only this repo's own release files
    return {"version": release["tag_name"].removeprefix("v"), "url": asset["browser_download_url"],
            "sha256": asset["digest"].removeprefix("sha256:")}


def install(exe: Path, url: str, sha256: str):
    """Download the new exe next to the running one, check it, then swap them. Windows can rename a running exe,
    not overwrite it, so the old one becomes EmoteDeck.exe.old and is deleted at the next start."""
    new, old = exe.with_name(exe.name + ".new"), exe.with_name(exe.name + ".old")
    digest = hashlib.sha256()
    try:
        with _open(url) as r, open(new, "wb") as f:
            while chunk := r.read(1 << 16):
                digest.update(chunk)
                f.write(chunk)
        if digest.hexdigest() != sha256.lower():
            raise ValueError("The download is damaged (checksum mismatch). Try again later.")
    except BaseException:
        new.unlink(missing_ok=True)
        raise
    old.unlink(missing_ok=True)
    exe.rename(old)
    try:
        new.rename(exe)
    except OSError:
        old.rename(exe)  # put the working exe back, or the next start has nothing to run
        raise


def cleanup(exe: Path):
    """Remove what the last update left behind; still locked right after a restart, so try again next time."""
    if not exe.exists():
        return  # never delete the only working copy
    for leftover in (exe.with_name(exe.name + ".old"), exe.with_name(exe.name + ".new")):
        try:
            leftover.unlink(missing_ok=True)
        except OSError:
            pass
