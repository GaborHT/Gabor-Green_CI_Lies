# Pull request

## Summary

<!-- What changes, and why. One or two sentences a reviewer can act on. -->

## Scope

- Packages touched: <!-- core / cli / rest / docs / ci -->
- Rules affected: <!-- rule ids, if any -- changing a rule changes the digest -->
- Behaviour change for existing findings: <!-- none / new findings / fewer findings -->

## Required checks

A ticked box is a claim, not evidence. CI enforces the checks marked **CI**, and
the evidence block below is what a reviewer reads. Do not tick a box you have not
run locally — a green workflow that hides a violation is the failure mode this
repository exists to catch.

### Lint / quality gate — **CI** (`cli` job)

The gate is the merge criterion, independent of the functional tests.

- [ ] `cd cli && uv run greenci lint --path ../core/src`
- [ ] `cd cli && uv run greenci lint --path ../cli/src`
- [ ] `cd cli && uv run greenci lint --path ../rest/src`
- [ ] Exit code is `0` for every scan above (exit `2` is a broken gate, never treat it as clean)

### Tests — **CI** (`core (engine)`, `cli`, `rest`)

- [ ] `cd core && uv run pytest -q`
- [ ] `cd cli && uv run pytest -q`
- [ ] `cd rest && uv run pytest -q`

### Tests — **CI** (`reproduce the experiment`)

- [ ] `uv run --project core pytest core/tests/test_example_behaviour.py -q`
- [ ] `uv run --project core python experiments/reproduce.py` (decision table unchanged)

### Package isolation — **CI** (`packages stay independent`)

- [ ] Each package syncs alone: `for pkg in core cli rest; do (cd $pkg && uv sync --locked); done`
- [ ] No cross-package imports; no repository-root environment was introduced
- [ ] No `.venv` is tracked in git

### Static analysis — **not yet wired to CI**

<!-- TODO: add mypy (or pyright) as a dev dependency and a CI step before making
     this a hard requirement. Until then: run it, report the result here, and do
     not claim the box means "enforced". -->

- [ ] `cd core && uv run --with mypy mypy src` — result: <!-- pass / N errors, all pre-existing at ... -->
- [ ] `cd cli && uv run --with mypy mypy src` — result:
- [ ] `cd rest && uv run --with mypy mypy src` — result:

### Coverage — **not yet wired to CI**

<!-- TODO: add pytest-cov and a coverage threshold to CI. Coverage is a baseline,
     not a gate here: Patch B has high coverage and still fails the gate. -->

- [ ] `cd core && uv run --with pytest-cov pytest --cov=src --cov-report=term-missing`
- [ ] Coverage did not decrease for the touched package — before: **_ % / after: _** %

## Gate evidence

Paste the real output. A reviewer should be able to reproduce the decision from
this block alone.

```text
$ cd cli && uv run greenci version
<cli version, engine version, rules digest>

$ cd cli && uv run greenci lint --path ../core/src
<summary line + exit code>
```

- Gate digest: <!-- from `greenci version`; must change iff rules changed -->
- Exit code of the gate: <!-- 0 / 1 / 2 -->
- If exit code is `1`: every finding is intentional and fixed in this PR — <!-- explain -->

## Reviewer notes

- [ ] No rule was weakened, bypassed, or allowlisted to make this PR green
- [ ] If a rule's YAML changed, the expected findings in `core/tests/test_example_behaviour.py` were updated deliberately
- [ ] `uv.lock` changes (if any) are explained: <!-- why the lockfile moved -->
- [ ] Docs updated where behaviour is user-visible (`README.md`, `docs/ONBOARDING.md`)

## Related

Closes #<!-- issue -->
