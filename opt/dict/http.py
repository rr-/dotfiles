"""HTTP utilities: every engine goes through get()."""

from typing import IO, Any

import requests
from tqdm import tqdm

# a current browser; sites that scrape-proof themselves turn away old ones
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:145.0) Gecko/20100101 Firefox/145.0"
)
# seconds to connect, and to wait between bytes, before giving up
TIMEOUT = (10, 30)


class FetchError(Exception):
    """A lookup that failed in a way worth one line, not a traceback."""


def get(
    url: str,
    params: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
    stream: bool = False,
    allow_404: bool = False,
) -> requests.Response:
    """GET a URL with a timeout and a browser User-Agent, turning network
    trouble and error statuses into FetchError. With allow_404 a 404 comes
    back as is, for sites where it means "no such word"."""
    try:
        response = requests.get(
            url,
            params=params,
            headers={"User-Agent": USER_AGENT, **(headers or {})},
            timeout=TIMEOUT,
            stream=stream,
        )
    except requests.Timeout:
        raise FetchError(f"{_host(url)} timed out") from None
    except requests.exceptions.SSLError:
        raise FetchError(f"{_host(url)} has a bad certificate") from None
    except requests.ConnectionError:
        raise FetchError(f"can't reach {_host(url)}") from None
    if response.status_code == 404 and allow_404:
        return response
    if not response.ok:
        raise FetchError(
            f"{_host(url)} answered {response.status_code} {response.reason}"
        )
    return response


def _host(url: str) -> str:
    return requests.utils.urlparse(url).netloc or url


def download(url: str, description: str, handle: IO[bytes]) -> None:
    """Download a URL to a stream, showing a progress bar."""
    response = get(url, stream=True)
    total_size_in_bytes = int(response.headers.get("Content-Length", 0))
    with tqdm(
        desc=description,
        total=total_size_in_bytes,
        unit="iB",
        unit_scale=True,
    ) as progress_bar:
        for data in response.iter_content(1024):
            progress_bar.update(len(data))
            handle.write(data)
