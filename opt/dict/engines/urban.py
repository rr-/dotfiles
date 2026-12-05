"""Definition of the UrbanEngine."""

import argparse
from collections.abc import Iterable
from dataclasses import dataclass
from typing import IO

import requests

from dict.colors import COLOR_HIGHLIGHT, COLOR_RESET
from dict.engines.base import BaseEngine
from dict.text import wrap_long_text

DEFAULT_MAX_DEFINITIONS = 3


@dataclass
class UrbanResult:
    """A result from the Urban Dictionary engine."""

    definition: str
    example: str
    thumbs_up: int
    thumbs_down: int


class UrbanEngine(BaseEngine[UrbanResult]):
    """Urban Dictionary engine."""

    names = ["urban"]

    def lookup_phrase(
        self, args: argparse.Namespace, phrase: str
    ) -> Iterable[UrbanResult]:
        url = "http://api.urbandictionary.com/v0/define"
        response = requests.get(url, {"term": phrase})
        response.raise_for_status()
        content = response.json()

        # Votes come back as zeros since the site hid them; the sort is
        # stable, so then Urban Dictionary's own ranking stays.
        for entry in sorted(content["list"], key=lambda e: -e["thumbs_up"]):
            yield UrbanResult(
                definition=entry["definition"],
                example=entry["example"],
                thumbs_up=entry["thumbs_up"],
                thumbs_down=entry["thumbs_down"],
            )

    def print_results(
        self, results: Iterable[UrbanResult], file: IO[str]
    ) -> None:
        for result in results:
            print(COLOR_HIGHLIGHT + "Definition:" + COLOR_RESET, file=file)
            print(wrap_long_text(result.definition), file=file)
            print(file=file)
            print("Example:", file=file)
            print(wrap_long_text(result.example), file=file)
            if result.thumbs_up or result.thumbs_down:
                print(
                    "+%d -%d" % (result.thumbs_up, result.thumbs_down),
                    file=file,
                )
            print(file=file)
