# StreamLabs Emote Spawner

One Windows desktop app: emote image library + built-in HTTP server + OBS overlay.

## Setup
```bash
pip install -r requirements.txt
python -m emote_spawner
```

## Usage
1. Click **Add emotes** (or drop image files on the window). Images are copied into the library
   (`./emotes` from source; see below for the packaged app).
2. In Streamlabs add a **Browser Source** with the URL shown at the top of the app: `http://127.0.0.1:8765/overlay`.
   The light next to the title turns amber once the overlay is connected.
3. Click a pad to fire it; drag pads to reorder them; click the name in the panel to rename. Its settings open on the right: sound (mp3/wav/ogg), volume,
   motion (shake, bounce, spin, pulse, heartbeat, wobble, jelly, swing, grow, shrink, zoom, float, walk/run/fly-by/throw across the screen at the position's height, drop in from above, peek up from the bottom edge, spiral out, …), a color effect that
   combines with any motion (rainbow bands sweeping over the emote, or flash), and **On screen**: animation speed (0.25–4×),
   its own size, display time and position (empty = **Settings → Overlay**), copies (up to 10 at random spots), tilt and mirror, and whether walk/run/fly-by/throw may also go right to left.
4. Chat bots / Streamer.bot / a hardware deck can fire too, with the links from **Settings → Spawn links for bots**:
   `GET http://127.0.0.1:8765/spawn/random?token=…` or `/spawn/{filename}?token=…`. The secret token stops other
   websites from firing emotes on your stream; **Make new links** replaces it.
   **Settings → Cooldowns** limits how often bot links and chat commands fire (429 when cooling down);
   your own pad presses and hotkeys always fire.
5. Twitch chat: set your channel in **Settings → Twitch chat**. Viewers fire an emote by typing its command
   (shown per pad, default its name), e.g. `!angry`, or `!random`. Chat is read anonymously; no login needed.
   Untick **Chat can use it** on a pad to keep it for yourself: chat can't fire it (not via `!random` either)
   and it's left out of the posted list; your pad, hotkeys and spawn links still fire it.
   To post the list of commands in chat, click **Connect Twitch** and approve the code on twitch.tv. The app then
   answers `!emotes` (at most once a minute), has a **Post list now** button, and can auto-post every 5–60 minutes.
   Tokens are kept in `twitch.json` in the library folder; **Disconnect** deletes them.
   Builds need a Twitch client ID: register an app on dev.twitch.tv (client type **Public**, any HTTPS OAuth redirect URL,
   e.g. `https://localhost`: the device-code login never uses it). The built-in ID is in `emote_spawner/config.py`; `EMOTE_DECK_TWITCH_CLIENT_ID` overrides it.
6. Hotkeys: **Ctrl+Shift+1 … Ctrl+Shift+0** fire pads 1–10 (the small number on each pad), also while a game has
   focus. On macOS this needs **System Settings → Privacy & Security → Accessibility** for EmoteDeck (or your
   terminal when running from source); restart the app after allowing it. Linux: only while the app has focus.
7. Phone remote: **Settings → Phone remote → Turn on**, scan the QR code with your phone's camera and open the link.
   The phone then shows only the emote icons (in deck order) and fires them; everything else is managed on the PC.
   The gear on the phone sets the grid size, saved separately for portrait and landscape; if there are more emotes
   than cells, the pads shrink so everything fits without scrolling. Phone taps ignore cooldowns, like your own pads.
   - Phone and PC must be on the same Wi-Fi (not guest Wi-Fi with client isolation, VPN or mobile data).
   - It is plain HTTP, so only use it on a network you trust: someone on the same Wi-Fi who catches the pairing link
     can fire emotes and switch your Streamlabs scenes. **Unpair all phones** makes the old QR code useless.
   - It runs on a separate port (8766) that only exists while the remote is on. It can list the pads, load their
     images, fire them and switch Streamlabs scenes, nothing else. The first time, Windows/macOS may ask to allow network access (private networks).
   - If the PC's address changes (router DHCP), scan the new QR code, or reserve the PC's address in your router.
   - Over plain HTTP, Chrome on Android usually can't install it as a standalone app: "Add to Home screen" gives a
     shortcut that opens in the browser. Use the Fullscreen button in the phone's gear menu.
8. Streamlabs scenes: in Streamlabs Desktop open **Settings → Remote Control**, click the QR code, choose **Show details**
   and copy the token. Paste it in **Settings → Streamlabs scenes**. The scenes then show as buttons above the pads, and on the
   phone remote; tap one to switch. Streamlabs Desktop must be running (the app reconnects by itself when it starts later).
   The token is kept in `settings.json`, like the spawn token; clear the field to turn it off. The address
   (`ws://127.0.0.1:59650/api/websocket`) is `streamlabs_url` in `emote_spawner/config.py`.
9. Stream screens: Starting soon, Be right back, Ending soon, Offline, a top bar over gameplay and a Border (the top bar
   and artwork around a smaller game window, 40–78% of the width in a shape from 4:5 to 32:9 (19:9 and 19.5:9 included), with room on the left for the PNGtuber), with a mascot that
   pulls the next screen down. Add one **Browser Source** (1920×1080) with `http://127.0.0.1:8765/screens` to a scene,
   then add it to your other scenes with **Add Existing Source** so they share one page. In its properties turn off
   **Shutdown source when not visible** and **Refresh browser when scene becomes active**, and set the Streamlabs scene
   transition to **Cut**. In **Settings → Stream screens** pick which screen each Streamlabs scene shows, and for a Border scene its own normal and vertical game window shape (needs the
   Streamlabs scenes token from step 8); unmapped scenes show nothing. **Show now** switches by hand until the next
   Streamlabs scene switch. Also there: transition length, the Ending soon timer (counts down from when it comes up;
   0 hides it), four colours, which top bar items show, and the streams listed on Offline (day, time, every / even /
   odd ISO week; Offline shows the next three).
   The top bar's cheer, sub, follow and donation names come from the Streamlabs **Socket API**: on streamlabs.com open
   **Settings → API Settings → API Tokens**, copy **Your Socket API Token** and paste it in the same section. The app
   keeps the latest of each in `settings.json`, so they survive a restart.
   **Vertical output** (Streamlabs Dual Output, for TikTok or Shorts): a source shared by both outputs is one page at one
   size, so add a second **Browser Source** at **1080×1920** with the same URL and show it only in the vertical output.
   A source taller than wide switches to the portrait layout by itself: the sign stacks, the top bar wraps to two rows
   and the Border's game window is full width under it, in the shape picked at **Vertical Border window** (4:5 to
   32:9, or per Border scene; crop the game capture to match), with the PNGtuber below. The alerts and emote overlay pages work the
   same way: add a 1080×1920 copy for the vertical output.
10. Alerts: follows, subs (new, resubs, gifts), cheers (a bigger alert from **Big cheer from** bits on), power-ups,
   raids, watch streaks and (charity) donations, shown one at a time at the top with the mascot, in the stream screen
   colours. Add a **Browser Source** (1920×1080) with `http://127.0.0.1:8765/alerts` on top of your scenes. Twitch alerts
   come from Twitch **EventSub** through **Connect Twitch** (step 5), logged in as the channel owner; logins from before
   alerts existed lack the permissions, so click **Disconnect** and connect again. Streamlabs tips come from the Socket
   API token (step 9); without a Twitch login the socket's follows, subs and cheers show too. In **Settings → Alerts**:
   time on screen, the big-cheer size, and per alert on/off, **Test**, a sound (mp3/wav/ogg) and its volume.
   The top bar's latest supporters follow the same events.
11. PNGtuber: an avatar that shows its talking image while you speak. In **Settings → PNGtuber** upload an idle image
   (needed) and optionally talking, blink and talking + blink images (transparent PNGs, or tick **Remove background**),
   add a **Browser Source** with `http://127.0.0.1:8765/pngtuber` sized to where the avatar should stand, and tick
   **Turn on**. Pick the microphone and drag **Talk above** just over your quiet level (the meter turns amber while it
   counts as talking; it keeps talking 0.25 s after you stop). It blinks every 2.5–6 s. While talking it moves with your voice (louder moves more) and eases back
   to rest when you stop, frames crossfading: bounce, hop, jelly, squash &
   stretch, bob, tilt, nod, pop, shake, float up or dance, with an intensity and speed slider; it can also sparkle; and it can
   hop when an emote fires. The app only opens the microphone while this is on; the sound never leaves your PC, only
   talking on/off and how loud goes to the page. Windows: allow **Privacy → Microphone → Let desktop apps access your microphone**.
   Linux from source needs PortAudio (`apt install libportaudio2`).

Each spawn shows for the display time (default 3 s) with a quick (0.15 s) fade in and out, in the centre or at a
random spot, at the size you pick (**Settings → Overlay**). Emotes without an animation also pop in with a bounce.
Its sound plays at the pad's volume for at most the display time, then fades out over 0.6 s; shorter sounds play
once (no loop). A new spawn replaces the one on screen, image and sound.

The app window is a web page (`emote_spawner/ui/deck.html`) shown with pywebview: Edge WebView2 on Windows
(built into Windows 10/11), WebKit on macOS. Its `/api/*` calls are refused unless they come from the app itself.

Other endpoints: `/images` (list), `/health`, `/static/{filename}`, `/screen-state` and `/screen-events` (what the stream screens show), `/pngtuber-events` (avatar images, talking, hops).

## Self-check
```bash
python -m tests.test_app
```

## Package the app
GitHub builds the Windows exe for you (`.github/workflows/build.yml`): every push to `main` runs the self-check and
builds `EmoteDeck.exe`; download it from the run's **Artifacts** under the repo's **Actions** tab. Push a tag such as
`v1.0.0` to also publish it as a release. To build by hand instead:

**Releases and auto-update.** To release, push a tag: `git tag v0.2.0 && git push origin v0.2.0` (always
`vMAJOR.MINOR.PATCH`, higher than the last one). The build bakes that version into the exe and publishes it as the
latest release. The packaged Windows app checks the latest release at startup and then every hour; when it is newer, an **Update to …**
button appears in the top bar. It downloads the exe, checks it against the SHA-256 GitHub lists for the file, swaps it
for the running one (the old one is kept as `EmoteDeck.exe.old` until the next start) and restarts. Builds from
source and from `main` (version "dev") never update themselves.


Build on the OS you target (PyInstaller does not cross-compile). `pip install pyinstaller` first.

Windows (single `EmoteDeck.exe`):
```bash
pyinstaller --onefile --windowed --name EmoteDeck --icon assets/icon.ico --paths . --add-data "emote_spawner/ui:emote_spawner/ui" emote_spawner/__main__.py
```

macOS (`dist/EmoteDeck.app`; no `--onefile`, it does not suit .app bundles):
```bash
pyinstaller --windowed --name EmoteDeck --icon assets/icon.icns --paths . --add-data "emote_spawner/ui:emote_spawner/ui" emote_spawner/__main__.py
```

Redraw the icon (`assets/icon.png`, `.icns`, `.ico`) with `python scripts/make_icon.py`.
macOS caches app icons per path; if a rebuilt app still shows the old icon, run `killall Dock Finder`.

Build with the same Python environment that has the app's dependencies: activate `.venv`, run
`pip install -r requirements.txt pyinstaller` again after pulling changes, and check that PyInstaller's log says
`Python environment: …/.venv`. A missing module only shows up when the app starts. If the packaged app crashes at startup
it shows a dialog and writes `EmoteDeck-error.log` in your home folder.

The packaged app keeps its library in the OS app-data folder: `%APPDATA%\StreamLabsEmoteSpawner` (Windows),
`~/Library/Application Support/StreamLabsEmoteSpawner` (macOS).
If a packaged app opens no window, run it from a terminal to see the error, e.g.
`dist/EmoteDeck.app/Contents/MacOS/EmoteDeck`.
