"""Test the shared HTTP helper."""

from unittest.mock import Mock, patch

import pytest
import requests

from dict.http import TIMEOUT, USER_AGENT, FetchError, get


def _response(status: int) -> Mock:
    return Mock(status_code=status, ok=status < 400, reason="Reason")


def test_get_sends_timeout_and_user_agent() -> None:
    with patch("requests.get", return_value=_response(200)) as fake_get:
        get("https://example.com/", {"q": "x"})
    assert fake_get.call_args.kwargs["timeout"] == TIMEOUT
    assert fake_get.call_args.kwargs["headers"]["User-Agent"] == USER_AGENT
    assert fake_get.call_args.kwargs["params"] == {"q": "x"}


def test_get_error_status() -> None:
    with patch("requests.get", return_value=_response(403)):
        with pytest.raises(FetchError, match="example.com answered 403"):
            get("https://example.com/x")


def test_get_404() -> None:
    with patch("requests.get", return_value=_response(404)):
        with pytest.raises(FetchError):
            get("https://example.com/x")
        assert get("https://example.com/x", allow_404=True).status_code == 404


@pytest.mark.parametrize(
    "error,message",
    [
        (requests.Timeout(), "example.com timed out"),
        (requests.ConnectionError(), "can't reach example.com"),
        (
            requests.exceptions.SSLError(),
            "example.com has a bad certificate",
        ),
    ],
)
def test_get_network_trouble(error: Exception, message: str) -> None:
    with patch("requests.get", side_effect=error):
        with pytest.raises(FetchError, match=message):
            get("https://example.com/x")
