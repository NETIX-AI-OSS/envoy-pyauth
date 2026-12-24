"""Expiring links to static-service files.

A stored link is ``https://static.<domain>/api/file/<key>``. What a caller receives carries a token in front of that
path, ``https://static.<domain>/s/<token>/api/file/<key>``, so the end of the URL (file name and extension, which
clients parse) does not change. The token is ``<key id>-<expiry, hex>-<HMAC>`` and covers exactly one file key.

Services that return links add ``FileLinkMiddleware``; static-service checks the token with ``link_expiry``. Without
``FILE_LINK_KEYS`` nothing is signed and links pass through unchanged.
"""

import base64
import binascii
import hashlib
import hmac
import io
import logging
import os
import re
import time
from functools import lru_cache
from typing import Any
from urllib.parse import unquote

from django.http import HttpRequest, HttpResponseBase
from django.utils.deprecation import MiddlewareMixin

logger = logging.getLogger(__name__)

# Every service must use the same lifetimes: a link is then identical wherever it was signed on the same day.
API_LINK_DAYS = 3
DOCUMENT_LINK_DAYS = 30

_DAY = 86400
_MIN_KEY_BYTES = 32
# Larger multipart bodies are file uploads; Django spools those to disk, so they are not read into memory here.
_MAX_MULTIPART_BYTES = 2_621_440
_CONTEXT = "netix-file-link:v1"
_TOKEN = r"[A-Za-z0-9]{1,16}-[0-9a-f]{8,10}-[A-Za-z0-9_-]{22}"
_TOKEN_RE = re.compile(r"([A-Za-z0-9]{1,16})-([0-9a-f]{8,10})-([A-Za-z0-9_-]{22})", re.ASCII)
# Keys are percent-encoded by static-service; a trailing dot belongs to the sentence around the link.
_LINK_RE = re.compile(
    rf"(https?://static\.[A-Za-z0-9.-]+(?::[0-9]{{1,5}})?)(?:/s/{_TOKEN})?"
    r"/api/file/([A-Za-z0-9._~%-]*[A-Za-z0-9_~%-])".encode()
)
_SIGNED_PART_RE = re.compile(rf"(/|%2[Ff])s\1{_TOKEN}(?=\1api\1file\1)".encode())
# <service>, <service>.<namespace>, <service>.<namespace>.svc[.cluster.local]
_IN_CLUSTER_HOST_RE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+(\.svc(\.cluster\.local)?)?)?", re.ASCII)


@lru_cache(maxsize=4)
def _parse_keys(value: str) -> tuple[tuple[str, bytes], ...]:
    keys = []
    for entry in filter(None, (part.strip() for part in value.split(","))):
        key_id, _, encoded = entry.partition(":")
        try:
            secret = base64.b64decode(encoded, validate=True)
        except binascii.Error, ValueError:
            secret = b""
        if not re.fullmatch(r"[A-Za-z0-9]{1,16}", key_id) or len(secret) < _MIN_KEY_BYTES:
            logger.error("FILE_LINK_KEYS: ignored an entry that is not <id>:<base64 of at least 32 bytes>")
            continue
        keys.append((key_id, secret))
    return tuple(keys)


def _keys() -> tuple[tuple[str, bytes], ...]:
    """``FILE_LINK_KEYS`` is ``<id>:<base64>[,...]``: the first key signs, every listed key verifies."""
    return _parse_keys(os.environ.get("FILE_LINK_KEYS", ""))


def _signature(secret: bytes, key_id: str, expiry: str, file_key: str) -> str:
    message = f"{_CONTEXT}:{key_id}:{expiry}:{file_key}".encode()
    digest = hmac.digest(secret, message, hashlib.sha256)
    return base64.urlsafe_b64encode(digest[:16]).rstrip(b"=").decode()


def _sign(content: bytes, days: int) -> bytes:
    keys = _keys()
    if not keys or b"/api/file/" not in content:
        return content
    key_id, secret = keys[0]
    # Rounded up to a UTC day, so a link stays the same all day and browsers can cache the file.
    expiry = f"{(int(time.time()) // _DAY + days + 1) * _DAY:08x}"

    def replace(match: re.Match[bytes]) -> bytes:
        raw_key = match[2].decode()
        token = f"{key_id}-{expiry}-{_signature(secret, key_id, expiry, unquote(raw_key))}"
        return match[1] + f"/s/{token}/api/file/{raw_key}".encode()

    return _LINK_RE.sub(replace, content)


def _strip(content: bytes) -> bytes:
    if b"/api/file/" not in content and b"%2Fapi%2Ffile%2F" not in content and b"%2fapi%2ffile%2f" not in content:
        return content
    return _SIGNED_PART_RE.sub(b"", content)


def sign_links(text: str, *, days: int = API_LINK_DAYS) -> str:
    """*text* with every static-service file link signed for *days* to *days* + 1 days, replacing an older token."""
    return _sign(text.encode(), days).decode()


def strip_links(text: str) -> str:
    """*text* with every signed file link turned back into the plain link that is stored."""
    return _strip(text.encode()).decode()


def link_expiry(token: str, file_key: str) -> int | None:
    """The Unix time until which *token* opens *file_key* (decoded), or None when the token was not issued for it.

    The caller compares the result with the clock, so an expired link can be told apart from a forged one.
    """
    match = _TOKEN_RE.fullmatch(token)
    if match is None:
        return None
    key_id, expiry, signature = match.groups()
    for known_id, secret in _keys():
        if known_id == key_id and hmac.compare_digest(_signature(secret, key_id, expiry, file_key), signature):
            return int(expiry, 16)
    return None


def _media_type(header: str) -> str:
    return header.partition(";")[0].strip().lower()


def _is_json(media_type: str) -> bool:
    return media_type == "application/json" or media_type.endswith("+json")


def _from_inside_cluster(request: HttpRequest) -> bool:
    host = str(request.META.get("HTTP_HOST", "")).partition(":")[0].lower()
    return _IN_CLUSTER_HOST_RE.fullmatch(host) is not None


def _is_signed_in(request: HttpRequest) -> bool:
    if getattr(request, "envoy", None):
        return True
    return bool(getattr(getattr(request, "user", None), "is_authenticated", False))


class FileLinkMiddleware(MiddlewareMixin):
    """Sign file links in JSON and CSV answers to signed-in outside callers; strip tokens from what callers send.

    Stored rows therefore keep the plain link. In-cluster callers get plain links, and an answer to a caller who is
    not signed in is never signed: it could echo a link the caller sent. A public endpoint that has to return a file
    link signs that value itself with ``sign_links``. Streaming answers pass through untouched. List this middleware
    last, inside anything that compresses, caches or tags answers. A token that reaches storage another way (a bulk
    import, a large multipart body) does no harm to readers: signing replaces it with a fresh one.
    """

    def process_request(self, request: HttpRequest) -> None:
        query = request.META.get("QUERY_STRING", "")
        if "file" in query:
            stripped = strip_links(query)
            if stripped != query:
                request.META["QUERY_STRING"] = stripped
                request.__dict__.pop("GET", None)

        media_type = _media_type(request.META.get("CONTENT_TYPE", ""))
        is_small_multipart = (
            media_type == "multipart/form-data" and 0 < _content_length(request) <= _MAX_MULTIPART_BYTES
        )
        if is_small_multipart or _is_json(media_type) or media_type == "application/x-www-form-urlencoded":
            _strip_body(request)

    def process_response(self, request: HttpRequest, response: HttpResponseBase) -> HttpResponseBase:
        media_type = _media_type(response.get("Content-Type", ""))
        is_json = _is_json(media_type)
        if response.streaming or not (is_json or media_type == "text/csv"):
            return response
        content = response.content  # type: ignore[attr-defined]
        if b"/api/file/" not in content or _from_inside_cluster(request) or not _is_signed_in(request):
            return response
        signed = _sign(content, API_LINK_DAYS if is_json else DOCUMENT_LINK_DAYS)
        if signed != content:
            response.content = signed  # type: ignore[attr-defined]
            if response.has_header("Content-Length"):
                response["Content-Length"] = str(len(signed))
        return response


def _content_length(request: HttpRequest) -> int:
    try:
        return int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        return 0


def _strip_body(request: Any) -> None:
    """Rewrite the unread body; the stream is put back so later readers and Django's size limits work as before."""
    already_read = hasattr(request, "_body")
    if not already_read and getattr(request, "_read_started", False):
        return
    content = request._body if already_read else request.read()
    stripped = _strip(content)
    if already_read:
        if stripped == content:
            return
        request._body = stripped
    request._stream = io.BytesIO(stripped)
    request._read_started = False
    if stripped != content:
        request.META["CONTENT_LENGTH"] = str(len(stripped))
