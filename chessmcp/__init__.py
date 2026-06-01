"""chess-mcp — play chess in the macOS Chess app from an MCP client.

Public surface:
    ChessApp           drive Chess.app's board over the Accessibility API
    ChessController    python-chess rules authority mirrored onto the app

Architecture (dependencies point strictly downward; read bottom-up):

    server.py       FastMCP transport: the MCP tools, lifecycle, async turn-wait
        │              (narrator.py — optional Kokoro TTS narration, sits beside it)
        │
    controller.py   ChessController: python-chess referee, mirrored onto the app
        │
    appboard.py     ChessApp: read the 64 squares, press moves, New Game sheet
        │
    macos_ax.py     the only OS-touching code: AX wrappers + AppSession
        │
    board_text.py   pure parsers (labels/FEN/turn) — no I/O, the unit-tested leaf

New here? Start at the pure leaf `board_text.py`, then `macos_ax.py`, then work
up through `appboard.py` → `controller.py` → `server.py`.
"""

from .appboard import ChessApp, ChessAppError
from .controller import ChessController, DesyncError

__all__ = ["ChessApp", "ChessAppError", "ChessController", "DesyncError"]
