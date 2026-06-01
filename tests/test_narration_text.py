"""Tests for the spoken-line composition (the pure half of narration).

`compose_line` only formats strings from a game-state dict, so these run with no
TTS model, no audio device, and no Chess.app — importing chessmcp.narrator does
not pull in kokoro_onnx (it's imported lazily inside the Narrator class).
"""

from chessmcp.narrator import compose_line, speak_move


def _state(**over):
    base = {"turn": "black", "san_history": ["e4"],
            "in_check": False, "is_game_over": False}
    base.update(over)
    return base


# ---------- speak_move: SAN -> plain English ----------

def test_speak_pawn_move():
    assert speak_move("e4") == "pawn to e four"


def test_speak_piece_move():
    assert speak_move("Nf3") == "knight to f three"


def test_speak_capture():
    assert speak_move("Nxe5") == "knight takes e five"


def test_speak_pawn_capture():
    assert speak_move("exd5") == "pawn takes d five"


def test_speak_castling():
    assert speak_move("O-O") == "castles kingside"
    assert speak_move("O-O-O") == "castles queenside"


def test_speak_promotion():
    assert speak_move("e8=Q") == "pawn to e eight and promotes to queen"
    assert speak_move("exd8=Q") == "pawn takes d eight and promotes to queen"


def test_speak_disambiguation_is_ignored():
    assert speak_move("Nbd7") == "knight to d seven"


def test_speak_strips_check_and_mate_markers():
    assert speak_move("Qh5+") == "queen to h five"   # no "plus"
    assert speak_move("Qxf7#") == "queen takes f seven"
    assert "plus" not in speak_move("Qh5+") and "+" not in speak_move("Qh5+")


# ---------- compose_line: announcement + commentary ----------

def test_plain_move_white_just_moved():
    # turn is now black, so white played the last move.
    assert compose_line(_state(), "") == "White pawn to e four."


def test_move_with_commentary():
    line = compose_line(_state(), "I grab the center early.")
    assert line == "White pawn to e four. I grab the center early."


def test_commentary_is_stripped():
    assert compose_line(_state(), "  spaced  ") == "White pawn to e four. spaced"


def test_black_to_have_moved():
    s = _state(turn="white", san_history=["e4", "c5"])
    assert compose_line(s, "Sicilian.") == "Black pawn to c five. Sicilian."


def test_check_flourish():
    s = _state(san_history=["Qh5"], in_check=True)
    assert compose_line(s, "Threatening mate.").endswith("Check.")
    assert "queen to h five" in compose_line(s, "")


def test_checkmate_result_overrides_check():
    s = _state(turn="white", san_history=["Qxf7#"], in_check=True,
               is_game_over=True, result="1-0", termination="CHECKMATE")
    line = compose_line(s, "")
    assert line == "Black queen takes f seven. Checkmate — white wins."
    assert "Check." not in line  # the result line replaces the bare "Check."


def test_draw_result():
    s = _state(turn="white", san_history=["Kf1"], is_game_over=True,
               result="1/2-1/2", termination="STALEMATE")
    line = compose_line(s, "")
    assert line.startswith("Black king to f one.")  # white to move now, so black moved
    assert line.endswith("It's a draw.")


def test_empty_history_just_commentary_or_blank():
    assert compose_line(_state(san_history=[]), "") == ""
    assert compose_line(_state(san_history=[]), "Hello.") == "Hello."
