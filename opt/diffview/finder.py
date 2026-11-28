"""Fuzzy matching of file paths, for the file finder."""


def score(query: str, path: str) -> tuple | None:
    """How well the path matches, lower is better, or None for no match.
    The letters of the query come in order, ignoring case and spaces;
    fewer breaks between them win, then a match that ends in the file's
    name, then a shorter path."""
    query = query.replace(" ", "").lower()
    low = path.lower()
    name_at = low.rfind("/") + 1
    # From the end, so the match lands as far right as it can: in the
    # file's name rather than in a directory that shares its letters.
    at = len(low)
    hits = []
    for ch in reversed(query):
        at = low.rfind(ch, 0, at)
        if at < 0:
            return None
        hits.append(at)
    hits.reverse()
    breaks = sum(1 for a, b in zip(hits, hits[1:]) if b != a + 1)
    in_name = not hits or hits[-1] >= name_at
    return (breaks, not in_name, len(path))


def rank(query: str, paths: list[str]) -> list[int]:
    """The indexes of the paths that match, best first."""
    scored = [(s, i) for i, p in enumerate(paths) if (s := score(query, p))]
    return [i for _, i in sorted(scored)]
