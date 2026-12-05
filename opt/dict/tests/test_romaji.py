"""Test the romaji to kana patterns."""

import re

import pytest

from dict.romaji import kana_pattern


@pytest.mark.parametrize(
    "phrase,matches",
    [
        ("taberu", ["たべる"]),
        ("kitte", ["きって"]),
        ("matcha", ["まっちゃ"]),
        ("shinbun", ["しんぶん"]),
        ("onna", ["おんな"]),
        ("kan'i", ["かんい"]),
        ("jya", ["じゃ"]),
        ("ryokou", ["りょこう"]),
        ("terebi", ["テレビ"]),
        ("koohii", ["こおひい", "コーヒー"]),
        ("kōhī", ["コーヒー"]),
        ("sensei", ["せんせい", "センセー"]),
        ("^neko$", ["ねこ", "ネコ"]),
    ],
)
def test_kana_pattern_matches(phrase: str, matches: list[str]) -> None:
    pattern = kana_pattern(phrase)
    assert pattern is not None
    for kana in matches:
        assert re.search(pattern, kana), (phrase, kana)


def test_kana_pattern_keeps_anchors() -> None:
    pattern = kana_pattern("^neko$")
    assert pattern is not None
    assert not re.search(pattern, "こねこ")


@pytest.mark.parametrize("phrase", ["table", "日本", "ka ra", "neko.*", ""])
def test_kana_pattern_rejects_non_romaji(phrase: str) -> None:
    assert kana_pattern(phrase) is None
