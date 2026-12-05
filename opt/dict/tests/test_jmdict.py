"""Test the JMDictEngine class."""

import gzip
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from dict.__main__ import main
from dict.engines.jmdict import DOWNLOAD_URL, parse_jmdict_xml


@pytest.fixture(name="index")
def fixture_index(tmp_path: Path, data_dir: Path) -> Path:
    """Build the index from the fixture, through a faked download."""
    content = gzip.compress((data_dir / "jmdict_in.xml").read_bytes())
    index = tmp_path / "jmdict.jsonl"
    with (
        patch("dict.engines.jmdict.INDEX_CACHE_PATH", index),
        patch(
            "requests.get",
            return_value=Mock(
                ok=True,
                status_code=200,
                headers={"Content-Length": len(content)},
                iter_content=Mock(return_value=[content]),
            ),
        ) as fake_get,
    ):
        main(["-e", "jmdict", "-N", "nothing-matches-this"])
    assert fake_get.call_args.args == (DOWNLOAD_URL,)
    assert index.exists()
    assert not index.with_suffix(".partial").exists()
    return index


def _lookup(index: Path, capsys, *args: str) -> str:
    with patch("dict.engines.jmdict.INDEX_CACHE_PATH", index):
        main(["-e", "edict", "-N", *args])
    return capsys.readouterr().out


def test_parse_keeps_entity_codes(data_dir: Path) -> None:
    """Tags stay short codes, while &amp; still becomes &."""
    with (data_dir / "jmdict_in.xml").open() as xml:
        entries = list(parse_jmdict_xml(xml))
    assert [entry.ent_seq for entry in entries] == [1, 2, 3]
    first, second, third = entries
    assert first.senses[0].parts_of_speech == ["n"]
    assert first.senses[0].miscellaneous == ["arch"]
    assert first.senses[0].meanings == ["fear & anxiety"]
    assert not first.common
    assert second.kanji == ["憂鬱", "憂うつ"]
    assert second.common
    assert second.senses[1].information == "literary"
    assert third.kanji == []
    assert third.common


def test_jmdict_output(index: Path, capsys) -> None:
    out = _lookup(index, capsys, "憂鬱")
    assert "憂鬱, 憂うつ (ゆううつ)\x1b[0m common\n" in out
    assert "1. (adj-na, n) depression; melancholy\n" in out
    assert "2. gloom [literary]\n" in out
    assert "憂懼" not in out


def test_jmdict_meaning(index: Path, capsys) -> None:
    out = _lookup(index, capsys, "anxiety")
    assert "1. (n, arch) fear & anxiety" in out


def test_jmdict_romaji(index: Path, capsys) -> None:
    """Romaji alone searches the readings, katakana and long vowels too."""
    out = _lookup(index, capsys, "yuuutsu")
    assert "憂鬱" in out
    assert "憂懼" not in out
    assert "コーヒー" in _lookup(index, capsys, "koohii")
