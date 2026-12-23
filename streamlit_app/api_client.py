"""Thin HTTP client for the SQL agent API (directly or through Kong)."""
import json
import os
from typing import Iterator
import requests
from dotenv import load_dotenv

load_dotenv()

API_BASE = os.getenv("API_BASE", "http://localhost:8000/api").rstrip("/")
API_KEY = os.getenv("API_KEY", "")
HEADERS = {"X-API-Key": API_KEY} if API_KEY else {}


class ApiError(Exception):
    def __init__(self, status: int | None, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after

    @property
    def friendly(self) -> str:
        if self.status is None:
            return "Can't reach the API. Check that the backend (and Kong, if used) is running."
        if self.status == 429:
            wait = f" Try again in {self.retry_after}s." if self.retry_after else " Try again shortly."
            return "You're sending questions faster than the rate limit allows." + wait
        if self.status == 401:
            return "The API rejected this app's key. Check API_KEY in the UI's environment."
        if self.status == 422:
            return f"The question couldn't be processed: {self}"
        if self.status in (502, 503):
            return f"A backend service is unavailable: {self}"
        if self.status == 504:
            return "The agent took too long to answer. Try a simpler or more specific question."
        return f"Something went wrong ({self.status}): {self}"


def _raise_for(resp: requests.Response) -> None:
    if resp.ok:
        return
    try:
        body = resp.json()
        detail = body.get("detail") or body.get("message") or resp.text
    except ValueError:
        detail = resp.text
    if isinstance(detail, list):   # FastAPI validation errors
        detail = "; ".join(d.get("msg", str(d)) for d in detail)
    retry = resp.headers.get("Retry-After")
    raise ApiError(resp.status_code, str(detail).strip(), int(retry) if retry and retry.isdigit() else None)


def _get(path: str, timeout: float = 5) -> dict:
    try:
        resp = requests.get(f"{API_BASE}{path}", headers=HEADERS, timeout=timeout)
    except requests.RequestException as e:
        raise ApiError(None, str(e)) from e
    if path == "/ready" and resp.status_code == 503:
        return resp.json()           # not-ready is a valid answer, not an error
    _raise_for(resp)
    return resp.json()


def get_info() -> dict:
    return _get("/info")


def get_ready() -> dict:
    return _get("/ready")


def get_schema() -> dict:
    return _get("/schema")


def stream_query(question: str, max_attempts: int) -> Iterator[dict]:
    """Yield SSE payloads: {"type": "step"|"result"|"done", ...}."""
    try:
        resp = requests.post(
            f"{API_BASE}/query/stream",
            json={"question": question, "max_attempts": max_attempts},
            headers=HEADERS,
            stream=True,
            timeout=(5, 360),
        )
    except requests.RequestException as e:
        raise ApiError(None, str(e)) from e

    with resp:
        _raise_for(resp)
        try:
            # iter_lines reassembles lines split across network chunks
            for line in resp.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data: "):
                    continue
                try:
                    payload = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
                yield payload
                if payload.get("type") == "done":
                    return
        except requests.RequestException as e:
            raise ApiError(None, f"Connection lost: {e}") from e
