"""End-to-end smoke test: two random-legal players battle in the real Chess app.

No API key needed. Drives ChessController directly to validate the whole
pipeline — New Game automation, move execution, and app/referee sync — on the
actual macOS Chess board.

    python selfplay.py --plies 20 --seed 1

Needs the Chess app and Accessibility permission for this terminal.
"""

from __future__ import annotations

import argparse
import random

from chessmcp import ChessController
from chessmcp.macos_ax import ensure_ax_trusted


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plies", type=int, default=20, help="half-moves to play")
    ap.add_argument("--seed", type=int, default=0, help="RNG seed for reproducibility")
    ap.add_argument("--no-new-game", action="store_true",
                    help="play from the current board instead of starting fresh")
    args = ap.parse_args()

    if not ensure_ax_trusted():
        return 2

    rng = random.Random(args.seed)
    c = ChessController.connect()
    print(f"[chess] attached pid={c.app.session.pid}")

    if not args.no_new_game:
        print("[chess] starting a new Human-vs-Human game...")
        c.new_game()
    else:
        c.resync_from_app()

    for ply in range(args.plies):
        state = c.state()
        if state["is_game_over"]:
            print(f"[chess] game over: {state['result']} ({state['termination']})")
            break
        moves = c.legal_moves()
        choice = rng.choice(moves)
        side = state["turn"]
        new_state = c.push_move(choice["uci"])
        print(f"  {new_state['move_number']:>3}. {side:<5} {choice['san']:<7}"
              f" -> {new_state['fen'].split()[0]}")

    final = c.state()
    print("\n=== final position ===")
    print(final["ascii"])
    print(f"moves: {' '.join(final['san_history'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
