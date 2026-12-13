"""Unit tests for the reusable DRF permission classes, pure logic, no Django DB."""

from types import SimpleNamespace

import pytest
from rest_framework.permissions import SAFE_METHODS

from envoy_pyauth.permissions import (
    EnvoyActionPermissions,
    EnvoyObjectOrgOwnership,
    HasEnvoy,
    _envoy_permissions,
    has_permissions,
    require_permissions,
    resolve_required_permission,
)


def _req(perms=(), *, method="POST", org=7, is_superuser=False, envoy=True):
    payload = None if not envoy else {"permissions": perms, "organization": org, "is_superuser": is_superuser}
    return SimpleNamespace(envoy=payload, method=method)


def _view(action=None, module=None, req_map=None, method="GET", allow_ungated=False):
    return SimpleNamespace(
        action=action,
        permission_module=module,
        required_permissions=req_map or {},
        allow_ungated_safe_methods=allow_ungated,
        request=SimpleNamespace(method=method),
    )


def _obj(owner):
    return SimpleNamespace(organization_id=owner)


@pytest.mark.parametrize(
    ("request_obj", "expected"),
    [
        (_req(envoy=False), False),
        (SimpleNamespace(envoy="not-a-dict"), False),
        (_req([], org=None), False),
        (_req([], org=""), False),
        (_req([], org="bogus"), False),
        (_req("tag-view"), False),
        (_req([]), True),
        (_req(["tag-view"], org="7"), True),
    ],
)
def test_has_envoy_validates_identity_envelope(request_obj, expected):
    assert HasEnvoy().has_permission(request_obj, _view()) is expected


def test_envoy_permissions_handles_missing_and_non_iterable():
    assert _envoy_permissions(SimpleNamespace(envoy=None)) == frozenset()
    assert _envoy_permissions(SimpleNamespace(envoy={"permissions": "tag-view"})) == frozenset()
    assert _envoy_permissions(SimpleNamespace(envoy={"permissions": 123})) == frozenset()
    assert _envoy_permissions(_req(["tag-view", 42])) == frozenset({"tag-view", "42"})


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        (_view(action="list"), None),
        (_view(action="list", module="tag", method="GET"), "tag-view"),
        (_view(action="retrieve", module="tag", method="HEAD"), "tag-view"),
        (_view(action="list", module="tag", method="GET", allow_ungated=True), None),
        (_view(action="list", module="tag", req_map={"list": "tag-view"}, allow_ungated=True), "tag-view"),
        (_view(action="create", module="tag", method="POST"), "tag-edit"),
        (_view(action="partial_update", module="tag", method="PATCH"), "tag-edit"),
        (_view(action="destroy", module="tag", method="DELETE"), "tag-delete"),
        (_view(action="sync", module="tag", method="POST"), "tag-edit"),
        (_view(action="apply", module="gw", req_map={"apply": "gw-apply"}, method="POST"), "gw-apply"),
        (SimpleNamespace(permission_module="tag"), "tag-view"),
    ],
)
def test_resolve_required_permission_canonical(view, expected):
    assert resolve_required_permission(view) == expected


def test_action_gate_and_permission_helpers(monkeypatch):
    monkeypatch.setenv("DJANGO_DEBUG", "TRUE")
    gate = EnvoyActionPermissions()
    assert gate.has_permission(_req(envoy=False), _view(action="list")) is False
    assert gate.has_permission(_req([]), _view(action="list")) is True
    assert gate.has_permission(_req([]), _view(action="list", module="tag", method="GET")) is False
    assert gate.has_permission(_req(["tag-view"]), _view(action="list", module="tag", method="GET")) is True
    assert gate.has_permission(_req(["tag-view"]), _view(action="create", module="tag", method="POST")) is False
    assert gate.has_permission(_req(["tag-edit"]), _view(action="create", module="tag", method="POST")) is True

    override = SimpleNamespace(permission_module="tag", get_required_permission=lambda: "custom-op")
    assert gate.has_permission(_req(["tag-view"]), override) is False
    assert gate.has_permission(_req(["custom-op"]), override) is True

    all_of = require_permissions("a", "b")()
    assert all_of.has_permission(_req(["a", "b"]), _view()) is True
    assert all_of.has_permission(_req(["a"]), _view()) is False
    assert all_of.has_permission(_req(envoy=False), _view()) is False

    any_of = require_permissions("a", "b", require_all=False)()
    assert any_of.has_permission(_req(["b"]), _view()) is True
    assert any_of.has_permission(_req(["c"]), _view()) is False

    assert has_permissions(_req(envoy=False), ["x"]) is False
    assert has_permissions(_req(["x"]), ["x"]) is True
    assert has_permissions(_req(["x"]), ["x", "y"]) is False
    assert has_permissions(_req(["x"]), ["x", "y"], require_all=False) is True


@pytest.mark.parametrize(
    ("request_obj", "obj", "expected"),
    [
        (_req(envoy=False, method="GET"), _obj(7), False),
        (_req(envoy=False, method="PATCH"), _obj(7), False),
        *[(_req(org=7, method=m), _obj(o), True) for m in SAFE_METHODS for o in (0, 9)],
        (_req(org=0, method="PATCH"), _obj(7), True),
        (_req(org="0", method="PATCH"), _obj(7), True),
        (_req(org=7, is_superuser=True, method="PATCH"), _obj(9), True),
        (_req(org=7, is_superuser="true", method="PATCH"), _obj(9), True),
        (_req(org=7, is_superuser="false", method="PATCH"), _obj(0), False),
        (_req(org=7, is_superuser="False", method="PATCH"), _obj(9), False),
        (_req(org=7, method="PATCH"), _obj(None), False),
        (_req(org=7, method="PATCH"), SimpleNamespace(), False),
        (_req(org="bogus", method="PATCH"), _obj(7), False),
        *[(_req(org=7, method=m), _obj(7), True) for m in ("POST", "PUT", "PATCH", "DELETE")],
        (_req(org="7", method="PATCH"), _obj(7), True),
        (_req(org="7", method="PATCH"), _obj(9), False),
        *[(_req(org=7, method=m), _obj(o), False) for m in ("PUT", "PATCH", "DELETE") for o in (0, 9)],
    ],
)
def test_object_ownership(request_obj, obj, expected):
    assert EnvoyObjectOrgOwnership().has_object_permission(request_obj, _view(), obj) is expected
