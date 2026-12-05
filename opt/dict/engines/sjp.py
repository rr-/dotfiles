"""Definition of SJPEngine."""

import argparse
import re
import urllib.parse
from collections.abc import Iterable
from dataclasses import dataclass
from typing import IO

import requests
from bs4 import BeautifulSoup, Tag

from dict.colors import COLOR_HIGHLIGHT, COLOR_RESET
from dict.engines.base import BaseEngine
from dict.text import expand_sgml, strip_html


@dataclass
class SJPResult:
    """A result from the Słownik Języka Polskiego engine."""

    term: str
    definitions: list[str]


def _collect_text(node):
    return node.get_text(separator="\n")


class SJPEngine(BaseEngine[SJPResult]):
    """Słownik Języka Polskiego engine."""

    names = ["sjp"]

    def lookup_phrase(
        self, args: argparse.Namespace, phrase: str
    ) -> Iterable[SJPResult]:
        url = f"http://sjp.pl/{urllib.parse.quote(phrase)}"
        response = requests.get(url)
        response.raise_for_status()
        content = response.text

        soup = BeautifulSoup(content, "html.parser")
        for header in soup.select("h1"):
            term = strip_html(expand_sgml(str(header))).strip()
            if term.endswith("✕"):
                continue

            definitions = []
            for node in header.next_siblings:
                if not isinstance(node, Tag):
                    continue
                if re.search("medium.*sans-serif", node.get("style", "")):
                    text = _collect_text(node).strip()
                    text = re.sub(r"\n\s+", "\n", text)
                    definitions.append(text)
                if node.name in ("hr", "h1"):
                    break
            yield SJPResult(term=term, definitions=definitions)

    def print_results(
        self, results: Iterable[SJPResult], file: IO[str]
    ) -> None:
        for result in results:
            print(COLOR_HIGHLIGHT + result.term + COLOR_RESET, file=file)
            for definition in result.definitions:
                print(definition, file=file)
            print(file=file)
