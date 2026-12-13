"""Unit tests for EnvoyQueryFilter call-shape details and helpers."""

from types import SimpleNamespace

import pytest

from envoy_pyauth.utils import (
    EnvoyQueryFilter,
    organization_is_isolated,
    scoped_org_ids,
)


class FakeQuerySet:
    def __init__(self):
        self.calls = []

    def filter(self, *args, **kwargs):
        lookups = dict(kwargs)
        for q in args:
            lookups.update(dict(q.children))
        self.calls.append(("filter", lookups))
        return self

    def order_by(self, *fields):
        self.calls.append(("order_by", fields))
        return self

    def all(self):
        self.calls.append(("all", {}))
        return self

    def none(self):
        self.calls.append(("none", {}))
        return self


def _req(org, **extra):
    return SimpleNamespace(envoy={"organization": org, **extra})


_ORD = ("order_by", ("id",))
_LIVE_UNSCOPED = [("filter", {"is_deleted": False}), _ORD]
_LIVE_ORG7 = [("filter", {"organization_id__in": [7], "is_deleted": False}), _ORD]


@pytest.mark.parametrize("method", ["get", "filter"])
@pytest.mark.parametrize(
    ("request_obj", "scf", "delete_filter", "extra", "expected"),
    [
        (_req(7), True, True, {}, _LIVE_ORG7),
        (_req(7, organization_isolated="false"), True, True, {}, _LIVE_ORG7),
        (_req(7), True, False, {}, [("filter", {"organization_id__in": [7]})]),
        (_req(7), True, False, {"field_name": "org"}, [("filter", {"org__in": [7]})]),
        (_req(7), True, False, {"include_shared": True}, [("filter", {"organization_id__in": [0, 7]})]),
        (_req(0), True, True, {}, _LIVE_UNSCOPED),
        (_req("0"), True, False, {}, [("all", {})]),
        (_req(7), False, True, {}, _LIVE_UNSCOPED),
        (None, False, False, {}, [("none", {})]),
    ],
)
def test_query_filter_builds_expected_queryset_calls(method, request_obj, scf, delete_filter, extra, expected):
    qs = FakeQuerySet()
    target = SimpleNamespace(objects=qs) if method == "get" else qs
    call = EnvoyQueryFilter.get_queryset if method == "get" else EnvoyQueryFilter.filter_queryset
    assert call(request_obj, target, scf, delete_filter=delete_filter, **extra).calls == expected


def test_scoped_org_ids_and_organization_is_isolated():
    tenant = _req(7)
    assert scoped_org_ids(tenant) == [7]
    assert scoped_org_ids(tenant, include_shared=True) == [0, 7]
    assert [
        organization_is_isolated(r)
        for r in (None, SimpleNamespace(), SimpleNamespace(envoy=None), SimpleNamespace(envoy={}), tenant)
    ] == [False, False, False, False, True]
