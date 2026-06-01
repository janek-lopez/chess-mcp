"""ChessController — rules authority bridged to the live Chess.app board.

The controller keeps an authoritative ``python-chess`` board (perfect legality,
SAN/UCI, check/checkmate/stalemate) and mirrors every accepted move into the
macOS Chess app. After each move it re-reads the app's board and checks the
piece placement still matches, so a desync is reported instead of silently
ignored.

The app is the *display and physical board*; python-chess is the *referee*.
A move an LLM proposes is validated against the referee first, so illegal moves
never reach the app.
"""

from __future__ import annotations

import time

import chess

from .appboard import ChessApp, ChessAppError
from .board_text import render_board


class DesyncError(RuntimeError):
    """The app's board no longer matches the controller's internal board."""


class ChessController:
    def __init__(self, app: ChessApp, board: chess.Board | None = None):
        self.app = app
        self.board = board or chess.Board()
        self._san_cache: list[str] = self._build_san_cache()

    def _build_san_cache(self) -> list[str]:
        replay = chess.Board()
        sans = []
        for mv in self.board.move_stack:
            sans.append(replay.san(mv))
            replay.push(mv)
        return sans

    @classmethod
    def connect(cls, *, launch: bool = True) -> "ChessController":
        return cls(ChessApp.connect(launch=launch))

    # ---------- lifecycle ----------

    def new_game(self) -> dict:
        """Start a fresh Human-vs-Human game in the app and reset the referee."""
        self.app.new_game("Human vs Human")
        self.board.reset()
        self._san_cache = []
        self._verify_sync()
        return self.state()

    def resync_from_app(self) -> dict:
        """Rebuild the internal board from the app's current placement (lossy).

        Recovers piece positions and side-to-move, but cannot recover castling
        rights, en-passant target, or move history. Use only after moves were
        made directly in the app, outside this controller.
        """
        placement = self.app.board_placement_fen()
        turn = self.app.turn()
        if turn is None:
            raise ChessAppError(
                "cannot determine side to move from the window title; "
                "the game may be over or the app is not showing an active game"
            )
        self.board = chess.Board(f"{placement} {'w' if turn == 'white' else 'b'} - - 0 1")
        self._san_cache = []
        return self.state()

    # ---------- queries ----------

    def turn(self) -> str:
        """Side to move per the referee board ("white"/"black").

        This is the *referee's* turn, not the app's — `ChessApp.turn()` reads it
        from the Chess.app window title. Cheap (no AX), so callers can poll it.
        """
        return "white" if self.board.turn == chess.WHITE else "black"

    def is_game_over(self) -> bool:
        """True if the referee board is checkmate/stalemate/draw (no AX). """
        return self.board.is_game_over()

    def legal_moves(self) -> list[dict]:
        out = []
        for mv in self.board.legal_moves:
            out.append({"uci": mv.uci(), "san": self.board.san(mv)})
        return out

    def state(self) -> dict:
        b = self.board
        outcome = b.outcome()
        last = b.move_stack[-1].uci() if b.move_stack else None
        return {
            "fen": b.fen(),
            "turn": "white" if b.turn == chess.WHITE else "black",
            "ascii": render_board(b.board_fen()),
            "move_number": b.fullmove_number,
            "halfmove_count": len(b.move_stack),
            "in_check": b.is_check(),
            "is_game_over": outcome is not None,
            "result": outcome.result() if outcome else None,
            "termination": outcome.termination.name if outcome else None,
            "can_claim_draw": b.can_claim_draw(),
            "last_move": last,
            "san_history": self._san_history(),
            "legal_moves": [m["san"] for m in self.legal_moves()],
        }

    def _san_history(self) -> list[str]:
        return list(self._san_cache)

    # ---------- moving ----------

    def push_move(self, move_str: str) -> dict:
        """Validate `move_str` (UCI or SAN), play it in the app, advance the board.

        Returns the new game state. Raises ValueError for an illegal/unparseable
        move (with the legal-move list attached) and DesyncError if the app's
        board diverged afterwards.
        """
        move = self._parse(move_str)
        if move not in self.board.legal_moves:
            raise ValueError(
                f"illegal move {move_str!r} in this position; "
                f"legal: {[m['san'] for m in self.legal_moves()]}"
            )
        from_sq = chess.square_name(move.from_square)
        to_sq = chess.square_name(move.to_square)
        promo = chess.piece_symbol(move.promotion) if move.promotion else None
        san = self.board.san(move)

        self.app.play_move(from_sq, to_sq, promotion=promo)
        self.board.push(move)
        self._san_cache.append(san)
        self._verify_sync()
        return self.state()

    def _parse(self, move_str: str) -> chess.Move:
        s = move_str.strip()
        # Try UCI first (e2e4, e7e8q), then SAN (Nf3, exd5, O-O).
        try:
            return self.board.parse_uci(s)
        except ValueError:
            pass
        try:
            return self.board.parse_san(s)
        except ValueError as exc:
            raise ValueError(
                f"could not parse move {move_str!r} as UCI or SAN: {exc}"
            ) from exc

    def _verify_sync(self, *, retries: int = 5, delay: float = 0.3) -> None:
        """Confirm the app's piece placement matches the internal board."""
        expected = self.board.board_fen()
        for _ in range(retries):
            actual = self.app.board_placement_fen()
            if actual == expected:
                return
            time.sleep(delay)
        raise DesyncError(
            f"app board diverged from referee.\n  expected: {expected}\n  app:      {actual}"
        )
