from grokboard.session_guard import IdleGuard


def test_closes_after_90s_of_silence():
    g = IdleGuard(90)
    g.touch(0)
    assert not g.should_close(89.9)
    assert g.should_close(90)
    g.touch(100)
    assert not g.should_close(150)
