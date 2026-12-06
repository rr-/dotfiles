"""JSON over HTTPS for adapters: one injectable function, a deadline, no logs.

Tests hand a Client a fake request function, so no test reaches the
network. Tokens travel in headers only; errors name the host and status,
never a header.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from ..model import TrackError

# (method, url, headers, body, timeout) -> (status, headers, parsed JSON)
Request = Callable[
    [str, str, dict[str, str], bytes | None, float],
    tuple[int, dict[str, str], Any],
]


def urllib_request(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, dict[str, str], Any]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return (
                response.status,
                {k.lower(): v for k, v in response.headers.items()},
                json.loads(raw) if raw else None,
            )
    except urllib.error.HTTPError as error:
        return (
            error.code,
            {k.lower(): v for k, v in (error.headers or {}).items()},
            None,
        )
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        host = urllib.parse.urlsplit(url).netloc
        reason = getattr(error, "reason", error)
        raise TrackError(f"{host} unreachable: {reason}") from None
    except ValueError:
        host = urllib.parse.urlsplit(url).netloc
        raise TrackError(f"{host}: the answer is not JSON") from None


class Client:
    def __init__(
        self,
        headers: dict[str, str],
        request: Request | None = None,
        deadline: float | None = None,
        timeout: float = 20,
    ) -> None:
        self.headers = {"Accept": "application/json", **headers}
        self.request = request or urllib_request
        self.deadline = deadline
        self.timeout = timeout

    def call(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        body: Any = None,
        missing_ok: bool = False,
    ) -> tuple[dict[str, str], Any]:
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        timeout = self.timeout
        if self.deadline is not None:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise TrackError("out of time")
            timeout = min(timeout, left)
        headers = dict(self.headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        status, answer_headers, answer = self.request(
            method, url, headers, data, timeout
        )
        host = urllib.parse.urlsplit(url).netloc
        if status in (401, 403) and not missing_ok:
            raise TrackError(
                f"{host}: HTTP {status}, the token is expired or lacks access"
            )
        if status in (403, 404) and missing_ok:
            return answer_headers, None
        if status >= 400:
            path = urllib.parse.urlsplit(url).path
            raise TrackError(f"{host}{path}: HTTP {status}")
        return answer_headers, answer

    def get(
        self, url: str, params: dict[str, Any] | None = None, missing_ok: bool = False
    ) -> Any:
        return self.call("GET", url, params, missing_ok=missing_ok)[1]

    def post(self, url: str, body: Any) -> Any:
        return self.call("POST", url, body=body)[1]
