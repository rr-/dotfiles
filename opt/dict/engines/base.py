"""Definition of the BaseEngine."""

import argparse
from collections.abc import Iterable
from typing import IO, Any, ClassVar


class BaseEngine[TResult]:
    """Base dictionary engine. Subclasses register themselves under their
    names, so defining one is all it takes to add an engine."""

    names: list[str] = NotImplemented
    registry: ClassVar[dict[str, type["BaseEngine[Any]"]]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.names is NotImplemented:
            return
        for name in cls.names:
            if name in BaseEngine.registry:
                taken_by = BaseEngine.registry[name].__name__
                raise ValueError(
                    f"engine name {name!r} is taken by {taken_by}"
                )
            BaseEngine.registry[name] = cls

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
