import pytest

from grokboard.router import route


@pytest.mark.parametrize("text,expected", [
    ("Stop", ("command", "stop")),
    ("Let's start over", ("command", "reset")),
    ("Repeat that, please", ("command", "repeat")),
    ("Louder please", ("command", "volume_up")),
    ("What time is it?", ("intent", "time")),
    ("What's the weather in Berlin?", ("intent", "weather")),
    ("Remember that I like coffee", ("intent", "remember")),
    ("Think it through and review my plan", ("intent", "think_deep")),
    ("How are you?", ("chat", "chat")),
])
def test_route(text, expected):
    assert route(text) == expected
