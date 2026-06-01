"""Tests for the blocking turn-wait, the primitive that lets a client wait for
its turn without polling (and so without spending model inferences).

`_await_turn` only reads the python-chess board and calls ctrl.state(), so a
tiny stub controller stands in for the AX-backed one — no running app needed.
These drive the coroutine with asyncio.run, so no pytest-asyncio dependency.
"""

import asyncio

import chess

from chessmcp import server


class _StubCtrl:
    """Minimal stand-in for the surface the wait helper reads: turn(),
    is_game_over(), and state()."""

    def __init__(self, board: chess.Board | None = None):
        self.board = board or chess.Board()

    def turn(self) -> str:
        return "white" if self.board.turn == chess.WHITE else "black"

    def is_game_over(self) -> bool:
        return self.board.is_game_over()

    def state(self) -> dict:
        return {"turn": self.turn()}


def test_returns_immediately_when_already_your_turn():
    st = asyncio.run(server._await_turn(_StubCtrl(), "white", None, 5.0))
    assert st["your_turn"] is True
    assert st["timed_out"] is False


def test_times_out_when_turn_never_comes():
    # Start position is White to move; waiting for Black must time out.
    st = asyncio.run(server._await_turn(_StubCtrl(), "black", None, 0.5))
    assert st["your_turn"] is False
    assert st["timed_out"] is True


def test_color_is_validated():
    import pytest

    with pytest.raises(ValueError):
        asyncio.run(server._await_turn(_StubCtrl(), "green", None, 1.0))


def test_wakes_when_the_board_flips_mid_wait():
    ctrl = _StubCtrl()

    async def scenario():
        waiter = asyncio.create_task(server._await_turn(ctrl, "black", None, 5.0))
        await asyncio.sleep(0.5)
        ctrl.board.push(chess.Move.from_uci("e2e4"))  # now Black to move
        return await waiter

    st = asyncio.run(scenario())
    assert st["your_turn"] is True
    assert st["timed_out"] is False


def test_returns_on_game_over_even_if_not_your_turn():
    board = chess.Board()
    for uci in ("f2f3", "e7e5", "g2g4", "d8h4"):  # fool's mate, White is checkmated
        board.push(chess.Move.from_uci(uci))
    assert board.is_game_over()
    st = asyncio.run(server._await_turn(_StubCtrl(board), "white", None, 5.0))
    assert st["your_turn"] is False  # game over: it's nobody's move
    assert st["timed_out"] is False
