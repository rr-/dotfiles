"""Test the WiktionaryEngine class."""

from unittest.mock import Mock, patch

from dict.__main__ import main

RESPONSE = {
    "en": [
        {
            "partOfSpeech": "Verb",
            "language": "English",
            "definitions": [
                {"definition": ""},
                {
                    "definition": "<style>.mw-parser-output .x{}</style>"
                    'To <a href="/wiki/throw">throw</a> &amp; hurl.',
                    "examples": ["", "He <b>yeeted</b> it."],
                },
            ],
        }
    ],
    "pl": [
        {
            "partOfSpeech": "Noun",
            "language": "Polish",
            "definitions": [{"definition": "board"}],
        }
    ],
}


def _response(status: int, json: dict | None = None) -> Mock:
    return Mock(
        status_code=status,
        raise_for_status=Mock(),
        json=Mock(return_value=json),
    )


def test_wiktionary(capsys) -> None:
    """Strips HTML and styles, skips empty senses, shows English."""
    with patch("requests.get", return_value=_response(200, RESPONSE)):
        main(["-e", "wikt", "-N", "yeet"])

    out = capsys.readouterr().out
    assert "1. To throw & hurl." in out
    assert "He yeeted it." in out
    assert "mw-parser-output" not in out
    assert "board" not in out


def test_wiktionary_language(capsys) -> None:
    """-l picks the language section."""
    with patch("requests.get", return_value=_response(200, RESPONSE)):
        main(["-e", "wikt", "-N", "-l", "pl", "wikt"])

    assert "1. board" in capsys.readouterr().out


def test_wiktionary_tries_lowercase(capsys) -> None:
    """A capitalised phrase that 404s is retried in lower case."""
    with patch(
        "requests.get", side_effect=[_response(404), _response(200, RESPONSE)]
    ) as fake_get:
        main(["-e", "wikt", "-N", "Yeet"])

    assert fake_get.call_args_list[1].args[0].endswith("/yeet")
    assert "To throw" in capsys.readouterr().out
