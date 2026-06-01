"""MCP server that lets LLMs play chess in the macOS Chess app.

Exposes a small set of tools backed by a single authoritative game. A client
plays a whole game in a loop: join_game() once, then repeat
{ wait_for_turn() -> move(...) } until is_game_over — NOT a single move.

    join_game()           START HERE: get randomly assigned white or black, plus
                          step-by-step instructions for the turn loop
    wait_for_turn()       BLOCK until it's your turn (or game over), then return
                          the position — waiting costs ZERO model inferences;
                          your color is remembered from join_game()
    move(move, ...)       play your move (UCI "e2e4" or SAN "Nf3"); validated
                          first. Pass `commentary` to have your reasoning spoken
                          aloud (with --narrate); wait_for_reply=True plays then
                          blocks until the opponent replies — one call per turn
    new_game()            start a fresh Human-vs-Human game in Chess.app
    get_state()           full position: FEN, ASCII, turn, legal moves, status
    legal_moves()         legal moves in the current position (UCI + SAN)
    resync_from_app()     rebuild internal state from the app (after manual moves)

With --narrate the server speaks each move's `commentary` with the Kokoro TTS
model, and a move waits for the previous line to finish — so the spoken
commentary stays in lock-step with the board.

The server speaks streamable HTTP only.  That's deliberate: one server process
holds the single authoritative game, and every client connects to it.  stdio
would spawn a separate server (and board) per client, so two clients could never
share a game — and each spawned process would need its own macOS Accessibility
grant.  Over HTTP you grant Accessibility to one long-running server and point
every client at it.

    # 1. Start the shared server once (keeps running):
    python -m chessmcp                  # serves http://127.0.0.1:8765/mcp

    # 2. Configure each client (Claude Code, Codex, …) to point at it:
    #    { "mcpServers": { "chess": { "url": "http://localhost:8765/mcp" } } }

No polling.  Each side plays a single-inference loop: call wait_for_turn(color)
(it blocks server-side until that side is to move and returns the position),
then move(...).  Or fold both into one call per turn with
move(<my move>, wait_for_reply=True), which plays and then blocks until the
opponent replies.  Either way the client burns no tokens idling between turns.

(A single client can play both sides by alternating personas — just connect one
client to the same server.)

Requires macOS Accessibility permission for the terminal running the server:
System Settings > Privacy & Security > Accessibility, then fully restart it.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
from typing import Any

from mcp.server.fastmcp import Context, FastMCP

from .controller import ChessController, DesyncError
from .macos_ax import ensure_ax_trusted
from .narrator import Narrator, compose_line

mcp = FastMCP("chess")

_controller: ChessController | None = None

# Set by main() when --narrate is passed; None means narration is off and every
# narration hook below is inert.
_narrator: Narrator | None = None

# Which color each connected client has been handed by join_game(), keyed by a
# stable per-client id (the MCP session). Idempotent: a client that calls
# join_game again gets the same color. Cleared by new_game().
_assignments: dict[str, str] = {}


def _client_key(ctx: Context | None) -> str:
    """A stable id for the calling client, so color assignment survives re-calls.

    Prefers the MCP session id from the HTTP request; falls back to the session
    object's identity, then a single anonymous key (single-client / tests).
    """
    try:
        rc = ctx.request_context if ctx is not None else None
    except Exception:
        rc = None
    if rc is not None:
        req = getattr(rc, "request", None)
        if req is not None:
            sid = req.headers.get("mcp-session-id")
            if sid:
                return sid
        sess = getattr(rc, "session", None)
        if sess is not None:
            return f"session-{id(sess)}"
    return "anonymous"


def _pick_color(taken: set[str]) -> str | None:
    """Pick a color for a joining player: random when the board's empty, otherwise
    the remaining one. Returns None when both colors are already taken."""
    if len(taken) >= 2:
        return None
    if not taken:
        return random.choice(["white", "black"])
    return "white" if "black" in taken else "black"


def _how_to_play(color: str) -> str:
    """The loop a client must run, spelled out so it doesn't stop after one move."""
    setup = ("If no game is underway yet, call new_game() to reset the board, then "
             "make the first move.\n" if color == "white" else "")
    return (
        f"You are playing {color}. This is a full turn-based game played ONLY through "
        f"these tools — keep going until the game ends, do not stop after one move.\n"
        f"{setup}"
        f"Loop:\n"
        f"  1. wait_for_turn()  -> blocks until it's your move, returns the position "
        f"(no args needed; your color is remembered).\n"
        f"  2. pick a move from state['legal_moves'].\n"
        f"  3. move(<your move>, commentary='ONE short, casual, spoken sentence on your plan "
        f"— plain language, no jargon or notation, and don't restate the move').\n"
        f"  4. go back to step 1.\n"
        f"The game is over only when state['is_game_over'] is true (then state['result'] "
        f"is set). Shortcut: move(<move>, wait_for_reply=True) plays AND waits for the "
        f"opponent in one call, so you can just keep calling move(..., wait_for_reply=True)."
    )

# How often the blocking turn-wait re-checks the board, and how often it emits a
# keepalive progress notification so a long wait doesn't trip a client's
# per-request timeout. Polling here is server-side and free — it costs the
# caller no model inferences, which is the whole point of waiting instead of
# making the client poll get_state() in a loop.
_WAIT_POLL_SECONDS = 0.4
_WAIT_KEEPALIVE_SECONDS = 5.0

_PERMISSION_HINT = (
    "Accessibility permission not granted. Open System Settings > Privacy & "
    "Security > Accessibility, enable the app running this MCP server (Claude "
    "Desktop, MCP Inspector, or your terminal), then fully restart it."
)


def _get_controller() -> ChessController:
    global _controller
    if not ensure_ax_trusted(prompt=False):
        raise RuntimeError(_PERMISSION_HINT)
    if _controller is not None:
        if _controller.app.is_alive():
            return _controller
        _controller = None
        raise RuntimeError(
            "Chess.app disconnected; any game in progress was lost. "
            "Call new_game() to start fresh."
        )
    _controller = ChessController.connect()
    return _controller


async def _await_turn(
    ctrl: ChessController, color: str, ctx: Context | None, timeout_seconds: float
) -> dict[str, Any]:
    """Block until it's `color`'s turn (or the game ends), then return state().

    Polls the controller's referee turn — which advances on every move played
    through this server — so it tracks both sides without touching the app while
    waiting. This is an ``async`` coroutine using ``asyncio.sleep`` on purpose:
    this SDK runs sync tools directly on the event loop, so a blocking sleep here
    would freeze the whole server (and the opponent's calls with it).
    """
    want = color.strip().lower()
    if want not in ("white", "black"):
        raise ValueError(f"color must be 'white' or 'black', got {color!r}")

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, timeout_seconds)
    last_keepalive = loop.time()

    while True:
        current = ctrl.turn()
        game_over = ctrl.is_game_over()
        if game_over or current == want:
            state = ctrl.state()
            state["your_turn"] = (not game_over) and current == want
            state["timed_out"] = False
            return state

        now = loop.time()
        if now >= deadline:
            state = ctrl.state()
            state["your_turn"] = False
            state["timed_out"] = True
            return state

        # Best-effort keepalive: a progress notification resets the per-request
        # timeout on clients that honor it. No-op if the client didn't ask for
        # progress, so it's always safe to call.
        if ctx is not None and now - last_keepalive >= _WAIT_KEEPALIVE_SECONDS:
            last_keepalive = now
            try:
                await ctx.report_progress(progress=0.0, message=f"waiting for {want} to move")
            except Exception:
                pass

        await asyncio.sleep(_WAIT_POLL_SECONDS)


@mcp.tool()
def join_game(ctx: Context | None = None) -> dict[str, Any]:
    """START HERE. Take a seat at the board and get told which color you play.

    Call this once at the very beginning. The server randomly assigns you white
    or black (and gives the other color to your opponent). Calling again just
    returns the same color, so it's safe to retry.

    Returns {"ok": True, "color": "white"|"black", "instructions": <how to play
    the whole game>, "state": <current position>}. READ the `instructions` — they
    describe the turn loop you must follow until the game ends. If both colors are
    already taken you get {"ok": False} and can only watch via get_state().
    """
    key = _client_key(ctx)
    color = _assignments.get(key)
    if color is None:
        color = _pick_color(set(_assignments.values()))
        if color is None:
            return {
                "ok": False,
                "color": None,
                "message": "Both colors are already taken — you can watch with get_state().",
            }
        _assignments[key] = color
    return {
        "ok": True,
        "color": color,
        "instructions": _how_to_play(color),
        "state": _get_controller().state(),
    }


@mcp.tool()
def new_game() -> dict[str, Any]:
    """Start a fresh game in the macOS Chess app in Human-vs-Human mode.

    Human-vs-Human is required so the app never auto-moves a side — both sides
    are driven by callers of `move`. Resets the internal board to the start
    position, clears color assignments (players should call join_game again), and
    returns the opening state.

    Refused while a game is already in progress — call only before the first
    move or after the current game has ended.
    """
    ctrl = _get_controller()
    state = ctrl.state()
    if state["halfmove_count"] > 0 and not state["is_game_over"]:
        raise RuntimeError(
            f"A game is already in progress (move {state['move_number']}, "
            f"{state['halfmove_count']} half-moves played). "
            "Wait until the game is over, or ask the human operator to reset."
        )
    _assignments.clear()
    fresh = ctrl.new_game()
    if _narrator is not None:
        # The first move's drain ensures this intro finishes before a piece moves.
        _narrator.speak("New game. White to move.")
    return fresh


@mcp.tool()
def get_state() -> dict[str, Any]:
    """Return the full current position.

    Key fields: fen, turn ("white"/"black"), ascii (coordinate-labeled board
    diagram), is_game_over, result ("1-0"/"0-1"/"1/2-1/2"/None), last_move (UCI),
    san_history, and legal_moves (SAN list). See `ChessController.state()` for the
    complete set (move counts, draw claims).
    """
    return _get_controller().state()


@mcp.tool()
def legal_moves() -> list[dict[str, Any]]:
    """List every legal move in the current position as {uci, san} pairs."""
    return _get_controller().legal_moves()


@mcp.tool()
async def wait_for_turn(
    color: str = "", timeout_seconds: float = 120.0, ctx: Context | None = None
) -> dict[str, Any]:
    """Wait for your turn: blocks until it's your move (or the game ends), then returns the position.

    This is step 1 of the play loop — call it, then `move`, then call it again,
    until the game is over. It stays open on the server while the opponent thinks
    and returns the instant it's your turn, so waiting costs you NO tokens (don't
    poll get_state() in a loop instead).

    `color` defaults to the color join_game() gave you, so usually call it with no
    arguments. Pass "white"/"black" only if you didn't join. The returned state
    adds `your_turn` (True if it's now your move) and `timed_out` (True if
    `timeout_seconds` elapsed first — just call wait_for_turn again to keep
    waiting; the game is NOT over unless `is_game_over` is true).
    """
    color = (color or _assignments.get(_client_key(ctx)) or "").strip()
    if not color:
        raise ValueError(
            "no color given and you haven't joined — call join_game() first, "
            "or pass color='white'/'black'."
        )
    return await _await_turn(_get_controller(), color, ctx, timeout_seconds)


@mcp.tool()
async def move(
    move: str,
    commentary: str = "",
    wait_for_reply: bool = False,
    timeout_seconds: float = 120.0,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Play ONE of your moves, then keep the game going — this is step 3 of the loop.

    `move` accepts UCI ("e2e4", "e7e8q" to promote) or SAN ("Nf3", "exd5",
    "O-O"). It is validated first; illegal/unparseable moves are rejected with the
    legal-move list. On success the piece moves on the real board.

    `commentary` (STRONGLY encouraged): a brief, spoken-aloud note on your plan —
    ONE short, plain, casual sentence in first person. Keep it light on
    technicalities and DON'T restate the move (it's announced for you in plain
    English already); just the idea. Good: "Trading pieces to keep it simple while
    I'm ahead." / "Getting my king safe before I push." Avoid jargon and chess
    notation. Spoken by the game's narrator under --narrate (the board waits for
    the previous line to finish, so narration never lags).

    IMPORTANT — this is a full game, not a single move. After moving it becomes the
    opponent's turn, so do ONE of these and repeat until state['is_game_over'] is
    true:
      • pass `wait_for_reply=True` here — plays your move AND blocks until the
        opponent replies, returning the position for your next move (best: one call
        per turn), OR
      • call wait_for_turn() to wait for your next move.
    Do not stop or disconnect after a single move.

    Returns {"ok": True, "state": {...}} or
    {"ok": False, "error": str, "legal_moves": [...]} on a rejected move.
    """
    controller = _get_controller()
    # If this client joined, gently stop it from moving out of turn (a common
    # confusion) with a clear hint instead of an illegal-move error.
    my_color = _assignments.get(_client_key(ctx))
    if my_color is not None and not controller.is_game_over() and controller.turn() != my_color:
        return {
            "ok": False,
            "error": (f"It's not your turn — you are {my_color} and it's "
                      f"{controller.turn()} to move. Call wait_for_turn() and move "
                      f"when it returns."),
            "your_color": my_color,
            "turn": controller.turn(),
        }
    # Sync gate: don't move the pieces until the prior narration has finished,
    # so a fast player can't outrun the voice.
    if _narrator is not None:
        await _narrator.drain()
    try:
        state = controller.push_move(move)
    except ValueError as exc:
        return {
            "ok": False,
            "error": str(exc),
            "legal_moves": [m["san"] for m in controller.legal_moves()],
        }
    except DesyncError as exc:
        return {"ok": False, "error": f"desync: {exc}", "state": controller.state()}

    if _narrator is not None:
        _narrator.speak(compose_line(state, commentary))
        if state["is_game_over"]:
            await _narrator.drain()  # let the final flourish finish before returning

    if wait_for_reply and not state["is_game_over"]:
        # We just moved, so it's the opponent's turn; wait until it swings back.
        mover = "white" if state["turn"] == "black" else "black"
        state = await _await_turn(controller, mover, ctx, timeout_seconds)
    return {"ok": True, "state": state}


@mcp.tool()
def resync_from_app() -> dict[str, Any]:
    """Manual recovery hatch: rebuild internal state from the app's board.

    Not part of normal play — every `move` already validates against the referee
    and re-reads the app to confirm, so the board can't silently drift. Use this
    only if pieces were moved directly in the Chess app GUI, or to recover after
    a desync error. LOSSY: recovers piece positions and side to move, but not
    castling rights, the en-passant target, or move history. Prefer `new_game`
    for a clean start.
    """
    return _get_controller().resync_from_app()


def main() -> None:
    """Console-script / module entry point.

    Serves a single shared game over streamable HTTP — the only transport that
    works here. stdio would spawn a separate server process (and board) per
    client, so two clients could never share a game; HTTP lets you grant
    Accessibility to one long-running server and point every client at it.
    """
    ap = argparse.ArgumentParser(description="chess-mcp server (streamable HTTP)")
    ap.add_argument("--host", default="127.0.0.1", help="bind host (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8765, help="bind port (default 8765)")
    ap.add_argument("--narrate", action="store_true",
                    help="speak each move's commentary aloud with Kokoro TTS")
    ap.add_argument("--voice", default="am_michael", help="Kokoro voice (default am_michael)")
    ap.add_argument("--speed", type=float, default=1.0, help="narration speed (default 1.0)")
    ap.add_argument("--tts-model", help="path to a Kokoro .onnx model (default: auto-download)")
    ap.add_argument("--tts-voices", help="path to the voices .bin file (default: auto-download)")
    ap.add_argument("--tts-cache", default=None,
                    help="dir for auto-downloaded model files (default ~/.cache/chess-mcp)")
    args = ap.parse_args()

    if args.narrate:
        global _narrator
        try:
            kwargs = {"voice": args.voice, "speed": args.speed,
                      "model_path": args.tts_model, "voices_path": args.tts_voices}
            if args.tts_cache:
                kwargs["cache_dir"] = args.tts_cache
            _narrator = Narrator.create(**kwargs)
            print(f"[chess-mcp] narration ON (voice={args.voice})", flush=True)
        except Exception as exc:
            print(f"[chess-mcp] narration disabled: {exc}", file=sys.stderr)

    mcp.settings.host = args.host
    mcp.settings.port = args.port
    print(f"[chess-mcp] HTTP server on http://{args.host}:{args.port}/mcp", flush=True)
    print("[chess-mcp] Configure each client with:", flush=True)
    print(f'[chess-mcp]   {{ "url": "http://{args.host}:{args.port}/mcp" }}', flush=True)
    mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
