"""Definition of the WiktionaryEngine."""

import argparse
import html
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import IO

import requests

from dict.colors import COLOR_HIGHLIGHT, COLOR_RESET
from dict.engines.base import BaseEngine
from dict.text import strip_html, wrap_long_text

API_URL = "https://en.wiktionary.org/api/rest_v1/page/definition/{}"
# Wikimedia asks API clients to name themselves
HEADERS = {"User-Agent": "dict-cli/1.0"}

_RE_STYLE = re.compile(r"<style[^>]*>.*?</style>", flags=re.S)


@dataclass
class WiktionarySense:
    """One meaning of a word, with its first example if any."""

    definition: str
    example: str | None


@dataclass
class WiktionaryResult:
    """One part of speech of a word in one language."""

    language: str
    part_of_speech: str
    senses: list[WiktionarySense]


def _plain(text: str) -> str:
    """Wiktionary's HTML to one line of plain text."""
    text = strip_html(_RE_STYLE.sub("", text))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _fetch(phrase: str) -> dict | None:
    for title in dict.fromkeys([phrase, phrase.lower()]):
        response = requests.get(
            API_URL.format(requests.utils.quote(title, safe="")),
            headers=HEADERS,
            timeout=30,
        )
        if response.status_code == 404:
            continue
        response.raise_for_status()
        return response.json()
    return None


class WiktionaryEngine(BaseEngine[WiktionaryResult]):
    """English Wiktionary: edited and sourced, with slang labelled as such.
    Covers words of every language, explained in English."""

    names = ["wikt", "wiktionary"]

    @staticmethod
    def decorate_arg_parser(parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "-l",
            "--language",
            default="en",
            help="language of the word, as a Wiktionary code (en, pl, ja)",
        )

    def lookup_phrase(
        self, args: argparse.Namespace, phrase: str
    ) -> Iterable[WiktionaryResult]:
        content = _fetch(phrase) or {}
        for entry in content.get(args.language, []):
            senses = []
            for item in entry["definitions"]:
                definition = _plain(item["definition"])
                if not definition:
                    continue
                examples = [_plain(e) for e in item.get("examples", [])]
                senses.append(
                    WiktionarySense(
                        definition=definition,
                        example=next((e for e in examples if e), None),
                    )
                )
            if senses:
                yield WiktionaryResult(
                    language=entry["language"],
                    part_of_speech=entry["partOfSpeech"],
                    senses=senses,
                )

    def print_results(
        self, results: Iterable[WiktionaryResult], file: IO[str]
    ) -> None:
        for result in results:
            print(
                f"{COLOR_HIGHLIGHT}{result.part_of_speech}{COLOR_RESET}"
                f" ({result.language})",
                file=file,
            )
            for number, sense in enumerate(result.senses, start=1):
                prefix = f"{number}. "
                text = wrap_long_text(sense.definition, 76 - len(prefix))
                print(
                    prefix + text.replace("\n", "\n" + " " * len(prefix)),
                    file=file,
                )
                if sense.example:
                    example = wrap_long_text(sense.example, 70)
                    print(
                        "      " + example.replace("\n", "\n      "), file=file
                    )
            print(file=file)
