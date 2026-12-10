# EnvoyQueryFilter tenant isolation: Z3 model

`check.py` models every branch of `EnvoyQueryFilter.get_queryset` and `filter_queryset` (`envoy_pyauth/utils.py`) on
`main` at `9c09e01`, proves tenant isolation for unbounded organization ids and row sets, enumerates every input that
gets the unscoped queryset, and writes `cases.json`, the table `tests/test_formal_tenant_isolation.py` replays against
the real filter on an in-memory SQLite table.

`main` is `v3.0.0-26-g9c09e01`. Tag `v4.0.0` (`59e7372`) is not an ancestor of `main`, but `git diff v4.0.0 main` over
`envoy_pyauth/` touches only a docstring in `utils.py` (a dash) and copy in `cloning.py` and `serializers.py`: for
`utils.py`, `middleware.py` and `permissions.py` this model describes `v4.0.0` as well.

```sh
uv run --with z3-solver==5.5.0 python formal/tenant-isolation/check.py        # 0.4 s; exits 1 if a result or cases.json differs
uv run --with z3-solver==5.5.0 python formal/tenant-isolation/check.py --write  # regenerate cases.json after a model change
uv run pytest tests/test_formal_tenant_isolation.py                             # 1.2 s, no z3 needed
```

Z3 rather than Alloy: Z3 proves the property for every integer organization id and every row (Alloy only checks a
bounded scope), and its Python bindings give the AllSAT enumeration and the case table in one dev-only script (`uv run
--with`, nothing added to `uv.lock`).

## Inputs

| Input | Values in the model | Concrete values the test replays |
|---|---|---|
| request shape | `no_request`, `no_attr`, `envoy_none`, `envoy_not_dict`, `dict` | `None`; an object without `envoy`; `envoy=None`; `envoy` a list or a string; `envoy` a `dict` or `OrderedDict` |
| `organization` | `missing`, `none`, `empty`, `bogus`, `int`, `digits`, `padded`, `bool`, `float`, `text`, `container`, with an integer `n` | key absent; `None`; `""`; `"bogus"`; `n`; `str(n)`; `" n"`, `"0n"`, `"+n"`, `"n "`, the Arabic-Indic digit `n`; `bool(n)`; `float(n)`, `n + 0.5`; `"Bogus"`, `"null"`, `"None"`, `"undefined"`; `[n]`, `{"id": n}` |
| `n` | any integer (Z3); the test uses `0`, `7`, `-3` (`int`), `0`, `7` (others), `0`, `1` (`bool`) | |
| `session_customer_filter` | truthiness | `True`, `False` |
| `delete_filter` | boolean | `True`, `False` |
| `include_shared` | truthiness | `None`, `False`, `True` |
| `is_superuser` in the identity | boolean, never read | absent, `True` |
| method | both, identical branches | `get_queryset(model)`, `filter_queryset(Model.objects.all())` |
| row | any `(organization_id, is_deleted)` (Z3) | orgs `0, 1, 7, 8, -3`, deleted and live, behind a real `ForeignKey` |

The model's one assumption about Django is the lookup's coercion: `organization_id__in=[v]` runs the target field's
`get_prep_value`, i.e. `int(v)`, so `int`, `digits`, `padded`, `bool` and `float` become `int(v)` and `text` and
`container` raise `ValueError`/`TypeError`. The test checks that assumption on every concrete value: 168 model cases,
each over every concrete value, both methods, both dict types and both `is_superuser` values, compare the exact row set
(or the empty queryset, or the exception) with the model's.

## Traceability

| Model term | Code (`envoy_pyauth/utils.py` unless named) | Branch |
|---|---|---|
| `identity_none`, `missing` | `50-57` (`_identity`) | no request (`51`), `envoy` not a `dict` (`52-53`), `organization` `None`/`""`/`"bogus"` or absent via `.get` (`54-56`) |
| `none` | `76-77`, `109-110` | `model.objects.none()` / `queryset.none()` |
| `platform`, `str_is_zero` | `78-79`, `111-112` | `not session_customer_filter` or `str(organization) == "0"` |
| `unscoped`, `live` | `60-63` (`_unscoped`) | `is_deleted=False` and `order_by("id")` with `delete_filter`, else `.all()` |
| `in_scope`, `shared` | `23-34` (`scoped_org_ids`), `80`, `113` | `[0, org]` when `include_shared` is truthy, else `[org]`; the raw value goes into the lookup |
| `scoped`, `live` | `81-96`, `114-125` | `field__in` plus `is_deleted=False` with `delete_filter` |
| `coerces`, `error` | Django `IntegerField.get_prep_value` via the `ForeignKey` target | `int(v)`, else `ValueError`/`TypeError` from `filter()` |
| `TEMPLATE_ORG_ID` | `9` | |
| identity source | `middleware.py:25-47`, `50-68`, `93-103` | `request.envoy` is the validated `/auth/me/` payload, cached up to 30 s, or `None` on any failure; exempt views get `None` |

`permissions.py` gates requests on the same identity (`_has_envoy_identity`, `21-28`, also requires a `permissions`
list) but never touches querysets; `EnvoyObjectOrgOwnership` (`94-110`) exempts org `0` and `is_superuser == "true"` for
writes on single objects, which is outside this model.

### Abstracted away

- The queryset is reduced to the set of rows it returns; ordering and laziness are not modelled.
- `field_name` is fixed to `organization_id`; a wrong name raises `FieldError`, a non-integer organization column would
  change the coercion (the test uses a `ForeignKey`, like the services).
- `session_customer_filter` and `include_shared` are reduced to truthiness, which is all the code reads.

## Properties and results

| Property | Meaning | Result |
|---|---|---|
| `TenantIsolation` | a well-formed tenant identity (`int` or `digits`, `n != 0`) with the filter on reads only `n`, plus `0` with `include_shared` | holds (unsat) |
| `MissingIdentityReadsNothing` | no request, no `envoy` dict, or an organization `_identity` rejects: no rows | holds (unsat) |
| `UnscopedOnlyForPlatformFilterOn` | with the filter on, only organization exactly `0` or `"0"` is unscoped | holds (unsat) |
| `UnscopedOnlyForPlatform` | the same with the filter off too | violated: `session_customer_filter` falsy |
| `FailClosed` | a missing or malformed identity reads no rows | violated, see finding 2 |
| `FailClosedFilterOn` | the same with the filter on | violated: `padded`, `bool`, `float` |

Whole script: 0.37 s for 11 checks, 3 AllSAT enumerations and 168 case evaluations.

## The unscoped inputs (deliverable)

AllSAT over the model, projected on shape, kind, `n == 0` and `session_customer_filter`: `EnvoyQueryFilter` returns
every row (only `is_deleted=False` with `delete_filter`) exactly when the request carries an `envoy` **dict** whose
`organization` is not absent, `None`, `""` or `"bogus"`, and

1. `session_customer_filter` is falsy: any such organization, of any type, well-formed or not (`7`, `" 7"`, `True`,
   `7.5`, `"Bogus"`, `[7]` alike); or
2. `organization` is the `int` `0` or the `str` `"0"` (any object whose `str()` is `"0"`), whatever `is_superuser` says.

Nothing else is unscoped: no request, a missing or non-dict `envoy`, an absent, `None`, `""` or `"bogus"` organization
always get `none()`, also with the filter off. `include_shared` never unscopes; it adds org `0` to a tenant's scope.
Lookalikes of `0` are **not** unscoped: `" 0"`, `"00"`, `"+0"`, `"٠"`, `False` and `0.0` fail the `str` test and
are coerced to org `0`, so they read the template org's rows only (finding 2). The `int_zero_is_platform` mutant (compare
`int(org) == 0`) would add exactly those to the unscoped list.

So the isolation attack surface is: (a) whoever can make `/auth/me/` return organization `0` for a caller (the
filter does not read `is_superuser`), (b) any service that passes a falsy `session_customer_filter`, and (c) any code
that builds `request.envoy` itself instead of the middleware.

## Findings

1. **No fall-open on a missing identity.** Every missing or partial identity yields `none()`, before
   `session_customer_filter` is looked at. A well-formed tenant cannot read another tenant's rows (proved for all ids).
2. **A malformed organization is coerced, not rejected (`FailClosed` violated).** `_identity` rejects only `None`, `""`
   and `"bogus"`; anything else is passed raw into `organization_id__in`, where Django's `int()` maps `" 7"`, `"07"`,
   `"+7"`, `"٧"`, `True` (to 1), `7.5` (to 7) onto a real organization, and `" 0"`, `"00"`, `False`, `0.0` onto the
   template org. `"Bogus"`, `"null"`, `"None"` and containers raise instead (a 500, not a leak). Reachability is low:
   the middleware's identity is user-management's `/auth/me/` JSON, which carries an integer organization or `"bogus"`;
   it needs a misbehaving identity provider, a poisoned identity cache entry, or code that fills `request.envoy` by hand.
   Tests: `test_a_malformed_organization_reads_nothing` (9 values, `xfail(strict=True)`, each fails under `--runxfail`
   with the rows of org 7, 1 or 0).
3. **The filter switch is a global bypass.** With `session_customer_filter` falsy every identity, including a malformed
   one, is unscoped. Services compute it as `os.environ["SESSION_CUSTOMER_FILTER"] == "TRUE"` (case-sensitive: `"true"`
   disables isolation), so a service that defaults it to `"FALSE"` when the variable is
   missing runs unscoped. This is configuration, outside the library.

## Mutations

Each holding property was re-checked with one branch changed in the model, and Z3 produced a counterexample each time:

| Mutant | Branch changed | Property | Witness |
|---|---|---|---|
| `none_is_unscoped` | `_identity` is `None` returns `_unscoped` instead of `none()` | `MissingIdentityReadsNothing` | `envoy=None` reads rows |
| `int_zero_is_platform` | platform test is `int(org) == 0` | `UnscopedOnlyForPlatformFilterOn` | `padded` `"00"` unscoped |
| `shared_by_default` | `include_shared` always truthy | `TenantIsolation` | tenant `"1"` reads org 0 |
| `superuser_unscoped` | `is_superuser` unscopes | `TenantIsolation` | superuser at `"1"` reads org 2 |
| `no_org_filter` | scoped branch drops `field__in` | `TenantIsolation` | tenant `"1"` reads org 2 |

The binding was also mutation-tested on the real code (each applied to `utils.py` by hand, then reverted): always
returning `[0, org]` from `scoped_org_ids` fails 19 replay cases, returning `_unscoped` for a missing identity fails 64,
and dropping `"bogus"` from `_identity`'s rejected values fails 9.

## Tie to the code

`tests/test_formal_tenant_isolation.py` replays `cases.json`, and `check.py` exits non-zero when `cases.json` no longer
matches the model, so the model, the table and the code cannot drift apart silently. `test_the_model_carries_the_code_constants`
also fails when `TEMPLATE_ORG_ID`, `_identity`'s rejected values, the `str(...) == str(TEMPLATE_ORG_ID)` test, the
`session_customer_filter` short-circuit or `scoped_org_ids`'s union change, or when the model gains a kind or shape the
test has no concrete values for.

## Not covered

- `middleware.py` beyond the identity it produces: the `/auth/me/` contract, the 30 s positive cache (a revoked or moved
  identity keeps its scope up to 30 s), the haystack API-key exchange.
- `organization_is_isolated` (returns `bool(envoy)`, unused for scoping) and `cloning.py`.
- Callers: which views pass `delete_filter=False`, `include_shared=True` or a custom `field_name`, and whether every
  service view goes through the filter at all.
- Non-integer organization columns and database backends other than SQLite (Postgres applies the same `int()` before
  the query is sent).

## CI

Not added as a separate job: the replay test runs in the existing `uv run pytest -q` step of `.github/workflows/ci.yml`
with no new dependency. `check.py` needs `z3-solver`, which is not a locked dependency; run it when `utils.py` changes
(the replay test fails first if behaviour moved).
