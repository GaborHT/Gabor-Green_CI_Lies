# Golden snapshots: the frozen detection surface

These files are the enforcement of the project's central claim:

> same code + same rules + same engine version = same decision

Each `<fixture>.json` records the normalised report `greenci` produced for one
fixture tree, together with the `ENGINE_NAME` / `ENGINE_VERSION` it was recorded
under, a short `digest` of the payload, and the rule set that judged it.

**A passing run means decisions are unchanged.** Nothing here needs reading on a
green build.

**A failure means one of two things.** Read the message: it tells you which.

1. **Semantics changed but the version did not.** You edited the engine, a
   language extractor, or a rule, and `ENGINE_VERSION` is still the old value.
   Two different decisions now claim the same provenance. Fix the behaviour, or
   bump `ENGINE_VERSION` in `core/src/core/_meta.py` and regenerate.
2. **The version was bumped.** That is fine. Regenerate so the resulting
   semantic diff is visible and reviewed in the pull request.

```bash
# regenerate (writes every snapshot, then skips)
GREENCI_REGENERATE_GOLDEN=1 uv run --project core pytest core/tests/test_engine_version.py

# confirm a clean pass afterwards
uv run --project core pytest core/tests/test_engine_version.py -q
```

Never regenerate to make CI green. Regenerate when you have explained, in the
PR, why the decision should change.

## What is and is not compared

Removed before comparing, because neither carries detection meaning:

- `tool.version` — the package version, which moves for packaging and CLI-wording
  changes that alter no finding
- `reproducibility.note` — prose that may be reworded

Everything else is frozen: every finding in full (`trace`, `fix_site`,
`confidence`, `unit`, `language`), `summary` (`counts`, `fix_sites`), the
`tool.engine` / `tool.engine_version` pair, and the whole `reproducibility` block
apart from `note` — notably `rules_digest`, `rule_ids`, `files_scanned`,
`files_skipped`, `parse_errors` and `units_analyzed`.

`rules_digest` is kept deliberately: a silent rule edit is a decision change, so
it must trip this test rather than slip through a separate snapshot set.

Paths in the payload are relative to the fixture root, so these files do not
depend on where the repository is checked out.

## Adding or removing a fixture

Edit `FIXTURES` in `core/tests/test_engine_version.py`. A test fails if a fixture
path disappears (a missing tree must not shrink the frozen surface silently) and
another fails if a `*.json` here has no matching fixture (a stale decision must
not outlive its tree).
