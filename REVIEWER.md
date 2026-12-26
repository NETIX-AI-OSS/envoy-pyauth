# Review guide: envoy-pyauth

## What this is
Public Python library (`envoy_pyauth`) that every NETIX Django backend uses for authentication and tenant scoping. `AuthorizationMiddleware` resolves the inbound `Authorization` header against user-management's `/auth/me/` (exchanging an `Api` key first if needed) and sets `request.envoy`; DRF permission classes and decorators gate on its `permissions`; `EnvoyQueryFilter` scopes querysets to the caller's `organization`.
Consumers pin a git tag, directly and through netix-backend. The worst failures are an auth path that fails open, a scoping change that widens a tenant's rows, a cached identity that outlives a revocation, and a renamed name or keyword that breaks every service on its next bump.

## Map
- `envoy_pyauth/middleware.py` `AuthorizationMiddleware`, `_resolve` (cache then `_fetch_me`, `_exchange_haystack_key`), `_cache_key`, `_seal`, `_open_cached`, `_cache_timeout`, `_identity_payload`
- `envoy_pyauth/permissions.py` `HasEnvoy`, `EnvoyActionPermissions`, `resolve_required_permission`, `EnvoyObjectOrgOwnership`, `require_permissions`, `has_permissions`
- `envoy_pyauth/utils.py` `EnvoyQueryFilter.get_queryset` / `filter_queryset`, `scoped_org_ids`, `TEMPLATE_ORG_ID`
- `envoy_pyauth/decorator.py` `envoy_auth_exempt`, `envoy_permission`, `envoy_internal_only`; `envoy_pyauth/serializers.py` `ScopedRelatedFieldsMixin`, `scoped_object_or_error`; `envoy_pyauth/cloning.py` org-key helpers
- `envoy_pyauth/file_links.py` `FileLinkMiddleware`, `sign_link`, `strip_links`, `link_expiry`; anonymous answers are never signed, a token covers one file key, and only a value that is nothing but links to `FILE_LINK_HOSTS` is signed
- `formal/tenant-isolation/` Z3 model (`check.py`) and generated `cases.json`, replayed by `tests/test_formal_tenant_isolation.py`
- `tests/test_<module>.py`, `tests/conftest.py`; release metadata: `pyproject.toml` `version`, `CHANGELOG.md`, `uv.lock`

## Invariants
- INV-1 Authentication fails closed. Any exception in `AuthorizationMiddleware.process_view` leaves `request.envoy = None`; `_identity_payload` rejects a payload whose `organization` is `None`, `""` or `"bogus"` or whose `permissions` is not a list/tuple/set before it is trusted or cached; a non-200 or unreachable `/auth/me/` yields `None`. `HasEnvoy`, `has_permissions`, `require_permissions`, `envoy_permission` and `EnvoyObjectOrgOwnership` deny when that envelope is missing. Why: PR #6 ("make authorization fail closed") removed the open paths. Check: `rg -n "return True|except" <changed file>`; a new `True` reachable without `_has_envoy_identity` is a finding.
- INV-2 `EnvoyQueryFilter` never widens: no identity returns `.none()`; only `str(organization) == "0"` or a falsy `session_customer_filter` returns the unscoped queryset; a tenant gets `[org_id]`, and org 0 is added only by an explicit `include_shared=True`, never derived from the request. `is_superuser` is not read here. Why: v3.0.0 removed the `[0, org]` union (PR #10). Check: `git diff <base> -- envoy_pyauth/utils.py`, then the formal checks in Verify.
- INV-3 A change to `envoy_pyauth/utils.py` scoping updates `formal/tenant-isolation/check.py` and regenerates `cases.json` with `--write` in the same PR. `test_the_model_carries_the_code_constants` asserts exact source strings in `utils.py` (`if not session_customer_filter or ` once, in `EnvoyQueryFilter._scoped`, the `scoped_org_ids` return line, the rejected tuple), so even a cosmetic rewrite fails it. Why: the model is bound to the code text (PR #30). Check: `rg -n "session_customer_filter or |return \[TEMPLATE_ORG_ID" envoy_pyauth/utils.py`.
- INV-4 The identity cache stores positive results only, for at most `_MAX_CACHE_TTL` (30 s) and never past a bearer JWT's `exp`; the key is a SHA-256 of the full header under a versioned prefix (`envoy_pyauth:auth:v3:`), and the value is signed with `SECRET_KEY`, salted with that key and carries its own expiry; an entry that does not verify is a miss (`_seal`, `_open_cached`). A change to the cached payload shape bumps that prefix; the raw header or token never appears in a key or a log line. Why: a revoked permission must converge within 30 s across services sharing Redis. Check: `rg -n "cache\.(get|set)|logger\." envoy_pyauth/middleware.py`; `tests/test_middleware.py`.
- INV-5 `resolve_required_permission` keeps its order: `required_permissions[action]`, then `<module>-view` for safe methods unless `allow_ungated_safe_methods is True`, then `<module>-delete` for `destroy` and `<module>-edit` for other writes. `EnvoyActionPermissions` prefers a view's `get_required_permission()`. Why: v4.0.0 closed ungated reads (PR #11); a fallback to `None` reopens every module. Check: `git diff <base> -- envoy_pyauth/permissions.py`; `tests/test_permissions.py`.
- INV-6 `EnvoyObjectOrgOwnership` allows a write only when the row's `organization_id` equals the caller's (compared as strings), or the caller is org `0` or `is_superuser`; a row with no `organization_id` is denied. `envoy_internal_only` admits only a platform-internal identity or a `user_type == "service"` identity named in `allowed_services`, which has no wildcard. Why: these are the last guard on cross-tenant writes and service-only endpoints. Check: `rg -n "owner is not None|allowed_services" envoy_pyauth`.
- INV-7 Authorization never reads `DJANGO_DEBUG`; `envoy_pyauth/common.py` keeps it only as a compatibility export. Why: a debug-mode identity was removed in PR #6; `test_process_view_authorization_exemptions_and_fail_closed` guards it. Check: `rg -n "DJANGO_DEBUG|settings\.DEBUG" envoy_pyauth`.
- INV-8 Public names and keywords stay stable: `AuthorizationMiddleware` at `envoy_pyauth.middleware` (a settings dotted path), the `_resolve` seam, `EnvoyQueryFilter.get_queryset(request, model, session_customer_filter, field_name, delete_filter, include_shared)` and `filter_queryset(..., queryset, ...)`, and every name in permissions, decorator and utils. Removing or renaming one, or changing a default, is a major bump with a `BREAKING` CHANGELOG section. Why: netix-backend calls these by keyword and patches `_resolve`; services import them directly. Check: `git diff <base> -- envoy_pyauth | rg "^-\s*(def|class) "`.
- INV-9 A behaviour change bumps `version` in `pyproject.toml` and adds a `## X.Y.Z: <date> (tag vX.Y.Z)` CHANGELOG heading; a change that tightens access says what consumers must grant first, as 4.0.0 does. Check dependency changes with `uv lock --check`. Why: there is no release workflow; consumers read the CHANGELOG to plan a bump. Check: `rg -n "^version|^## " pyproject.toml CHANGELOG.md | head -4`.
- INV-10 `ScopedRelatedFieldsMixin` and `scoped_object_or_error` scope through `EnvoyQueryFilter` with `session_customer_filter()` (default `True`) and answer a foreign id with the same `SCOPED_FK_ERROR` as a missing one. Why: a distinct message lets a tenant probe other organizations' ids. Check: `rg -n "SCOPED_FK_ERROR|getattr\(settings" envoy_pyauth/serializers.py`.

## Quality checks
- Q-1 Outbound calls to user-management use `_AUTH_TIMEOUT`, catch `requests.RequestException`, and log at WARNING or DEBUG without the credential.
- Q-2 Organization ids are compared with `str(...)` on both sides; the identity may carry `"7"` or `7`.
- Q-3 A new branch has a test in the matching `tests/test_<module>.py` that asserts the deny path, not just the allow path.
- Q-4 `django_stubs_ext` stays a runtime dependency: `envoy_pyauth/__init__.py` imports it at import time.
- Q-5 Comments are one line; `mypy` runs with `warn_unused_ignores`, so a stale `# type: ignore` fails CI.

## Cross-repo contracts
- Every backend service pins this repo as a git tag in its `pyproject.toml`, imports `EnvoyQueryFilter`, the permission classes and decorators directly, and patches `EnvoyQueryFilter.get_queryset` in tests. netix-backend wraps the same API and feature-probes `include_shared`.
- The `/auth/me/` response shape (`organization`, `permissions`, `is_superuser`, `is_platform_internal`, `user_type`, `service_name`) and the `/auth/scram/api-key-login/` exchange (`apiKey` in, `authToken` out) are owned by user-management. `USER_AUTH_SVC_URL`, `ENVOY_AUTH_TIMEOUT` and `ENVOY_AUTH_CACHE_TTL` are read from each service's ConfigMap.
- `cloning.py` key and provenance conventions are shared with netix-backend's `cloning` module and must stay identical.

## Verify
Precondition: `uv sync --locked --all-groups`.
- `uv run pytest -q` all tests, including the formal replay
- `uv run pytest tests/test_middleware.py tests/test_permissions.py tests/test_utils.py`
- `uv run --with z3-solver==5.5.0 python formal/tenant-isolation/check.py` after a scoping change; exits 1 if `cases.json` drifts
- `uv run ruff check .`; `uv run mypy --config-file pyproject.toml`

## Do not flag
- `except A, B, C:` without parentheses in `middleware.py`: valid Python 3.14 syntax.
- The `"bogus"` sentinel; `TEMPLATE_ORG_ID` defined in both `utils.py` and `cloning.py`.
- `organization_is_isolated` always truthy and the `include_shared` parameter: kept for compatibility.
- The nine `xfail(strict=True)` cases in `tests/test_formal_tenant_isolation.py`: a recorded known weakness, not a new bug.
- The root `__init__.py` and `ignore = ["N999"]`; `# pragma: no cover` on the defensive `except` in `process_view`.
- The reconstructed-history note at the top of `CHANGELOG.md`; `uv.lock`.
