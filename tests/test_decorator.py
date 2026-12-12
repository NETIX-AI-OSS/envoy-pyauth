from types import SimpleNamespace

import pytest

from envoy_pyauth.decorator import (
    envoy_auth_exempt,
    envoy_internal_only,
    envoy_permission,
)


def _req(identity):
    return SimpleNamespace(envoy=identity)


def _id(org=0, **extra):
    return {"organization": org, "permissions": [], **extra}


def test_envoy_auth_exempt_and_permission_happy_paths():
    @envoy_auth_exempt
    def health(x):
        return f"ok:{x}"

    @envoy_auth_exempt
    class HealthView:
        pass

    assert health._envoy_auth_exempt is True and health("ping") == "ok:ping" and health.__name__ == "health"
    assert HealthView._envoy_auth_exempt is True and isinstance(HealthView, type)

    @envoy_permission("asset-edit")
    def fn(request):
        return "fn-ok"

    class View:
        @envoy_permission("asset-edit")
        def method(self, request):
            return "method-ok"

    identity = {"permissions": ["asset-edit"], "organization": 7}
    assert fn(_req(identity)) == "fn-ok"
    assert fn(request=_req(identity)) == "fn-ok"
    assert View().method(_req(identity)) == "method-ok"
    assert fn.__name__ == "fn"


@pytest.mark.parametrize(
    ("args", "expected_status"),
    [
        ((), 401),
        ((_req(None),), 401),
        ((_req("not-a-dict"),), 401),
        ((_req({"permissions": "asset-edit", "organization": 7}),), 401),
        ((_req({"permissions": ["asset-edit"]}),), 401),
        ((_req({"permissions": ["asset-edit"], "organization": "bogus"}),), 401),
        ((_req({"permissions": [], "organization": 7}),), 403),
    ],
)
def test_envoy_permission_fails_closed(monkeypatch, args, expected_status):
    @envoy_permission("asset-edit")
    def view(*_args):
        return "should-not-run"

    monkeypatch.setenv("DJANGO_DEBUG", "TRUE")
    assert view(*args).status_code == expected_status


@pytest.mark.parametrize(
    ("identity", "allowed", "expected"),
    [
        (None, (), 401),
        (_id(7, user_type="organization"), (), 403),
        (_id(is_platform_internal="false"), (), 403),
        (_id(username="platform_internal", user_id=1, is_superuser=True), (), 403),
        (_id(7, user_type="service", service_name="tag-service"), (), 403),
        (_id(7, user_type="service", service_name="other-service"), ("tag-service",), 403),
        (_id(is_platform_internal=True), (), "ok"),
        (_id(is_platform_internal="true"), (), "ok"),
        (_id(username="platform_internal", user_id=0, is_superuser=True), (), "ok"),
        (_id(7, user_type="service", service_name="tag-service"), ("tag-service",), "ok"),
    ],
)
def test_internal_only_enforcement(identity, allowed, expected):
    @envoy_internal_only(allowed_services=allowed)
    def view(*, request):
        return "ok"

    result = view(request=_req(identity))
    assert result == "ok" if expected == "ok" else result.status_code == expected
