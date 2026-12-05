"""Test the UrbanEngine class."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

from dict.__main__ import main


def test_urban(data_dir: Path, capsys) -> None:
    """Test the Urban Dictionary engine."""
    with patch(
        "requests.get",
        return_value=Mock(
            raise_for_status=Mock(),
            json=Mock(
                return_value=json.loads(
                    (data_dir / "urban_in.json").read_text()
                )
            ),
        ),
    ) as fake_get:
        main(["-e", "urban", "-N", "sizzle"])

    fake_get.assert_called_once()
    assert fake_get.call_args.args == (
        "https://api.urbandictionary.com/v0/define",
    )
    assert fake_get.call_args.kwargs["params"] == {"term": "sizzle"}

    assert capsys.readouterr().out == (data_dir / "urban_out.txt").read_text()


def test_urban_hidden_votes(capsys) -> None:
    """Zero votes (the site hides them) keep the API order and don't print."""
    entries = [
        {"definition": d, "example": "", "thumbs_up": 0, "thumbs_down": 0}
        for d in ["first", "second"]
    ]
    with patch(
        "requests.get",
        return_value=Mock(
            raise_for_status=Mock(), json=Mock(return_value={"list": entries})
        ),
    ):
        main(["-e", "urban", "-N", "anything"])

    out = capsys.readouterr().out
    assert out.index("first") < out.index("second")
    assert "+0 -0" not in out
