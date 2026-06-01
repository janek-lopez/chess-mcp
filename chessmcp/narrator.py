"""Spoken narration of the game with the Kokoro-82M ONNX TTS model.

Two halves:

* ``compose_line`` — a PURE function that turns a post-move game state plus the
  player's commentary into the sentence the narrator should speak. No TTS, no
  I/O, so it is unit-tested without any model or audio device.
* ``Narrator`` — wraps the Kokoro model and an async, serial playback queue.
  Each ``speak`` synthesises one line and plays it through ``afplay``; ``drain``
  blocks until everything queued so far has finished. ``server.move`` drains
  *before* it pushes a move, so the board never outruns the voice.

``kokoro_onnx`` and ``soundfile`` are imported lazily inside ``Narrator`` so this
module (and ``compose_line``) import fine without the ``tts`` extra installed.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
import urllib.request

# The optimized Kokoro model + voices, from the kokoro-onnx GitHub release.
# These are the loader-compatible files (int8 ≈ 88 MB), auto-fetched on first run.
_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
_MODEL_FILE = "kokoro-v1.0.int8.onnx"
_VOICES_FILE = "voices-v1.0.bin"
_DEFAULT_CACHE = os.path.expanduser("~/.cache/chess-mcp")


# ---------- pure text composition (no TTS, unit-tested) ----------

_RESULT_LINES = {
    "1-0": "Checkmate — white wins.",
    "0-1": "Checkmate — black wins.",
    "1/2-1/2": "It's a draw.",
}

_PIECE_NAMES = {"K": "king", "Q": "queen", "R": "rook", "B": "bishop", "N": "knight"}
_RANK_WORDS = {"1": "one", "2": "two", "3": "three", "4": "four",
               "5": "five", "6": "six", "7": "seven", "8": "eight"}
# piece? disambiguation? capture? destination promotion?
_SAN_RE = re.compile(r"([KQRBN])?([a-h]?[1-8]?)(x)?([a-h][1-8])(?:=([QRBN]))?$")


def _say_square(square: str) -> str:
    """'e4' -> 'e four' (file letter kept, rank spelled out so TTS reads it right)."""
    return f"{square[0]} {_RANK_WORDS[square[1]]}"


def speak_move(san: str) -> str:
    """Turn a SAN move into plain English for the narrator to announce.

    >>> speak_move("Nxe7")
    'knight takes e seven'
    >>> speak_move("e4")
    'pawn to e four'
    >>> speak_move("O-O")
    'castles kingside'
    >>> speak_move("exd8=Q+")
    'pawn takes d eight and promotes to queen'
    """
    move = san.strip().rstrip("+#!?")
    if move in ("O-O", "0-0"):
        return "castles kingside"
    if move in ("O-O-O", "0-0-0"):
        return "castles queenside"

    m = _SAN_RE.match(move)
    if not m:
        return san  # unrecognized — better to say the raw token than nothing
    piece, _disambig, capture, dest, promotion = m.groups()

    name = _PIECE_NAMES[piece] if piece else "pawn"
    verb = "takes" if capture else "to"
    phrase = f"{name} {verb} {_say_square(dest)}"
    if promotion:
        phrase += f" and promotes to {_PIECE_NAMES[promotion]}"
    return phrase


def compose_line(state: dict, commentary: str = "") -> str:
    """Build the sentence the narrator speaks for the move that produced `state`.

    `state` is a ChessController.state() dict (already advanced past the move).
    The mover is the side whose turn it now *isn't*; the move just played is the
    last entry of `san_history`. Appends the player's `commentary`, then a short
    flourish for check / game-over.

    >>> compose_line({"turn": "black", "san_history": ["e4"],
    ...               "in_check": False, "is_game_over": False}, "Center grab.")
    'White pawn to e four. Center grab.'
    >>> compose_line({"turn": "white", "san_history": ["Qxf7#"],
    ...               "in_check": True, "is_game_over": True,
    ...               "result": "1-0", "termination": "CHECKMATE"}, "")
    'Black queen takes f seven. Checkmate — white wins.'
    """
    history = state.get("san_history") or []
    mover = "Black" if state.get("turn") == "white" else "White"

    parts: list[str] = []
    if history:
        parts.append(f"{mover} {speak_move(history[-1])}.")
    commentary = (commentary or "").strip()
    if commentary:
        parts.append(commentary)

    if state.get("is_game_over"):
        result = state.get("result")
        if result in _RESULT_LINES:
            parts.append(_RESULT_LINES[result])
        else:
            term = (state.get("termination") or "draw").replace("_", " ").lower()
            parts.append(f"The game is over by {term}.")
    elif state.get("in_check"):
        parts.append("Check.")

    return " ".join(parts).strip()


# ---------- model file resolution ----------

def _ensure_file(url: str, dest: str) -> str:
    """Download `url` to `dest` if not already present; return `dest`."""
    if os.path.exists(dest):
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    print(f"[chess-mcp] downloading {os.path.basename(dest)} (one-time)...",
          file=sys.stderr, flush=True)
    tmp = dest + ".part"
    urllib.request.urlretrieve(url, tmp)
    os.replace(tmp, dest)
    return dest


def _resolve_models(model_path: str | None, voices_path: str | None,
                    cache_dir: str) -> tuple[str, str]:
    """Return (model_path, voices_path), downloading the defaults if needed."""
    model = model_path or _ensure_file(f"{_RELEASE}/{_MODEL_FILE}",
                                       os.path.join(cache_dir, _MODEL_FILE))
    voices = voices_path or _ensure_file(f"{_RELEASE}/{_VOICES_FILE}",
                                         os.path.join(cache_dir, _VOICES_FILE))
    return model, voices


# ---------- async TTS playback queue ----------

class Narrator:
    """Serial, async narrator: synthesises and speaks one line at a time.

    Playback is chained through ``self._tail`` so lines are spoken strictly in
    order; ``drain`` awaits the tail. Synthesis (ONNX) runs in a worker thread
    and playback shells out to ``afplay`` as an async subprocess, so neither
    blocks the event loop (or the opponent's in-flight tool calls).
    """

    def __init__(self, kokoro, voice: str, speed: float):
        self._kokoro = kokoro
        self._voice = voice
        self._speed = speed
        self._tail: asyncio.Future | None = None

    @classmethod
    def create(cls, *, voice: str = "am_michael", speed: float = 1.0,
               model_path: str | None = None, voices_path: str | None = None,
               cache_dir: str = _DEFAULT_CACHE) -> "Narrator":
        """Resolve model files and load Kokoro. Raises if the `tts` extra is missing."""
        try:
            from kokoro_onnx import Kokoro
        except ImportError as exc:  # pragma: no cover - depends on optional extra
            raise RuntimeError(
                "narration needs the 'tts' extra: pip install -e '.[tts]'"
            ) from exc
        model, voices = _resolve_models(model_path, voices_path, cache_dir)
        return cls(Kokoro(model, voices), voice, speed)

    def speak(self, text: str) -> None:
        """Queue `text` to be spoken after everything already queued."""
        text = (text or "").strip()
        if not text:
            return
        prev = self._tail

        async def run() -> None:
            if prev is not None:
                try:
                    await prev
                except Exception:
                    pass
            try:
                await self._synth_and_play(text)
            except Exception as exc:  # narration is best-effort; never break the game
                print(f"[chess-mcp] narration failed: {exc}", file=sys.stderr)

        self._tail = asyncio.ensure_future(run())

    async def drain(self) -> None:
        """Block until all queued narration has finished playing."""
        if self._tail is not None:
            try:
                await self._tail
            except Exception:
                pass

    async def _synth_and_play(self, text: str) -> None:
        import soundfile as sf

        samples, sample_rate = await asyncio.to_thread(
            self._kokoro.create, text, self._voice, self._speed, "en-us"
        )
        fd, path = tempfile.mkstemp(suffix=".wav", prefix="chessmcp-")
        os.close(fd)
        try:
            await asyncio.to_thread(sf.write, path, samples, sample_rate)
            proc = await asyncio.create_subprocess_exec("afplay", path)
            await proc.wait()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
