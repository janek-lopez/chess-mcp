"""Pure parsing helpers for the macOS Chess.app accessibility labels.

No AX / IPC dependency, so these are unit-tested without a running app. The
Chess app labels every square button either as ``"white pawn, e2"`` (occupied)
or just ``"e2"`` (empty); the trailing ``[a-h][1-8]`` token is the square id.
"""

from __future__ import annotations

import re

# "white pawn, e2"  ->  colour, piece, square     |     "e2" -> square only
_SQUARE_RE = re.compile(r"(?:(white|black)\s+(king|queen|rook|bishop|knight|pawn),\s*)?([a-h][1-8])$")

_PIECE_LETTER = {
    "king": "k", "queen": "q", "rook": "r",
    "bishop": "b", "knight": "n", "pawn": "p",
}

ALL_SQUARES = [f"{file}{rank}" for rank in range(1, 9) for file in "abcdefgh"]


def parse_square_label(label: str) -> tuple[str, str | None] | None:
    """Parse a Chess.app square button label.

    Returns ``(square, symbol)`` where ``symbol`` is a FEN piece letter
    (uppercase = white, lowercase = black) or ``None`` for an empty square.
    Returns ``None`` if the label is not a board square at all.

    >>> parse_square_label("white pawn, e2")
    ('e2', 'P')
    >>> parse_square_label("black knight, g8")
    ('g8', 'n')
    >>> parse_square_label("e4")
    ('e4', None)
    >>> parse_square_label("Start") is None
    True
    """
    m = _SQUARE_RE.fullmatch(label.strip())
    if not m:
        return None
    colour, piece, square = m.groups()
    if piece is None:
        return square, None
    letter = _PIECE_LETTER[piece]
    return square, (letter.upper() if colour == "white" else letter)


def placement_to_fen(placement: dict[str, str | None]) -> str:
    """Build the piece-placement field of a FEN from a {square: symbol} map.

    `placement` must cover all 64 squares (missing squares are treated empty).

    >>> empty = {sq: None for sq in ALL_SQUARES}
    >>> empty["e1"] = "K"; empty["e8"] = "k"
    >>> placement_to_fen(empty)
    '4k3/8/8/8/8/8/8/4K3'
    """
    ranks = []
    for rank in range(8, 0, -1):
        run = 0
        cells = []
        for file in "abcdefgh":
            sym = placement.get(f"{file}{rank}")
            if sym is None:
                run += 1
            else:
                if run:
                    cells.append(str(run))
                    run = 0
                cells.append(sym)
        if run:
            cells.append(str(run))
        ranks.append("".join(cells))
    return "/".join(ranks)


def render_board(placement_fen: str) -> str:
    """Render a placement-only FEN as a coordinate-labeled ASCII board.

    `placement_fen` is the first FEN field (ranks 8→1, '/'-separated), e.g.
    ``chess.Board().board_fen()``. Uppercase = white, lowercase = black, '.' =
    empty. Rank numbers run down the left edge and file letters along the bottom
    so a reader can locate any square without counting.

    >>> print(render_board("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"))
    8  r n b q k b n r
    7  p p p p p p p p
    6  . . . . . . . .
    5  . . . . . . . .
    4  . . . . . . . .
    3  . . . . . . . .
    2  P P P P P P P P
    1  R N B Q K B N R
       a b c d e f g h
    """
    lines = []
    for rank_idx, row in enumerate(placement_fen.split("/")):
        rank = 8 - rank_idx
        cells = []
        for ch in row:
            if ch.isdigit():
                cells.extend("." * int(ch))
            else:
                cells.append(ch)
        lines.append(f"{rank}  " + " ".join(cells))
    lines.append("   " + " ".join("abcdefgh"))
    return "\n".join(lines)


def parse_turn(window_title: str) -> str | None:
    """Extract side to move from a Chess.app window title.

    >>> parse_turn("Game 1 | A - B   (White to Move)")
    'white'
    >>> parse_turn("Game 1 | A - B   (Black to Move)")
    'black'
    >>> parse_turn("no marker here") is None
    True
    """
    low = window_title.lower()
    if "white to move" in low:
        return "white"
    if "black to move" in low:
        return "black"
    return None
