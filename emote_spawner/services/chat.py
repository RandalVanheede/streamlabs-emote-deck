"""Twitch chat client: anonymous and read-only, or logged in as the streamer so it can also post."""

import asyncio
import random
import ssl
import time

import certifi

TWITCH_IRC = ("irc.chat.twitch.tv", 6697, True)
READ_TIMEOUT = 360  # Twitch PINGs about every 5 min; silence longer than this means a dead (half-open) connection


async def run_chat(channel: str, on_message, on_status, irc=TWITCH_IRC, credentials=None, outbox=None):
    """Join #channel and call on_message(text) for every chat message. Reconnects until cancelled.
    With credentials (async (rejected) -> (login, token) | None) it logs in and posts what arrives in outbox."""
    host, port, tls = irc
    # certifi: python.org builds on macOS ship without system CA certificates
    context = ssl.create_default_context(cafile=certifi.where()) if tls else None
    delay, rejected = 2, False
    while True:
        on_status("connecting")
        writer, connected_at, sender = None, None, None
        try:
            creds = await credentials(rejected) if credentials else None
            rejected = False
            login = f"PASS oauth:{creds[1]}\r\nNICK {creds[0]}" if creds else f"PASS SCHMOOPIIE\r\nNICK justinfan{random.randint(10000, 99999)}"
            reader, writer = await asyncio.open_connection(host, port, ssl=context)
            writer.write(f"{login}\r\nJOIN #{channel}\r\n".encode())
            await writer.drain()
            on_status(f"connected as {creds[0]}" if creds else "connected")
            connected_at = time.monotonic()
            if creds and outbox:
                async def send(w=writer):
                    try:
                        while True:
                            text = " ".join((await outbox.get()).split())  # no CR/LF: one message is one IRC line
                            w.write(f"PRIVMSG #{channel} :{text}\r\n".encode())
                            await w.drain()
                    except OSError:
                        w.close()  # the read loop then sees EOF and reconnects
                sender = asyncio.create_task(send())
            marker = f" PRIVMSG #{channel} :"
            while line := await asyncio.wait_for(reader.readline(), READ_TIMEOUT):
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                if text == ":tmi.twitch.tv NOTICE * :Login authentication failed":  # exact: viewers can't fake it
                    rejected = True  # Twitch closes the connection; refresh the token before the next try
                    on_status("Twitch rejected the login, retrying")
                elif text.startswith("PING"):
                    writer.write(("PONG" + text[4:] + "\r\n").encode())
                    await writer.drain()
                elif marker in text:
                    try:
                        on_message(text.split(marker, 1)[1])
                    except Exception:  # one bad message must not end the chat connection
                        pass
            if not rejected:
                on_status("disconnected, retrying")
        except asyncio.TimeoutError:
            on_status("no data from Twitch chat, reconnecting")
        except Exception as e:  # network errors, over-long lines, …; CancelledError still stops the loop
            on_status(f"can't reach Twitch chat ({e.__class__.__name__}), retrying")
        finally:
            if sender:
                sender.cancel()
                while not outbox.empty():  # posts meant for this connection are stale after a reconnect
                    outbox.get_nowait()
            if writer:
                writer.close()
        if connected_at and time.monotonic() - connected_at > 60:
            delay = 2  # only a connection that held up resets the backoff
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)
