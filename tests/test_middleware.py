import base64
import json
from types import SimpleNamespace

import pytest
import requests
from django.core import signing

from envoy_pyauth import middleware
from envoy_pyauth.decorator import envoy_auth_exempt


class DummyCache:
    def __init__(self, value=None):
        self.value = value
        self.set_calls = []

    def get(self, key):
        return self.value

    def set(self, key, value, timeout):
        self.set_calls.append((key, value, timeout))


def _resp(status=200, data=None, *, json_error=False):
    def _json():
        if json_error:
            raise requests.exceptions.JSONDecodeError("bad json", "", 0)
        return data

    return SimpleNamespace(status_code=status, json=_json)


def _jwt(payload):
    segment = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"header.{segment}.signature"


def test_process_view_authorization_exemptions_and_fail_closed(monkeypatch):
    resolved = []
    monkeypatch.setenv("USER_SVC_AUTH", "Bearer shared-service-secret")
    monkeypatch.setenv("DJANGO_DEBUG", "TRUE")
    auth = middleware.AuthorizationMiddleware(lambda req: None)

    @envoy_auth_exempt
    def exempt_fn(req):
        return None

    @envoy_auth_exempt
    class ExemptView:
        pass

    meta = {"HTTP_AUTHORIZATION": "Bearer caller"}
    monkeypatch.setattr(middleware, "_resolve", lambda h: resolved.append(h) or {"organization": 7})
    for req, view, expected in [
        (SimpleNamespace(META={}), lambda req: None, None),
        (SimpleNamespace(META=meta, envoy={"organization": 1}), exempt_fn, None),
        (SimpleNamespace(META=meta, envoy={"organization": 1}), SimpleNamespace(cls=ExemptView), None),
        (SimpleNamespace(META=meta), lambda req: None, {"organization": 7}),
    ]:
        auth.process_view(req, view)
        assert req.envoy == expected
    assert resolved == ["Bearer caller"]

    monkeypatch.setattr(middleware, "_resolve", lambda h: (_ for _ in ()).throw(RuntimeError("boom")))
    failing = SimpleNamespace(META=meta, envoy={"organization": 1})
    auth.process_view(failing, lambda req: None)
    assert failing.envoy is None


def test_resolve_caching_and_api_key_exchange(monkeypatch):
    cached = {"organization": 4, "permissions": ["read"]}
    entry = middleware._seal(middleware._cache_key("Bearer cached"), cached, 30)
    monkeypatch.setattr(middleware, "cache", DummyCache(value=entry))
    monkeypatch.setattr(middleware, "_fetch_me", lambda h: (_ for _ in ()).throw(AssertionError("unexpected fetch")))
    assert middleware._resolve("Bearer cached") == cached

    miss_cache = DummyCache()
    payload = {"organization": 7, "permissions": ["asset-view"]}
    monkeypatch.setattr(middleware, "cache", miss_cache)
    monkeypatch.setattr(middleware, "_CACHE_TTL", 3600)
    monkeypatch.setattr(middleware, "_fetch_me", lambda h: payload)
    monkeypatch.setattr(middleware.time, "time", lambda: 1000)
    assert middleware._resolve("Bearer opaque-token") == payload
    assert miss_cache.set_calls[-1][2] == 30

    miss_cache.set_calls.clear()
    assert middleware._resolve(f"Bearer {_jwt({'exp': 999})}") == payload
    assert miss_cache.set_calls == []

    calls = []
    exchanged = {"organization": 9, "permissions": ["read"]}
    monkeypatch.setattr(middleware, "_exchange_haystack_key", lambda raw: "exchanged" if raw == "raw-key" else None)
    monkeypatch.setattr(
        middleware, "_fetch_me", lambda h: calls.append(h) or (exchanged if h == "Bearer exchanged" else None)
    )
    assert middleware._resolve("api raw-key") == exchanged
    assert calls == ["api raw-key", "Bearer exchanged"]
    assert miss_cache.set_calls[0][0] == middleware._cache_key("api raw-key")
    assert middleware._resolve("api bad-key") is None


def test_a_cached_identity_that_does_not_verify_is_resolved_again(monkeypatch):
    real = {"organization": 7, "permissions": ["asset-view"]}
    other = {"organization": 1, "permissions": ["everything"]}
    key = middleware._cache_key("Bearer caller")
    monkeypatch.setattr(middleware, "_fetch_me", lambda h: real)
    sealed = middleware._seal(key, other, 30)
    for entry in (
        other,
        json.dumps(other),
        sealed[:-1] + ("A" if sealed[-1] != "A" else "B"),
        middleware._seal(middleware._cache_key("Bearer someone-else"), other, 30),
        middleware._seal(key, other, -1),
        middleware._seal(key, {"organization": None, "permissions": []}, 30),
        signing.dumps(["not", "sealed"], salt=key),
        signing.dumps(other, salt=key, key="another-secret"),
    ):
        monkeypatch.setattr(middleware, "cache", DummyCache(value=entry))
        assert middleware._resolve("Bearer caller") == real
    monkeypatch.setattr(middleware, "cache", DummyCache(value=sealed))
    assert middleware._resolve("Bearer caller") == other


@pytest.mark.parametrize(
    ("header", "ttl", "expected"),
    [
        (f"Bearer {_jwt({'exp': 1012})}", 300, 12),
        (f"Bearer {_jwt({'exp': 999})}", 300, 0),
        ("Bearer not-a-jwt", 300, 30),
        ("Bearer a.!!!invalid-b64!!!.c", 300, 30),
        (f"Bearer {_jwt({'sub': 'no-exp'})}", 300, 30),
        ("api raw-key", 300, 30),
        ("Bearer token", 0, 0),
    ],
)
def test_cache_timeout(monkeypatch, header, ttl, expected):
    monkeypatch.setattr(middleware, "_CACHE_TTL", ttl)
    monkeypatch.setattr(middleware.time, "time", lambda: 1000)
    assert middleware._cache_timeout(header) == expected


@pytest.mark.parametrize(
    ("method", "side_effect", "expected"),
    [
        ("get", _resp(200, {"organization": "7", "permissions": ("v",)}), {"organization": "7", "permissions": ["v"]}),
        ("get", _resp(200, ["not-a-dict"]), None),
        ("get", _resp(200, {"permissions": []}), None),
        ("get", _resp(200, {"organization": "bogus", "permissions": []}), None),
        ("get", _resp(200, {"organization": 7, "permissions": "v"}), None),
        ("get", _resp(200, json_error=True), None),
        ("get", _resp(401, {}), None),
        ("get", requests.ConnectionError("down"), None),
        ("post", _resp(200, {"authToken": "jwt-123"}), "jwt-123"),
        ("post", _resp(200, {}), None),
        ("post", _resp(403, {}), None),
        ("post", requests.Timeout("timeout"), None),
    ],
)
def test_auth_http_clients(monkeypatch, method, side_effect, expected):
    def fake_request(*args, **kwargs):
        if isinstance(side_effect, Exception):
            raise side_effect
        return side_effect

    monkeypatch.setattr(middleware.requests, method, fake_request)
    fn, arg = (middleware._fetch_me, "Bearer tok") if method == "get" else (middleware._exchange_haystack_key, "raw")
    assert fn(arg) == expected
