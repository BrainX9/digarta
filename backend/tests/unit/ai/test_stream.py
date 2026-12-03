"""Reading the reply out of a streamed JSON answer (#35)."""

import json

import pytest

from digarta.ai.stream import ReplyExtractor

REPLY = 'Erledigt: "Musterbank" ist jetzt\nder Korrespondent \\ 12,50 € 😀 ä'


def _feed(text: str, size: int) -> tuple[str, bool]:
    extractor = ReplyExtractor()
    out = "".join(extractor.feed(text[i : i + size]) for i in range(0, len(text), size))
    return out, extractor.done


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 1000])
@pytest.mark.parametrize("ascii_only", [True, False])
def test_reply_is_decoded_whatever_the_pieces(size: int, ascii_only: bool) -> None:
    answer = json.dumps({"reply": REPLY, "metadata": {"title": "x"}}, ensure_ascii=ascii_only)
    assert _feed(answer, size) == (REPLY, True)


def test_reply_after_other_keys_and_with_spaces() -> None:
    answer = '{"metadata": {"title": "a"} , "reply" :  "ok\\tdone"}'
    assert _feed(answer, 4) == ("ok\tdone", True)


def test_no_reply() -> None:
    assert _feed('{"metadata": {}}', 3) == ("", False)


def test_stops_at_the_end_of_the_string() -> None:
    extractor = ReplyExtractor()
    assert extractor.feed('{"reply": "a"') == "a"
    assert extractor.feed(', "x": "b"}') == ""


def test_broken_escapes() -> None:
    assert _feed('{"reply": "a\\uZZZZb"}', 2) == ("a", True)
    assert _feed('{"reply": "a\\udc00b\\ud83d"}', 3) == ("ab", True)
    assert _feed('{"reply": "\\ud83dx\\u00e4"}', 50) == ("xä", True)
