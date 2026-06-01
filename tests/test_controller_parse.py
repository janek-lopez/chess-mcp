"""Move parsing / legality tests that don't need a running app.

ChessController._parse and .legal_moves only touch the python-chess board, so we
construct the controller with a stand-in app (None) and exercise the referee.
"""

import chess
import pytest

from chessmcp.controller import ChessController


def _ctrl():
    return ChessController(app=None, board=chess.Board())


def test_parse_uci():
    assert _ctrl()._parse("e2e4") == chess.Move.from_uci("e2e4")


def test_parse_san():
    assert _ctrl()._parse("Nf3") == chess.Move.from_uci("g1f3")


def test_parse_promotion_uci():
    c = ChessController(app=None, board=chess.Board("8/P7/8/8/8/8/8/k6K w - - 0 1"))
    assert c._parse("a7a8q") == chess.Move.from_uci("a7a8q")


def test_parse_rejects_garbage():
    with pytest.raises(ValueError):
        _ctrl()._parse("not-a-move")


def test_legal_moves_startpos_count():
    # 20 legal moves from the initial position.
    assert len(_ctrl().legal_moves()) == 20


def test_legal_moves_have_uci_and_san():
    move = _ctrl().legal_moves()[0]
    assert set(move) == {"uci", "san"}
