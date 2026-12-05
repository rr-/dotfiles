"""Definition of SynonimEngine."""

import argparse
import urllib.parse
from collections.abc import Iterable
from dataclasses import dataclass
from typing import IO, Optional

from bs4 import BeautifulSoup

from dict.colors import COLOR_HIGHLIGHT, COLOR_RESET
from dict.engines.base import BaseEngine
from dict.http import get
from dict.pager import print_in_columns


@dataclass
class SynonimResult:
    """A result from the synonim.net engine."""

    meaning: Optional[str]
    synonyms: list[str]


class SynonimEngine(BaseEngine[SynonimResult]):
    """synonim.net engine."""

    names = ["synonim"]

    def lookup_phrase(
        self, args: argparse.Namespace, phrase: str
    ) -> Iterable[SynonimResult]:
        url = f"https://synonim.net/synonim/{urllib.parse.quote(phrase)}"

        response = get(url, allow_404=True)
        if response.status_code == 404:
            return
        content = response.text

        soup = BeautifulSoup(content, "html.parser")

        yield SynonimResult(
            meaning="wszystkie wyrazy",
            synonyms=[node.get_text() for node in soup.select("#mall a")],
        )

        for group in soup.select("#mgru span"):
            header = group.select_one("h3 a")
            yield SynonimResult(
                meaning=header.get_text() if header else None,
                synonyms=[node.get_text() for node in group.select("ul li a")],
            )

    def print_results(
        self, results: Iterable[SynonimResult], file: IO[str]
    ) -> None:
        column_size = max(
            len(synonym) for result in results for synonym in result.synonyms
        )
        for result in results:
            print(f"{COLOR_HIGHLIGHT}{result.meaning}{COLOR_RESET}", file=file)
            print_in_columns(
                result.synonyms, file=file, column_size=column_size
            )
