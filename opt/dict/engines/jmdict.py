"""Definition of the JMDictEngine."""

import argparse
import gzip
import io
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import IO, Any

from tqdm import tqdm

from dict.colors import COLOR_HIGHLIGHT, COLOR_RESET
from dict.engines.base import BaseEngine
from dict.http import download
from dict.paths import CACHE_DIR
from dict.romaji import kana_pattern

DOWNLOAD_URL = "https://www.edrdg.org/pub/Nihongo/JMdict_e.gz"
# bump the version when the index format changes, so it gets rebuilt
INDEX_CACHE_PATH = CACHE_DIR / "jmdict-v2.jsonl"

# the priority markers that make a word common, the (P) of edict2
COMMON_TAGS = {"ichi1", "news1", "spec1", "spec2", "gai1"}

# JMdict writes its tags as entities (&n; &adj-na; &uk;) that the DTD
# spells out ("noun (common) (futsuumeishi)"); keep the short codes
_RE_ENTITY = re.compile(r"&(?!(?:amp|lt|gt|quot|apos);)([\w-]+);")


@dataclass
class JMDictSense:
    """One meaning of a JMdict entry."""

    meanings: list[str]
    parts_of_speech: list[str] = field(default_factory=list)
    miscellaneous: list[str] = field(default_factory=list)
    fields: list[str] = field(default_factory=list)
    information: str | None = None


@dataclass
class JMDictResult:
    """A JMdict entry."""

    ent_seq: int
    kanji: list[str]
    readings: list[str]
    senses: list[JMDictSense]
    common: bool = False


def entry_to_line(entry: JMDictResult) -> str:
    """One compact JSON line of the index, short so that scanning it with
    a regex stays fast."""
    return json.dumps(
        [
            entry.ent_seq,
            entry.kanji,
            entry.readings,
            [
                {
                    "m": sense.meanings,
                    **(
                        {"p": sense.parts_of_speech}
                        if sense.parts_of_speech
                        else {}
                    ),
                    **(
                        {"M": sense.miscellaneous}
                        if sense.miscellaneous
                        else {}
                    ),
                    **({"f": sense.fields} if sense.fields else {}),
                    **({"i": sense.information} if sense.information else {}),
                }
                for sense in entry.senses
            ],
            int(entry.common),
        ],
        ensure_ascii=False,
        check_circular=False,
        separators=(",", ":"),
    )


def entry_from_line(line: str) -> JMDictResult:
    """The entry an index line holds."""
    ent_seq, kanji, readings, senses, common = json.loads(line)
    return JMDictResult(
        ent_seq=ent_seq,
        kanji=kanji,
        readings=readings,
        senses=[
            JMDictSense(
                meanings=sense["m"],
                parts_of_speech=sense.get("p", []),
                miscellaneous=sense.get("M", []),
                fields=sense.get("f", []),
                information=sense.get("i"),
            )
            for sense in senses
        ],
        common=bool(common),
    )


def _texts(element: ET.Element, tag: str) -> list[str]:
    return [child.text or "" for child in element.iter(tag)]


def _entry_from_xml(entry: ET.Element) -> JMDictResult:
    return JMDictResult(
        ent_seq=int(entry.findtext("ent_seq") or 0),
        kanji=_texts(entry, "keb"),
        readings=_texts(entry, "reb"),
        senses=[
            JMDictSense(
                meanings=_texts(sense, "gloss"),
                parts_of_speech=_texts(sense, "pos"),
                miscellaneous=_texts(sense, "misc"),
                fields=_texts(sense, "field"),
                information=sense.findtext("s_inf"),
            )
            for sense in entry.iter("sense")
        ],
        common=any(
            pri in COMMON_TAGS
            for tag in ("ke_pri", "re_pri")
            for pri in _texts(entry, tag)
        ),
    )


def parse_jmdict_xml(lines: Iterable[str]) -> Iterator[JMDictResult]:
    """The entries of JMdict XML, read as a stream so the whole
    dictionary never sits in memory."""
    parser = ET.XMLPullParser(events=("start", "end"))
    root: ET.Element | None = None
    for line in lines:
        # entities never span lines in JMdict
        parser.feed(_RE_ENTITY.sub(r"\1", line))
        for event, element in parser.read_events():
            if event == "start" and root is None:
                root = element
            elif event == "end" and element.tag == "entry":
                yield _entry_from_xml(element)
                if root is not None:
                    root.clear()
    parser.close()


def create_jmdict_index_if_needed() -> None:
    """Download JMdict and build the JSONL index, if it isn't there."""
    if INDEX_CACHE_PATH.exists():
        return

    with io.BytesIO() as handle:
        download(
            DOWNLOAD_URL,
            description="downloading the dictionary",
            handle=handle,
        )
        handle.seek(0)
        INDEX_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        partial = INDEX_CACHE_PATH.with_suffix(".partial")
        with (
            gzip.open(handle, "rt", encoding="utf-8") as xml,
            partial.open("w") as out,
        ):
            for entry in tqdm(
                parse_jmdict_xml(xml), desc="building the index"
            ):
                print(entry_to_line(entry), file=out)
        partial.rename(INDEX_CACHE_PATH)


def get_result_weight(
    logic_pattern: re.Pattern[str],
    result: JMDictResult,
    kana_logic_pattern: re.Pattern[str] | None = None,
) -> Any | None:
    """A sort key for a result, higher first, or None when the result
    doesn't match. Readings that match kana_logic_pattern (the kana
    spelling of a romaji phrase) rank first, then common words, then
    short ones."""
    by_kana = kana_logic_pattern is not None and any(
        kana_logic_pattern.search(reading) for reading in result.readings
    )
    subjects = [
        *result.kanji,
        *result.readings,
        *(meaning for sense in result.senses for meaning in sense.meanings),
    ]
    if not by_kana and not any(logic_pattern.search(s) for s in subjects):
        return None
    shortest = min((len(reading) for reading in result.readings), default=0)
    return (by_kana, result.common, -shortest)


class JMDictEngine(BaseEngine[JMDictResult]):
    """JMdict, the Japanese-English dictionary edict2 was made from.

    Downloads JMdict once and turns it into a JSONL index, one entry per
    line. A lookup first picks the lines the phrase occurs in at all, and
    only parses those to match it against the words and meanings.
    Romaji alone also searches the readings: taberu finds 食べる.
    """

    names = ["jmdict", "edict"]

    def lookup_phrase(
        self, args: argparse.Namespace, phrase: str
    ) -> Iterable[JMDictResult]:
        create_jmdict_index_if_needed()

        physical_phrase = phrase.lstrip("^").rstrip("$")
        kana_logic_pattern: re.Pattern[str] | None = None
        if kana_phrase := kana_pattern(phrase):
            kana_logic_pattern = re.compile(kana_phrase)
            physical_phrase += "|" + kana_phrase.lstrip("^").rstrip("$")
        physical_pattern = re.compile(physical_phrase, flags=re.I)
        logic_pattern = re.compile(phrase, flags=re.I)

        results: list[tuple[JMDictResult, Any]] = []
        with INDEX_CACHE_PATH.open() as handle:
            for line in handle:
                if not physical_pattern.search(line):
                    continue
                result = entry_from_line(line)
                weight = get_result_weight(
                    logic_pattern, result, kana_logic_pattern
                )
                if weight is not None:
                    results.append((result, weight))

        results.sort(key=lambda item: item[1], reverse=True)
        return [result for result, _ in results]

    def print_results(
        self, results: Iterable[JMDictResult], file: IO[str]
    ) -> None:
        for result in results:
            words = ", ".join(result.kanji)
            readings = ", ".join(result.readings)
            heading = f"{words} ({readings})" if words else readings
            common = " common" if result.common else ""
            print(
                f"{COLOR_HIGHLIGHT}{heading}{COLOR_RESET}{common}", file=file
            )

            for number, sense in enumerate(result.senses, start=1):
                # JMdict lists the part of speech only where it changes
                tags = [
                    *sense.parts_of_speech,
                    *sense.miscellaneous,
                    *sense.fields,
                ]
                line = f"{number}. "
                if tags:
                    line += f"({', '.join(tags)}) "
                line += "; ".join(sense.meanings)
                if sense.information:
                    line += f" [{sense.information}]"
                print(line, file=file)
            print(file=file)
