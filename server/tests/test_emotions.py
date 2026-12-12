from grokboard.emotions import (
    BOARD_EMOTIONS,
    MOOD_TO_FACE,
    MOODS,
    detect_mood,
    face_for,
)


def test_every_mood_maps_to_a_board_face():
    assert len(BOARD_EMOTIONS) == 21
    for mood in MOODS:
        assert face_for(mood) in BOARD_EMOTIONS
    assert set(MOOD_TO_FACE) == set(MOODS)


def test_lexicon_english():
    assert detect_mood("Yay, it worked, this is awesome!") == "joy"
    assert detect_mood("I feel sad and lonely") == "sadness"
    assert detect_mood("I'm so angry, I hate this") == "anger"
    assert detect_mood("I'm worried and nervous about tomorrow") == "anxiety"
    assert detect_mood("I'm curious, tell me why the sky is blue") == "interest"
    assert detect_mood("Turn on the light") == "neutral"
