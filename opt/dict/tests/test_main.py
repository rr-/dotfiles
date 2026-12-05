"""Tests for the dict.__main__ module."""

import argparse
import io
from collections.abc import Iterable
from typing import IO
from unittest.mock import patch

import pytest

from dict.__main__ import main, parse_args
from dict.engines import BaseEngine


class DummyEngine(BaseEngine[str]):
    """A dummy dictionary engine."""

    names = ["dummy-engine"]

    @staticmethod
    def decorate_arg_parser(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("-p", "--pass", action="store_true", required=True)
        parser.add_argument("-t", "--test", action="store_true")

    def lookup_phrase(
        self, args: argparse.Namespace, phrase: str
    ) -> Iterable[str]:
        if phrase:
            yield "".join(reversed(phrase))

    def print_results(self, results: Iterable[str], file: IO[str]) -> None:
        for result in results:
            print(result, file=file)


def test_parse_args_no_engine(capsys) -> None:
    """Test decorating parse_args – missing engine."""
    with pytest.raises(SystemExit):
        parse_args([])
    assert "required: -e/--engine" in capsys.readouterr().err


def test_parse_args_no_engine_help(capsys) -> None:
    """Test decorating parse_args – help requested."""
    with pytest.raises(SystemExit):
        parse_args(["-h"])
    stdout = capsys.readouterr().out
    assert "usage" in stdout
    assert "required: -e/--engine" not in stdout


def test_parse_args_required_arg_missing(capsys) -> None:
    """Test decorating parse_args – required argument missing."""
    with pytest.raises(SystemExit):
        parse_args(["-e", "dummy-engine"])
    assert "required: -p/--pass" in capsys.readouterr().err


def test_parse_args_required_arg_missing_help(capsys) -> None:
    """Test decorating parse_args – required argument missing, help
    requested.
    """
    with pytest.raises(SystemExit):
        parse_args(["-e", "dummy-engine", "-h"])
    stdout = capsys.readouterr().out
    assert "usage" in stdout
    assert "--pass" in stdout


def test_parse_args_optional_arg_missing() -> None:
    """Test decorating parse_args – optional argument missing."""
    args = parse_args(["-e", "dummy-engine", "-p"])
    assert isinstance(args.engine, DummyEngine)
    assert args.test is False


def test_parse_args_optional_args_provided() -> None:
    """Test decorating parse_args – optional argument provided."""
    args = parse_args(["-e", "dummy-engine", "-p", "--test"])
    assert isinstance(args.engine, DummyEngine)
    assert args.test is True


def test_main_without_pager(capsys) -> None:
    """Test the main routine without the pager."""
    main(["-e", "dummy-engine", "--no-pager", "-p", "test"])
    assert capsys.readouterr().out == "tset\n"


def test_main_with_pager() -> None:
    """Test the main routine with the pager."""
    with (
        patch("sys.stdout.isatty", return_value=True),
        patch("dict.__main__.pager") as fake_pager,
    ):
        main(["-e", "dummy-engine", "-p", "test"])
        fake_pager.assert_called_once_with("tset\n")


def test_main_no_results(capsys) -> None:
    """Test the main routine without the pager."""
    main(["-e", "dummy-engine", "--no-pager", "-p", ""])
    assert "no results" in capsys.readouterr().out


def test_main_interactive_mode(monkeypatch, capsys) -> None:
    """Test the main routine in interactive mode."""
    monkeypatch.setattr("sys.stdin", io.StringIO("test\n"))
    main(["-e", "dummy-engine", "--no-pager", "-p"])
    assert "tset\n" in capsys.readouterr().out


# BaseEngine.__subclasses__() holds weak references: keep the fakes alive
_FAKE_ENGINES: list[type] = []


def _lookup(results: list[str]) -> list[str]:
    """An engine returning results, under a name of its own."""

    class FakeEngine(BaseEngine[str]):
        names = [f"fake-pager-{len(_FAKE_ENGINES)}"]

        def lookup_phrase(self, args, phrase):
            return results

        def print_results(self, results, file):
            for result in results:
                print(result, file=file)

    _FAKE_ENGINES.append(FakeEngine)
    return FakeEngine.names


def test_no_results_never_pages(capsys) -> None:
    """'no results' is printed directly, even on a terminal."""
    names = _lookup([])
    with (
        patch("sys.stdout.isatty", return_value=True),
        patch("dict.__main__.pager") as fake_pager,
    ):
        main(["-e", names[0], "word"])
    fake_pager.assert_not_called()
    assert "no results" in capsys.readouterr().out


def test_pipe_never_pages(capsys) -> None:
    """Output that isn't a terminal is printed, like git."""
    names = _lookup(["meaning"])
    with (
        patch("sys.stdout.isatty", return_value=False),
        patch("dict.__main__.pager") as fake_pager,
    ):
        main(["-e", names[0], "word"])
    fake_pager.assert_not_called()
    assert capsys.readouterr().out == "meaning\n"


def test_terminal_pages_with_frx() -> None:
    """On a terminal the pager gets the text, with LESS=FRX by default."""
    names = _lookup(["meaning"])
    with (
        patch("sys.stdout.isatty", return_value=True),
        patch.dict("os.environ", {}, clear=True),
        patch("subprocess.Popen") as fake_popen,
    ):
        fake_popen.return_value.stdin = None
        main(["-e", names[0], "word"])
    command = fake_popen.call_args
    assert command.args[0] == "less"
    assert command.kwargs["env"]["LESS"] == "FRX"


def test_fetch_error_is_one_line(capsys) -> None:
    """Network trouble prints one red line on stderr and exits with 1."""
    from dict.http import FetchError

    class FailingEngine(BaseEngine[str]):
        names = ["fake-failing"]

        def lookup_phrase(self, args, phrase):
            raise FetchError("example.com answered 403 Forbidden")

    _FAKE_ENGINES.append(FailingEngine)
    assert main(["-e", "fake-failing", "-N", "word"]) == 1
    captured = capsys.readouterr()
    assert "fake-failing: example.com answered 403 Forbidden" in captured.err
    assert captured.out == ""
