# AGENTS.md

Guidance for coding agents and people working in this repository.

## What this is

Python library (`envoy_pyauth`) that Django and DRF services use for authentication and tenant
scoping: middleware that sets `request.envoy`, permission classes and decorators, and
`EnvoyQueryFilter`. Services pin a git tag. A mistake here can fail open or show one
organization's rows to another in every consuming service.

## Before you change anything

Read `REVIEWER.md`: it holds the rules a reviewer applies here. Treat every `INV-n` as a
constraint.
Behaviour is described in `docs/reference.md` and `docs/patterns.md`; the scoping proof is in
`formal/tenant-isolation/README.md`.

## Commands

- `uv sync --locked --all-groups` installs the locked dependencies.
- `uv run pytest tests/test_utils.py` one focused file; `uv run pytest -q` runs everything,
  including the replay of the formal cases.
- `uv run ruff check .` lints; `uv run mypy --config-file pyproject.toml` type checks.
- `uv build` proves the package builds.
- `uv run --with z3-solver==5.5.0 python formal/tenant-isolation/check.py` after a scoping change;
  it fails if `formal/tenant-isolation/cases.json` no longer matches the model. CI does not run it.

## Delivery workflow

- Read `REVIEWER.md` before changing anything: it holds the rules a reviewer applies here.
- Every pull request body has three sections: Summary (what changed and why), Evidence (output
  from running something, not reasoning) and Merge danger (can it be undone by reverting, and
  who is affected if it is wrong).
- This repository is public. Put no customer name, host name, internal repository name or
  internal reasoning in code, commits, issues or pull requests.
- Automated agents never merge, enable auto-merge, push to the default branch or create
  release tags.

## Traps

- A tenant reads only its own organization. Do not add organization `0` back to the default scope;
  `include_shared=True` is the explicit opt-in.
- `tests/test_formal_tenant_isolation.py` asserts exact source text in `envoy_pyauth/utils.py`, so
  even a cosmetic rewrite of the scoping lines fails it.
- `DJANGO_DEBUG` never bypasses authentication. Tests attach an explicit `request.envoy`.
- The `xfail(strict=True)` cases in the formal test record a known weakness; they are not broken tests.
- There is no release workflow. A behaviour change bumps `version` in `pyproject.toml` and adds a
  `CHANGELOG.md` heading in the same pull request.
