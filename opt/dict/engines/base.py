"""Definition of the BaseEngine."""

import argparse
from collections.abc import Iterable
from typing import IO


class BaseEngine[TResult]:
    """Base dictionary engine."""

    names: list[str] = NotImplemented

    @property
    def primary_name(self) -> str:
        """Return the primary name of this engine."""
        return self.names[0]

    @staticmethod
    def decorate_arg_parser(parser: argparse.ArgumentParser) -> None:
        """Add optional new arguments to the main argument parser."""

    def lookup_phrase(
        self, args: argparse.Namespace, phrase: str
    ) -> Iterable[TResult]:
        """Look up the given phrase in the given dictionary."""
        raise NotImplementedError("not implemented")  # pragma: no cover

    def print_results(self, results: Iterable[TResult], file: IO[str]) -> None:
        """Print the results to the given file."""
        raise NotImplementedError("not implemented")  # pragma: no cover
