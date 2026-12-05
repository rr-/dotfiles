"""Turn a romaji search phrase into a pattern that matches kana."""

import re

_VOWELS = "aiueo"

# Hepburn, kunrei and the spellings IMEs accept, to hiragana.
_SYLLABLES = {
    "a": "あ",
    "i": "い",
    "u": "う",
    "e": "え",
    "o": "お",
    "ka": "か",
    "ki": "き",
    "ku": "く",
    "ke": "け",
    "ko": "こ",
    "ga": "が",
    "gi": "ぎ",
    "gu": "ぐ",
    "ge": "げ",
    "go": "ご",
    "sa": "さ",
    "shi": "し",
    "si": "し",
    "su": "す",
    "se": "せ",
    "so": "そ",
    "za": "ざ",
    "ji": "じ",
    "zi": "じ",
    "zu": "ず",
    "ze": "ぜ",
    "zo": "ぞ",
    "ta": "た",
    "chi": "ち",
    "ti": "ち",
    "tsu": "つ",
    "tu": "つ",
    "te": "て",
    "to": "と",
    "da": "だ",
    "di": "ぢ",
    "du": "づ",
    "de": "で",
    "do": "ど",
    "na": "な",
    "ni": "に",
    "nu": "ぬ",
    "ne": "ね",
    "no": "の",
    "ha": "は",
    "hi": "ひ",
    "fu": "ふ",
    "hu": "ふ",
    "he": "へ",
    "ho": "ほ",
    "ba": "ば",
    "bi": "び",
    "bu": "ぶ",
    "be": "べ",
    "bo": "ぼ",
    "pa": "ぱ",
    "pi": "ぴ",
    "pu": "ぷ",
    "pe": "ぺ",
    "po": "ぽ",
    "ma": "ま",
    "mi": "み",
    "mu": "む",
    "me": "め",
    "mo": "も",
    "ya": "や",
    "yu": "ゆ",
    "yo": "よ",
    "ra": "ら",
    "ri": "り",
    "ru": "る",
    "re": "れ",
    "ro": "ろ",
    "wa": "わ",
    "wo": "を",
    "vu": "ゔ",
    "fa": "ふぁ",
    "fi": "ふぃ",
    "fe": "ふぇ",
    "fo": "ふぉ",
    "she": "しぇ",
    "je": "じぇ",
    "che": "ちぇ",
}
for _row, _kana in {
    "k": "き",
    "g": "ぎ",
    "n": "に",
    "h": "ひ",
    "b": "び",
    "p": "ぴ",
    "m": "み",
    "r": "り",
}.items():
    for _v, _small in zip("auo", "ゃゅょ", strict=False):
        _SYLLABLES[f"{_row}y{_v}"] = _kana + _small
for _prefixes, _kana in [
    (["sh", "sy"], "し"),
    (["j", "jy", "zy"], "じ"),
    (["ch", "ty", "cy"], "ち"),
    (["dy"], "ぢ"),
]:
    for _prefix in _prefixes:
        for _v, _small in zip("auo", "ゃゅょ", strict=False):
            _SYLLABLES[f"{_prefix}{_v}"] = _kana + _small

_LONGEST = max(map(len, _SYLLABLES))
_MACRONS = str.maketrans(
    {"ā": "aa", "ī": "ii", "ū": "uu", "ē": "ei", "ō": "ou"}
)
_ROMAJI = re.compile(r"^(\^?)([a-zāīūēō']+)(\$?)$")
_KATAKANA_OFFSET = ord("ア") - ord("あ")


def _tokens(romaji: str) -> list[tuple[str, str]] | None:
    """Split romaji into (hiragana, vowel) syllables; None if it isn't
    romaji. The vowel is the one the syllable ends in, empty for ん and っ.
    """
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(romaji):
        rest = romaji[i:]
        if rest[0] == "n" and (len(rest) == 1 or rest[1] not in _VOWELS + "y"):
            out.append(("ん", ""))
            i += 2 if rest[1:2] == "'" else 1
            continue
        if len(rest) > 1 and rest[0] == rest[1] and rest[0] not in _VOWELS:
            out.append(("っ", ""))
            i += 1
            continue
        if rest.startswith("tch"):
            out.append(("っ", ""))
            i += 1
            continue
        for size in range(min(_LONGEST, len(rest)), 0, -1):
            kana = _SYLLABLES.get(rest[:size])
            if kana:
                out.append((kana, rest[size - 1]))
                i += size
                break
        else:
            return None
    return out


def _katakana(hiragana: str) -> str:
    return "".join(
        chr(ord(c) + _KATAKANA_OFFSET) if "ぁ" <= c <= "ゖ" else c
        for c in hiragana
    )


def _lengthens(previous: str, vowel_kana: str) -> bool:
    """Whether a bare vowel after a syllable ending in `previous` is a
    long vowel, written ー in katakana (koohii, toukyou, sensei)."""
    return previous != "" and (
        _SYLLABLES[previous] == vowel_kana
        or (previous == "o" and vowel_kana == "う")
        or (previous == "e" and vowel_kana == "い")
    )


def kana_pattern(phrase: str) -> str | None:
    """A regex matching the kana spelling of a romaji phrase, in hiragana
    or katakana, keeping its ^ and $ anchors; None if the phrase is not
    plain romaji (it holds kana, spaces, digits or regex syntax, or has
    letters no syllable explains, like "table")."""
    match = _ROMAJI.match(phrase.lower().translate(_MACRONS))
    if not match:
        return None
    start, romaji, end = match.groups()
    tokens = _tokens(romaji)
    if not tokens:
        return None
    hiragana = "".join(kana for kana, _ in tokens)
    katakana = []
    previous = ""
    for kana, vowel in tokens:
        if vowel == kana_vowel(kana) and _lengthens(previous, kana):
            katakana.append(f"(?:ー|{_katakana(kana)})")
        else:
            katakana.append(re.escape(_katakana(kana)))
        previous = vowel
    return f"{start}(?:{re.escape(hiragana)}|{''.join(katakana)}){end}"


def kana_vowel(kana: str) -> str:
    """The romaji vowel a bare vowel kana stands for, else empty."""
    return {"あ": "a", "い": "i", "う": "u", "え": "e", "お": "o"}.get(
        kana, ""
    )
