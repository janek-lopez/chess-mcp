from chessmcp.board_text import (
    ALL_SQUARES,
    parse_square_label,
    parse_turn,
    placement_to_fen,
    render_board,
)


def test_parse_occupied_white():
    assert parse_square_label("white pawn, e2") == ("e2", "P")
    assert parse_square_label("white knight, g1") == ("g1", "N")
    assert parse_square_label("white king, e1") == ("e1", "K")


def test_parse_occupied_black():
    assert parse_square_label("black queen, d8") == ("d8", "q")
    assert parse_square_label("black rook, a8") == ("a8", "r")


def test_parse_empty_square():
    assert parse_square_label("e4") == ("e4", None)
    assert parse_square_label("  h7  ") == ("h7", None)


def test_parse_non_square():
    assert parse_square_label("Start") is None
    assert parse_square_label("document actions") is None
    assert parse_square_label("") is None


def test_all_squares_count():
    assert len(ALL_SQUARES) == 64
    assert "a1" in ALL_SQUARES and "h8" in ALL_SQUARES


def _startpos_placement():
    placement = {sq: None for sq in ALL_SQUARES}
    back = "RNBQKBNR"
    for i, file in enumerate("abcdefgh"):
        placement[f"{file}1"] = back[i]
        placement[f"{file}2"] = "P"
        placement[f"{file}7"] = "p"
        placement[f"{file}8"] = back[i].lower()
    return placement


def test_placement_to_fen_startpos():
    expected = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"
    assert placement_to_fen(_startpos_placement()) == expected


def test_placement_to_fen_kings_only():
    placement = {sq: None for sq in ALL_SQUARES}
    placement["e1"] = "K"
    placement["e8"] = "k"
    assert placement_to_fen(placement) == "4k3/8/8/8/8/8/8/4K3"


def test_parse_turn():
    assert parse_turn("Game 1 | A - B   (White to Move)") == "white"
    assert parse_turn("Game 1 | A - B   (Black to Move)") == "black"
    assert parse_turn("Game over") is None


def test_render_board_startpos():
    expected = (
        "8  r n b q k b n r\n"
        "7  p p p p p p p p\n"
        "6  . . . . . . . .\n"
        "5  . . . . . . . .\n"
        "4  . . . . . . . .\n"
        "3  . . . . . . . .\n"
        "2  P P P P P P P P\n"
        "1  R N B Q K B N R\n"
        "   a b c d e f g h"
    )
    assert render_board("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR") == expected


def test_render_board_kings_only():
    # Digits expand to empty '.' cells; every rank has 8 squares + the file footer.
    rendered = render_board("4k3/8/8/8/8/8/8/4K3")
    lines = rendered.splitlines()
    assert lines[0] == "8  . . . . k . . ."
    assert lines[7] == "1  . . . . K . . ."
    assert lines[8] == "   a b c d e f g h"
    assert all(len(line.split("  ")[1].split()) == 8 for line in lines[:8])
