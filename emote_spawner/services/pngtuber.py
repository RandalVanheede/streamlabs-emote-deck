"""PNGtuber: reads the microphone level, so the avatar page can show its talking frame while you speak."""

import math
from array import array

FLOOR_DB = -60  # level 0; 0 dBFS is level 100


def level_of(samples: bytes) -> float:
    """Loudness of a block of 16-bit mono samples, 0 (silence, or below -60 dBFS) to 100 (full scale)."""
    pcm = array("h", samples)
    if not pcm:
        return 0.0
    rms = math.sqrt(sum(s * s for s in pcm) / len(pcm)) / 32768
    if rms <= 0:
        return 0.0
    return max(0.0, min(100.0, (20 * math.log10(rms) - FLOOR_DB) * 100 / -FLOOR_DB))


def input_devices() -> list[str]:
    """Names of the microphones, once each (Windows lists every mic per sound API; only the default API's are kept)."""
    try:
        import sounddevice as sd
        api = sd.default.hostapi
        return sorted({d["name"] for d in sd.query_devices() if d["max_input_channels"] > 0 and d["hostapi"] == api})
    except Exception:  # PortAudio missing (Linux without libportaudio2) or no audio system
        return []


class Mic:
    """One input stream; `level` is the loudness of the latest block (set from PortAudio's thread)."""

    def __init__(self):
        self.level = 0.0
        self.status = "off"
        self._stream = None

    def start(self, device: str):
        """Listen to the named microphone ("" = the system default). Blocks briefly while the device opens."""
        self.stop()
        try:
            import sounddevice as sd
            index = None
            if device:  # by index: Windows lists the same name once per sound API, and sounddevice refuses an ambiguous name
                api = sd.default.hostapi
                index = next((i for i, d in enumerate(sd.query_devices())
                              if d["name"] == device and d["hostapi"] == api and d["max_input_channels"] > 0), None)
                if index is None:
                    raise ValueError(f"{device} is not connected")
            self._stream = sd.RawInputStream(device=index, channels=1, dtype="int16", blocksize=1024,
                                             callback=lambda data, frames, t, status: setattr(self, "level", level_of(bytes(data))))
            self._stream.start()
            self.status = f"Listening to {device or 'the default microphone'}."
        except Exception as e:  # PortAudio missing, device unplugged, or blocked by the OS
            self._stream = None
            self.status = f"Microphone not available: {e}"

    def stop(self):
        if self._stream is not None:
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self.level = 0.0
        self.status = "off"
