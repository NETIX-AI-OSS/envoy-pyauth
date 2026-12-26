#!/usr/bin/env python3
"""Z3 model of EnvoyQueryFilter: prove tenant isolation, enumerate every unscoped input, check the mutants, write cases.json."""

import argparse
import json
import sys
import time
from pathlib import Path

import z3

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases.json"

# Request shapes and organization kinds; README.md gives the concrete Python values each stands for.
SHAPES = ("no_request", "no_attr", "envoy_none", "envoy_not_dict", "dict")
KINDS = (
    "missing",  # no "organization" key
    "none",  # None
    "empty",  # ""
    "bogus",  # "bogus", the sentinel /auth/me returns for an unresolved organization
    "int",  # int n, bool excluded
    "digits",  # str(n) for n >= 0
    "padded",  # a numeric string that is not str(n): " 7", "07", "+7", "00"
    "bool",  # True or False: int() gives 1 or 0
    "float",  # float f, int(f) = n, str(f) != "0"
    "text",  # any other string: "Bogus", "null", "None"
    "container",  # list or dict
)
REJECTED = ("missing", "none", "empty", "bogus")  # _identity: organization in (None, "", "bogus"), .get() for missing
TEMPLATE_ORG_ID = 0
MUTANTS = ("none_is_unscoped", "int_zero_is_platform", "shared_by_default", "superuser_unscoped", "no_org_filter")

Shape, shapes = z3.EnumSort("Shape", SHAPES)
Kind, kinds = z3.EnumSort("Kind", KINDS)
S = dict(zip(SHAPES, shapes, strict=True))
K = dict(zip(KINDS, kinds, strict=True))


class Inputs:
    def __init__(self):
        self.shape = z3.Const("shape", Shape)
        self.kind = z3.Const("kind", Kind)
        self.n = z3.Int("n")  # the integer the value stands for (int, digits, padded, float); 1/0 for bool
        self.scf = z3.Bool("session_customer_filter")  # truthiness
        self.delete = z3.Bool("delete_filter")
        self.shared = z3.Bool("include_shared")  # truthiness
        self.superuser = z3.Bool("is_superuser")  # carried in the identity, never read by the filter
        self.row_org = z3.Int("row_org")
        self.row_deleted = z3.Bool("row_deleted")

    def domain(self):
        k, n = self.kind, self.n
        return z3.And(
            z3.Implies(k == K["digits"], n >= 0),
            z3.Implies(k == K["bool"], z3.Or(n == 0, n == 1)),
        )


def model(x: Inputs, mutant: str = "none") -> dict:
    """Outcome of EnvoyQueryFilter._scoped, the body of get_queryset and filter_queryset, as Z3 terms."""
    k = x.kind
    identity_none = z3.Or(x.shape != S["dict"], z3.Or(*(k == K[r] for r in REJECTED)))
    str_is_zero = z3.And(z3.Or(k == K["int"], k == K["digits"]), x.n == TEMPLATE_ORG_ID)
    if mutant == "int_zero_is_platform":
        str_is_zero = z3.And(z3.Or(*(k == K[c] for c in ("int", "digits", "padded", "bool", "float"))), x.n == 0)
    platform = z3.Or(z3.Not(x.scf), str_is_zero)
    if mutant == "superuser_unscoped":
        platform = z3.Or(platform, x.superuser)
    coerces = z3.Or(*(k == K[c] for c in ("int", "digits", "padded", "bool", "float")))
    shared = z3.Or(x.shared, mutant == "shared_by_default")
    in_scope = z3.Or(x.row_org == x.n, z3.And(shared, x.row_org == TEMPLATE_ORG_ID))
    if mutant == "no_org_filter":
        in_scope = z3.BoolVal(True)
    live = z3.Or(z3.Not(x.delete), z3.Not(x.row_deleted))
    none = z3.And(identity_none, mutant != "none_is_unscoped")
    unscoped = z3.And(z3.Not(none), z3.Or(platform, identity_none))
    error = z3.And(z3.Not(none), z3.Not(unscoped), z3.Not(coerces))
    scoped = z3.And(z3.Not(none), z3.Not(unscoped), coerces)
    returned = z3.Or(z3.And(unscoped, live), z3.And(scoped, in_scope, live))
    return {"none": none, "unscoped": unscoped, "error": error, "scoped": scoped, "returned": returned}


def well_formed_tenant(x: Inputs):
    return z3.And(x.shape == S["dict"], z3.Or(x.kind == K["int"], x.kind == K["digits"]), x.n != TEMPLATE_ORG_ID)


def privileged(x: Inputs):
    return z3.And(x.shape == S["dict"], z3.Or(x.kind == K["int"], x.kind == K["digits"]), x.n == TEMPLATE_ORG_ID)


def missing(x: Inputs):
    return z3.Or(x.shape != S["dict"], *(x.kind == K[r] for r in REJECTED))


def malformed(x: Inputs):
    return z3.Not(z3.Or(well_formed_tenant(x), privileged(x)))


def properties(x: Inputs, m: dict) -> dict:
    scope = z3.Or(x.row_org == x.n, z3.And(x.shared, x.row_org == TEMPLATE_ORG_ID))
    return {
        # a well-formed tenant identity with the filter on reads only its own org (and org 0 with include_shared)
        "TenantIsolation": z3.Implies(z3.And(well_formed_tenant(x), x.scf, m["returned"]), scope),
        # no request, no envoy dict, or an organization _identity rejects: nothing comes back
        "MissingIdentityReadsNothing": z3.Implies(missing(x), z3.Not(m["returned"])),
        # a missing or malformed identity reads nothing: the empty queryset or an exception
        "FailClosed": z3.Implies(malformed(x), z3.Not(m["returned"])),
        "FailClosedFilterOn": z3.Implies(z3.And(x.scf, malformed(x)), z3.Not(m["returned"])),
        # only the platform identity (organization exactly 0 or "0") gets the unscoped queryset
        "UnscopedOnlyForPlatform": z3.Implies(m["unscoped"], privileged(x)),
        "UnscopedOnlyForPlatformFilterOn": z3.Implies(z3.And(x.scf, m["unscoped"]), privileged(x)),
    }


def solver(x: Inputs, *facts) -> z3.Solver:
    s = z3.Solver()
    s.add(x.domain(), *facts)
    return s


def check(x: Inputs, prop, mutant="none") -> tuple[str, str]:
    s = solver(x, z3.Not(properties(x, model(x, mutant))[prop]))
    if s.check() == z3.unsat:
        return "holds", ""
    w = s.model()
    witness = {str(d): str(w[d]) for d in w.decls()}
    return "violated", json.dumps(dict(sorted(witness.items())))


def classes(x: Inputs, region, terms: dict) -> list[dict]:
    """AllSAT of region projected on the named boolean/enum terms."""
    s = solver(x, region)
    found = []
    while s.check() == z3.sat:
        w = s.model()
        values = {name: w.eval(term, model_completion=True) for name, term in terms.items()}
        found.append({name: str(v) for name, v in values.items()})
        s.add(z3.Or(*(term != v for term, v in zip(terms.values(), values.values(), strict=True))))
    merged: dict[str, dict] = {}
    for c in found:
        key = json.dumps({k: v for k, v in c.items() if k != "n_is_0"}, sort_keys=True)
        merged[key] = c | {"n_is_0": "any"} if key in merged and merged[key]["n_is_0"] != c["n_is_0"] else c
    return sorted(merged.values(), key=lambda c: json.dumps(c, sort_keys=True))


def outcome(x: Inputs, shape: str, kind: str, n: int, scf: bool, delete: bool, shared: bool) -> dict:
    """Evaluate the model on one concrete case: the outcome and, when rows come back, which orgs."""
    m = model(x)
    fixed = [x.shape == S[shape], x.kind == K[kind], x.n == n, x.scf == scf, x.delete == delete, x.shared == shared]
    s = solver(x, *fixed)
    assert s.check() == z3.sat, (shape, kind, n)
    w = s.model()
    for name in ("none", "unscoped", "error", "scoped"):
        if z3.is_true(w.eval(m[name], model_completion=True)):
            orgs = sorted({n, TEMPLATE_ORG_ID} if shared else {n}) if name == "scoped" else None
            return {"outcome": name, "orgs": orgs, "live_only": delete}
    raise AssertionError("no outcome")


def case_space() -> list[dict]:
    """The abstract cases tests/test_formal_tenant_isolation.py replays against the real filter."""
    cases = []
    for shape in SHAPES:
        for kind in KINDS if shape == "dict" else ("missing",):
            ns = {"int": (0, 7, -3), "digits": (0, 7), "padded": (0, 7), "bool": (0, 1), "float": (0, 7)}.get(
                kind, (7,)
            )
            for n in ns:
                for scf in (True, False):
                    for delete in (True, False):
                        for shared in (False, True):
                            cases.append(
                                {"shape": shape, "kind": kind, "n": n, "scf": scf, "delete": delete, "shared": shared}
                            )
    return cases


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="rewrite cases.json")
    args = parser.parse_args()
    x = Inputs()
    failed = False
    started = time.monotonic()

    print("| check | mutant | expected | result | witness |")
    print("|---|---|---|---|---|")
    runs = [
        ("TenantIsolation", "none", "holds"),
        ("MissingIdentityReadsNothing", "none", "holds"),
        ("UnscopedOnlyForPlatformFilterOn", "none", "holds"),
        ("UnscopedOnlyForPlatform", "none", "violated"),
        ("FailClosed", "none", "violated"),
        ("FailClosedFilterOn", "none", "violated"),
        ("MissingIdentityReadsNothing", "none_is_unscoped", "violated"),
        ("UnscopedOnlyForPlatformFilterOn", "int_zero_is_platform", "violated"),
        ("TenantIsolation", "shared_by_default", "violated"),
        ("TenantIsolation", "superuser_unscoped", "violated"),
        ("TenantIsolation", "no_org_filter", "violated"),
    ]
    for prop, mutant, expected in runs:
        result, witness = check(x, prop, mutant)
        failed |= result != expected
        mark = "" if result == expected else " UNEXPECTED"
        print(f"| {prop} | {mutant} | {expected} | {result}{mark} | `{witness}` |")

    projection = {"shape": x.shape, "kind": x.kind, "n_is_0": x.n == 0, "scf": x.scf}
    m = model(x)
    print("\nUnscoped inputs (AllSAT of `unscoped`, projected on shape, kind, n == 0, session_customer_filter):\n")
    for c in classes(x, m["unscoped"], projection):
        print(f"- {c}")
    leak = z3.And(malformed(x), m["returned"])
    print("\nMissing or malformed identities that read rows (FailClosed counterexamples):\n")
    for c in classes(x, leak, projection | {"shared": x.shared}):
        print(f"- {c}")
    stronger = model(x, "int_zero_is_platform")["unscoped"]
    print("\nExtra unscoped inputs under the int_zero_is_platform mutant:\n")
    for c in classes(x, z3.And(stronger, z3.Not(m["unscoped"])), projection):
        print(f"- {c}")

    table = [c | outcome(x, **c) for c in case_space()]
    text = json.dumps(table, indent=1) + "\n"
    if args.write:
        CASES.write_text(text)
    elif not CASES.exists() or CASES.read_text() != text:
        print("\ncases.json is out of date: run with --write", file=sys.stderr)
        failed = True
    print(f"\n{len(table)} cases; {time.monotonic() - started:.2f} s")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
