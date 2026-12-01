"""Entry point: starts the HTTP server and opens the deck in a native app window."""

import os
import subprocess
import sys
import traceback
from pathlib import Path


def report_crash(details: str, log: Path | None = None, show: bool = True) -> Path:
    """A windowed app swallows startup errors, so keep them in a log file and show a dialog."""
    log = log or Path.home() / "EmoteDeck-error.log"
    log.write_text(details)
    if show:
        message = f"Emote Deck could not start.\n\n{details.strip().splitlines()[-1]}\n\nFull details: {log}"
        try:
            if sys.platform == "darwin":
                subprocess.run(["osascript", "-e", "on run argv", "-e",
                                'display alert "Emote Deck" message (item 1 of argv) as critical', "-e", "end run", message],
                               timeout=120)
            elif sys.platform == "win32":
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, message, "Emote Deck", 0x10)
            else:
                print(message, file=sys.stderr)
        except Exception:
            pass  # the log file is written either way
    return log


def run():
    # Imported here, not at the top, so a missing module is reported like any other startup error
    import html

    import webview

    from emote_spawner.config import get_config
    from emote_spawner.server import HTTPServerManager
    from emote_spawner.services import updater
    from emote_spawner.services.hotkeys import start_hotkeys

    cfg = get_config()
    if cfg.can_update:
        updater.cleanup(Path(sys.executable))
    server = HTTPServerManager(cfg)
    window = dict(title="Emote Deck", width=1180, height=800, min_size=(640, 520), background_color="#1E1B2E")
    started = server.start()
    if started:
        server.quit = webview.create_window(url=f"{server.base_url}/", **window).destroy
    else:
        webview.create_window(html=(
            "<body style='background:#1E1B2E;color:#ECE8F7;font:16px system-ui;padding:32px'>"
            f"<h1>Emote Deck could not start</h1><p>Port {html.escape(str(cfg.port))} is already in use. "
            "Close the other program using it (or another Emote Deck window) and start the app again.</p></body>"
        ), **window)

    def after_start():
        if started:
            server.hotkey_status = start_hotkeys(server.fire_pad)

    webview.start(after_start)
    server.stop()
    if server.restart_into:  # updated: start the new exe now that the ports are free
        # a fresh onefile instance, not a child of this one (it would reuse our soon-deleted temp folder)
        subprocess.Popen([str(server.restart_into)], env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})


def main():
    try:
        run()
    except Exception:
        report_crash(traceback.format_exc())
        sys.exit(1)


if __name__ == "__main__":
    main()
