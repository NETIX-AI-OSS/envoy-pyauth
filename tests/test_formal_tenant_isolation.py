"""Replays every case of formal/tenant-isolation/cases.json against the real EnvoyQueryFilter on an in-memory SQLite table."""

import ast
import json
import re
from collections import OrderedDict
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import django
import pytest

django.setup()

from django.db import connection, models

from envoy_pyauth import utils
from envoy_pyauth.utils import EnvoyQueryFilter

FORMAL = Path(__file__).resolve().parents[1] / "formal" / "tenant-isolation"
CASES = json.loads((FORMAL / "cases.json").read_text())
ORGS = (0, 1, 7, 8, -3)
ABSENT = object()


class Org(models.Model):
    class Meta:
        app_label = "envoy_formal"


class Row(models.Model):
    organization = models.ForeignKey(Org, on_delete=models.DO_NOTHING, db_constraint=False)
    is_deleted = models.BooleanField(default=False)

    class Meta:
        app_label = "envoy_formal"


def values(kind: str, n: int) -> list:
    """Concrete organization values for one abstract kind of the model."""
    return {
        "missing": [ABSENT],
        "none": [None],
        "empty": [""],
        "bogus": ["bogus"],
        "int": [n],
        "digits": [str(n)],
        "padded": [f" {n}", f"0{n}", f"+{n}", f"{n} ", chr(0x0660 + n)],
        "bool": [bool(n)],
        "float": [float(n), n + 0.5],
        "text": ["Bogus", "null", "None", "undefined"],
        "container": [[n], {"id": n}],
    }[kind]


def requests(shape: str, org) -> list:
    if shape == "no_request":
        return [None]
    if shape == "no_attr":
        return [SimpleNamespace()]
    if shape == "envoy_none":
        return [SimpleNamespace(envoy=None)]
    if shape == "envoy_not_dict":
        return [SimpleNamespace(envoy=[("organization", 7)]), SimpleNamespace(envoy="organization=7")]
    out = []
    for superuser, cls in product((ABSENT, True), (dict, OrderedDict)):
        envoy = cls(permissions=[])
        if org is not ABSENT:
            envoy["organization"] = org
        if superuser is not ABSENT:
            envoy["is_superuser"] = superuser
        out.append(SimpleNamespace(envoy=envoy))
    return out


@pytest.fixture(scope="module")
def table():
    with connection.schema_editor() as editor:
        editor.create_model(Org)
        editor.create_model(Row)
    for org, deleted in product(ORGS, (False, True)):
        Row.objects.create(organization_id=org, is_deleted=deleted)
    yield
    with connection.schema_editor() as editor:
        editor.delete_model(Row)
        editor.delete_model(Org)


def run(method: str, request, case: dict, shared):
    args = (request, Row if method == "get" else Row.objects.all(), case["scf"])
    call = EnvoyQueryFilter.get_queryset if method == "get" else EnvoyQueryFilter.filter_queryset
    try:
        qs = call(*args, delete_filter=case["delete"], include_shared=shared)
        return qs.query.is_empty(), sorted(qs.values_list("organization_id", "is_deleted"))
    except TypeError, ValueError:
        return None, "error"


def expected_rows(case: dict) -> list:
    every = sorted(product(ORGS, (False, True)))
    if case["outcome"] == "unscoped":
        return [r for r in every if not (case["live_only"] and r[1])]
    return [r for r in every if r[0] in case["orgs"] and not (case["live_only"] and r[1])]


@pytest.mark.parametrize("case", CASES, ids=lambda c: "-".join(str(v) for v in list(c.values())[:6]))
def test_the_real_filter_does_what_the_model_says(table, case):  # pylint: disable=redefined-outer-name,unused-argument
    for org, method in product(values(case["kind"], case["n"]), ("get", "filter")):
        for request, shared in product(requests(case["shape"], org), (None, False) if not case["shared"] else (True,)):
            empty, rows = run(method, request, case, shared)
            where = (case, org, method, request, shared)
            if case["outcome"] == "none":
                assert empty is True and rows == [], where
            elif case["outcome"] == "error":
                assert rows == "error", where
            else:
                assert rows == expected_rows(case), where


def tenant_cases():
    return [c for c in CASES if c["shape"] == "dict" and c["kind"] in ("int", "digits") and c["n"] != 0 and c["scf"]]


@pytest.mark.parametrize("case", tenant_cases(), ids=lambda c: f"{c['kind']}-{c['n']}-{c['delete']}-{c['shared']}")
def test_a_well_formed_tenant_reads_only_its_scope(table, case):  # pylint: disable=redefined-outer-name,unused-argument
    scope = {case["n"], 0} if case["shared"] else {case["n"]}
    for request in requests("dict", values(case["kind"], case["n"])[0]):
        _empty, rows = run("get", request, case, case["shared"] or None)
        assert rows and {org for org, _ in rows} <= scope


MALFORMED = [" 7", "07", "٧", True, 7.5, " 0", "00", False, 0.0]


@pytest.mark.xfail(
    strict=True, reason="FailClosed: Django's int() coercion turns a malformed organization into a real one"
)
@pytest.mark.parametrize("org", MALFORMED, ids=repr)
def test_a_malformed_organization_reads_nothing(table, org):  # pylint: disable=redefined-outer-name,unused-argument
    qs = EnvoyQueryFilter.get_queryset(SimpleNamespace(envoy={"organization": org, "permissions": []}), Row, True)
    assert list(qs.values_list("organization_id", flat=True)) == []


def test_the_model_carries_the_code_constants():
    source = Path(utils.__file__).read_text()
    check = (FORMAL / "check.py").read_text()
    assert f"TEMPLATE_ORG_ID = {utils.TEMPLATE_ORG_ID}" in check
    rejected = ast.literal_eval(re.search(r'organization in (\(None, "", "bogus"\))', source).group(1))
    assert set(rejected) == {None, "", "bogus"} and 'REJECTED = ("missing", "none", "empty", "bogus")' in check
    assert 'str(envoy["organization"]) == str(TEMPLATE_ORG_ID)' in source
    assert source.count("if not session_customer_filter or ") == 2
    assert source.count("return [TEMPLATE_ORG_ID, org_id] if include_shared else [org_id]") == 1
    names = {
        target.id: node.value
        for node in ast.parse(check).body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert {c["kind"] for c in CASES if c["shape"] == "dict"} == set(ast.literal_eval(names["KINDS"]))
    assert {c["shape"] for c in CASES} == set(ast.literal_eval(names["SHAPES"]))
