"""Drive the macOS Chess app's board through the Accessibility (AX) API.

Thin chess-specific layer over the vendored ``macos_ax.AppSession``: it reads
the live board by parsing each square button's label and plays moves by
pressing the source then the destination square. It also automates the *New
Game* sheet so a match can start in **Human vs Human** mode (required for two
LLMs to play — otherwise the app would auto-move one side).
"""

from __future__ import annotations

import time

from . import macos_ax as ax
from .macos_ax import (
    AppSession,
    kAXRoleAttribute,
    kAXTitleAttribute,
    kAXValueAttribute,
)

from .board_text import ALL_SQUARES, parse_square_label, parse_turn, placement_to_fen

CHESS_BUNDLE_ID = "com.apple.Chess"

# How a FEN promotion letter maps to the Chess.app promotion-picker label.
_PROMOTION_LABEL = {"q": "Queen", "r": "Rook", "b": "Bishop", "n": "Knight"}


class ChessAppError(RuntimeError):
    """Raised when the Chess app can't be driven as expected."""


class ChessApp:
    """A handle on a running Chess.app, addressed by square coordinate."""

    def __init__(self, session: AppSession):
        self.session = session
        # The single game window pinned for the life of a game. Resolved lazily
        # and re-captured by new_game(); keeps every read and press on the SAME
        # board even after Chess.app opens extra windows or shuffles which one is
        # "main" (otherwise reads and presses can land on different windows).
        self._pinned_window = None

    @classmethod
    def connect(cls, *, launch: bool = True) -> "ChessApp":
        return cls(AppSession.connect(CHESS_BUNDLE_ID, launch=launch))

    def is_alive(self) -> bool:
        return self.session.is_alive()

    # ---------- active window ----------

    def _active_window(self):
        """The game window to operate on — stable for the life of a game.

        Returns the pinned window as long as it's still alive, so every read and
        press hits the *same* board. Without this, ``_resolve_window`` could return
        a different window between a press and the follow-up verify (Chess.app
        leaves extra windows open and reshuffles which one is "main"), reading one
        board while moving on another → a false desync.

        Only ``new_game`` *sets* the pin (once the new game window is up). When
        nothing is pinned — before the first game, or mid-``new_game`` while the
        New Game sheet is still coming up — fall back to a fresh resolve WITHOUT
        storing it, so a transient window can't get frozen in.
        """
        if self._window_alive(self._pinned_window):
            return self._pinned_window
        return self._resolve_window()

    def _resolve_window(self):
        """Pick the game window from scratch (no pin).

        Each `New…` opens a *new* window and leaves the old ones open, so we must
        scope reads/presses to a single window or two boards merge into nonsense.
        Prefer the app's main/focused window; fall back to the first window whose
        title names a side to move, else the first window.
        """
        for attr in ("AXMainWindow", "AXFocusedWindow"):
            w = ax.ax_attr(self.session.app_el, attr)
            if w is not None:
                return w
        windows = self.session.windows()
        for w in windows:
            if parse_turn(str(ax.ax_attr(w, kAXTitleAttribute) or "")):
                return w
        return windows[0] if windows else None

    @staticmethod
    def _window_alive(window) -> bool:
        """True if `window` is a still-open AXWindow (a stale/closed ref reads None)."""
        return window is not None and ax.ax_attr(window, kAXRoleAttribute) == "AXWindow"

    def _walk_active(self):
        """Depth-first walk over the active window only."""
        window = self._active_window()
        if window is None:
            return
        yield from ax.walk(window)

    # ---------- reading ----------

    def _parsed_squares(self):
        """Yield (square, symbol, element) for each board-square button.

        Walks the active window once, keeping only AXButtons whose label parses
        as a board square. Shared by the two readers below so the "what is a
        board square button" logic lives in exactly one place.
        """
        for el, _depth in self._walk_active():
            if ax.ax_attr(el, kAXRoleAttribute) != "AXButton":
                continue
            title = ax.ax_attr(el, kAXTitleAttribute) or ax.ax_attr(el, "AXDescription")
            if not title:
                continue
            parsed = parse_square_label(str(title))
            if parsed is None:
                continue
            square, sym = parsed
            yield square, sym, el

    def _square_buttons(self) -> dict[str, object]:
        """Map every board square to its AXButton element, in the active window."""
        found: dict[str, object] = {}
        for square, _sym, el in self._parsed_squares():
            found.setdefault(square, el)
        return found

    def read_placement(self) -> dict[str, str | None]:
        """Return a {square: FEN-symbol-or-None} map for all 64 squares."""
        placement: dict[str, str | None] = {sq: None for sq in ALL_SQUARES}
        for square, sym, _el in self._parsed_squares():
            placement[square] = sym
        return placement

    def board_placement_fen(self) -> str:
        return placement_to_fen(self.read_placement())

    def window_title(self) -> str:
        w = self._active_window()
        return str(ax.ax_attr(w, kAXTitleAttribute) or "") if w is not None else ""

    def turn(self) -> str | None:
        """'white' / 'black' / None, parsed from the window title."""
        return parse_turn(self.window_title())

    # ---------- moving ----------

    def play_move(self, from_sq: str, to_sq: str, promotion: str | None = None,
                  *, settle: float = 0.35) -> None:
        """Press the source square, then the destination square.

        `promotion` is a FEN letter (q/r/b/n) when the move promotes a pawn; the
        Chess app's piece picker (if shown) is answered accordingly, defaulting
        to queen.
        """
        buttons = self._square_buttons()
        from_el = buttons.get(from_sq)
        if from_el is None or not ax.ax_press(from_el):
            raise ChessAppError(f"could not select source square {from_sq!r}")
        time.sleep(settle)
        to_el = buttons.get(to_sq)
        if to_el is None or not ax.ax_press(to_el):
            raise ChessAppError(f"could not press destination square {to_sq!r}")
        time.sleep(settle)
        if promotion:
            self._answer_promotion(promotion)
            time.sleep(settle)

    def _answer_promotion(self, promotion: str) -> None:
        """Best-effort: click the requested piece in a promotion picker if present.

        If no picker is found the app has likely auto-promoted to queen, which
        matches the common case; non-queen promotions depend on the picker.
        """
        wanted = _PROMOTION_LABEL.get(promotion.lower(), "Queen").lower()
        for el, _depth in self._walk_active():
            if ax.ax_attr(el, kAXRoleAttribute) != "AXButton":
                continue
            label = (ax.ax_attr(el, kAXTitleAttribute)
                     or ax.ax_attr(el, "AXDescription") or "")
            if str(label).strip().lower() == wanted:
                ax.ax_press(el)
                return

    # ---------- new game ----------

    def _menu_bar(self):
        for c in ax.children(self.session.app_el):
            if ax.ax_attr(c, kAXRoleAttribute) == "AXMenuBar":
                return c
        raise ChessAppError("no menu bar found")

    def _menu(self, title: str):
        for m in ax.children(self._menu_bar()):
            if ax.ax_attr(m, kAXTitleAttribute) == title:
                return m
        raise ChessAppError(f"no {title!r} menu")

    def new_game(self, players: str = "Human vs Human", *, timeout: float = 6.0) -> None:
        """Open Game > New…, set the Players mode, and press Start."""
        # Drop any previous pin so the sheet flow resolves against the current
        # main window; we re-pin the freshly-started game window at the end.
        self._pinned_window = None
        game = self._menu("Game")
        ax.AXUIElementPerformAction(game, "AXPress")  # open menu
        time.sleep(0.4)
        new_item = next(
            (i for sub in ax.children(game) for i in ax.children(sub)
             if ax.ax_attr(i, kAXTitleAttribute) == "New…"),
            None,
        )
        if new_item is None:
            ax.AXUIElementPerformAction(game, "AXPress")  # close menu
            raise ChessAppError("'New…' item not found in Game menu")
        ax.AXUIElementPerformAction(new_item, "AXPress")

        sheet = self._wait_for_sheet(timeout=timeout)
        self._set_players(sheet, players)
        self._press_in(sheet, "Start")
        # Wait for the sheet to dismiss and the board to reset.
        self._wait_until(lambda: self._sheet() is None, timeout=timeout)
        time.sleep(0.4)
        # Pin the just-started game window (now main) so every later read/press
        # targets this board, not a leftover window from a prior game.
        self._pinned_window = self._resolve_window()
        # New… is document-based: it spawns a fresh window and leaves the old one
        # open (and macOS may restore stale ones on launch). Close those so the
        # user is left with the single live board.
        self._close_other_windows()

    def _close_other_windows(self) -> None:
        """Best-effort: close every window except the pinned game window.

        Only acts if the pinned window can be positively matched in the window
        list — otherwise it does nothing rather than risk closing the live game.
        Dismisses any "keep this game?" save sheet by discarding, and never
        raises: cleanup failing must not abort a game.
        """
        keep = self._pinned_window
        try:
            windows = self.session.windows()
        except Exception:
            return
        if keep is None or not any(w == keep for w in windows):
            return  # can't tell the keeper apart — leave everything alone
        for w in windows:
            if w == keep:
                continue
            try:
                close_btn = ax.ax_attr(w, "AXCloseButton")
                if close_btn is None:
                    continue
                ax.ax_press(close_btn)
                time.sleep(0.25)
                self._discard_save_sheet(w)
            except Exception:
                pass

    def _discard_save_sheet(self, window, *, timeout: float = 1.5) -> None:
        """If closing `window` raised a 'keep this game?' sheet, discard it."""
        discard = {"delete", "don't save", "don’t save", "discard"}
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                for el, _d in ax.walk(window):
                    if ax.ax_attr(el, kAXRoleAttribute) != "AXSheet":
                        continue
                    for b, _bd in ax.walk(el):
                        if ax.ax_attr(b, kAXRoleAttribute) != "AXButton":
                            continue
                        label = str(ax.ax_attr(b, kAXTitleAttribute) or "").strip().lower()
                        if label in discard:
                            ax.ax_press(b)
                            return
            except Exception:
                return
            time.sleep(0.2)

    def _sheet(self):
        for el, _depth in self._walk_active():
            if ax.ax_attr(el, kAXRoleAttribute) == "AXSheet":
                return el
        return None

    def _wait_for_sheet(self, *, timeout: float):
        sheet = self._wait_until(lambda: self._sheet(), timeout=timeout)
        if sheet is None:
            raise ChessAppError("New Game sheet did not appear")
        return sheet

    def _set_players(self, sheet, players: str) -> None:
        # The Players popup is the one whose value names a player matchup ("… vs …").
        popup = None
        for el, _depth in ax.walk(sheet):
            if ax.ax_attr(el, kAXRoleAttribute) != "AXPopUpButton":
                continue
            val = ax.ax_attr(el, kAXValueAttribute) or ""
            if "vs" in str(val).lower():
                popup = el
                break
        if popup is None:
            raise ChessAppError("Players popup not found in New Game sheet")
        if (ax.ax_attr(popup, kAXValueAttribute) or "") == players:
            return
        ax.AXUIElementPerformAction(popup, "AXShowMenu")
        time.sleep(0.4)
        item = next(
            (i for sub in ax.children(popup) for i in ax.children(sub)
             if ax.ax_attr(i, kAXTitleAttribute) == players),
            None,
        )
        if item is None:
            raise ChessAppError(f"player mode {players!r} not offered")
        ax.AXUIElementPerformAction(item, "AXPress")
        time.sleep(0.3)

    def _press_in(self, root, button_title: str) -> None:
        for el, _depth in ax.walk(root):
            if (ax.ax_attr(el, kAXRoleAttribute) == "AXButton"
                    and ax.ax_attr(el, kAXTitleAttribute) == button_title):
                ax.ax_press(el)
                return
        raise ChessAppError(f"button {button_title!r} not found")

    @staticmethod
    def _wait_until(predicate, *, timeout: float, interval: float = 0.1):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(interval)
        return predicate()
