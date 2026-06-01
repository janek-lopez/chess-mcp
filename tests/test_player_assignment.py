"""Tests for random color assignment and the client-key helper.

These cover the pure pieces of join_game (color picking, client identity, the
how-to-play text) without needing a running app or an MCP session.
"""

from chessmcp import server


def test_first_player_gets_a_valid_random_color():
    # Empty board: random, but always white or black.
    for _ in range(20):
        assert server._pick_color(set()) in ("white", "black")


def test_second_player_gets_the_remaining_color():
    assert server._pick_color({"white"}) == "black"
    assert server._pick_color({"black"}) == "white"


def test_third_player_is_rejected():
    assert server._pick_color({"white", "black"}) is None


def test_client_key_is_stable_and_anonymous_without_context():
    assert server._client_key(None) == "anonymous"
    assert server._client_key(None) == server._client_key(None)


def test_how_to_play_names_the_color_and_the_loop():
    text = server._how_to_play("black")
    assert "black" in text
    assert "wait_for_turn" in text and "move(" in text
    assert "is_game_over" in text  # tells the client when to stop
