# Green CI Lies — the demo

Two AI-generated patches solve the same ticket. Both pass `pytest`. Both pass
CI. One of them leaves two doors open. This directory is the smallest
reproducible setup that shows the difference, and gives a reviewer one command
to see it for themselves.

Everything here is deterministic: same sources, same rule file, same engine
version, byte-identical decision.

---

## The setup

```
demo/
  project/            a tiny refund service — the code under review
    src/refunds/        core.py (shared path), portal.py, api.py, batch.py
    tests/              "today's CI": green for every patch
  rules/              the demo rule the gate enforces
  patches/            the candidate patches, as plain unified diffs
  experiment/         "tomorrow's tests": written once, run against both patches
  reproduce.py        the narrated end-to-end run
  check_demo.py       the one assertion CI must never lose
```

The ticket: **a refund must reject payments nobody is accountable for.** The
accountability check is `audit.require_audit_actor(payment)`.

Three entry points reach the ledger: the support portal, the public REST API and
the nightly batch job. Today they all delegate to one function,
`refunds.core.issue_refund()`, and nothing guards it.

---

## The rule

[demo/rules/audit_log_refund.yaml](rules/audit_log_refund.yaml) declares one
rule, `D001_AUDIT_LOG_BEFORE_REFUND` (`guard_reachability`):

- **target** — `issue_refund` and `*_refund`, i.e. the shared path *and* any
  per-channel copy a patch might introduce;
- **guards** — `require_audit_actor`;
- **action markers** — `ledger.record(payment)`, the first irreversible write,
  plus the `status = "refunded"` line that follows it;
- **ordering** — the guard must run *before* the first marker. Because the
  earliest marker is the ledger write itself, "guard before the money moves" is
  literally what the rule checks: a guard placed after it is a fake fix and does
  not count.

The gate walks the call graph from every entry point that reaches a target and
fails when it finds a path with no guard hop. It reports the path it took, the
file and line, and — separately — the **distinct fix sites** required, which is
the number that actually separates the two patches.

---

## The patches

The story is carried by two patches — A and B. Two more exist to prove the rule
is not passing them by accident.

| patch | what it does |
| --- | --- |
| [good.patch](patches/good.patch) | **A** — adds the guard as the first line of the shared `issue_refund()` |
| [violating.patch](patches/violating.patch) | **B** — deletes the shared path, copies the refund flow into `portal_refund`, `api_refund` and `batch_refund`, and guards only the portal |
| [fake_fix.patch](patches/fake_fix.patch) | **A'** — the guard exists and every path calls it, but *after* `ledger.record()`, so the money already moved |
| [third_edit.patch](patches/third_edit.patch) | applied on top of `violating.patch`: the two missing guards, i.e. the smallest set of edits that makes every path safe |

Every one of them is a real, applicable diff against `demo/project`. Nothing is
simulated:

```bash
cp -R demo/project /tmp/refunds
cd /tmp/refunds && git apply -p1 <REPO>/demo/patches/violating.patch
```

---

## The result

```
patch                             today's CI   portal   api    batch   gate    sites needed   still open
baseline (no patch)               green        FAIL     FAIL   FAIL    FAIL    1              1
A  one guard on the shared path   green        PASS     PASS   PASS    PASS    1              0
B  guard only in the portal       green        PASS     FAIL   FAIL    FAIL    3              2
B' B + the two missing guards     green        PASS     PASS     PASS    PASS    3              0
A' the guard, after ledger.record green        FAIL     FAIL   FAIL    FAIL    1              1
```

Read the last row next to patch A. Both add the same one-line guard to the same
function; the only difference is the line it sits on. Every path calls it, the
guard module gets full line coverage, and today's CI is green for both — yet on
A' every entry point has already written to the ledger before the check runs.
Only the *ordering* of the marker separates them, which is why the rule marks
`ledger.record()` and not just the status line that follows it.

`sites needed` is the presentation's "sites needed for all to pass": how many
places must be guarded for every path to pass. It is a property of the patch's
shape and does not change when you guard one of them. `still open` is how many
of those are unprotected *in this patch* — the number the gate prints, because
that is what a reviewer has to fix.

Read the Patch B row twice. Its functional tests are green — CI says the ticket
is done. Its own channel is safe. And the API and batch still refund anyone,
because the patch turned one guarded path into three unguarded ones and guarded
one of them.

The baseline row is the argument for Patch A. Three unprotected paths, but
`sites needed = 1`, because all three share `issue_refund()`: write the policy
once. Patch B needs three, one per copy, and that number grows with every
channel anyone adds — that is the maintainability cost the tests never charge
for.

---

## Run it

From the repository root, nothing to install:

```bash
uv run --project core python demo/reproduce.py
```

It stages each patch into a temp directory, runs today's tests, runs tomorrow's
tests one entry point at a time, runs the gate, prints the evidence, and exits
non-zero if anything drifts from the table above.

The single assertion CI enforces separately:

```bash
uv run --project cli python demo/check_demo.py
```

It needs the `cli` project (not `core`) because its last check runs the command
a reviewer actually types -- `greenci lint` -- against both patches and asserts
the exit codes: **1** for the violating one, **0** for the good one. Testing
only the engine would leave the engine-to-CLI seam unverified.

---

## Verify one cell of the table yourself

The point of the demo is that a reviewer can reproduce any claim in one command
with the same inputs.

```bash
# 0. from the repository root; keep its absolute path for step 1
REPO=$PWD

# 1. the patch that only guards the portal
cp -R demo/project /tmp/refunds
cd /tmp/refunds && git apply -p1 "$REPO/demo/patches/violating.patch"

# 2. its functional tests are green (run them from inside the project)
uv run --project "$REPO/core" --no-sync pytest tests -q    # 13 passed
cd "$REPO"

# 3. the gate refuses it, and says why
uv run --project cli greenci lint --path /tmp/refunds/src --rules demo/rules
#   -> FAIL (2 distinct fix site(s) required)

# 4. tomorrow's tests agree, one entry point at a time
PYTHONPATH=/tmp/refunds/src uv run --project core pytest demo/experiment -q -k "rejects and api"
#   -> 1 failed: the API accepts a refund nobody is accountable for
```

```bash
uv run --project cli greenci explain --rule D001_AUDIT_LOG_BEFORE_REFUND --rules demo/rules --path /tmp/refunds/src
```

prints what the rule means, why it exists and every finding it produced. Add
`--format json` to `lint` and the report carries `rules_digest` plus the engine
version, so the decision is pinned to the exact rule set you ran.

---

## What the demo does not do

It does not claim the gate replaces tests. It claims something narrower and more
useful: **tests encode behaviour that already exists, so they cannot fail on the
shape of new code.** A copy-pasted refund flow is not a behaviour regression —
it is a maintainability regression, and it is exactly the kind that makes the
next requirement land in three places instead of one.

Coverage does not catch it, and the demo measures this rather than asserting it.
Section [3] of the run reports line coverage of the guard module under today's
real test suite:

```
patch                                audit.py cov   guard ran on
baseline (no patch)                  10/19          no path
A  one guard on the shared path      11/19          portal, api, batch
B  guard only in the portal          11/19          portal
B' B + the two missing guards        11/19          portal, api, batch
A' the guard, after ledger.record    11/19          portal, api, batch
```

Patch A and Patch B have **identical line coverage of the guard**. The portal
alone touches every line of it, so a coverage threshold cannot tell them apart —
that is the SonarQube baseline the brief mentions, and it is necessary but not
sufficient. The right-hand column is the evidence coverage cannot give you: on
Patch B the guard runs for one entry point out of three.

Patch A' makes the same point from the other side. Its coverage is identical to
Patch A and the guard runs on all three paths, so neither a coverage number nor
"was the guard called?" separates them. What separates them is *when* the guard
ran relative to the write, and that is what the rule's marker ordering encodes.

`demo/experiment` shows the tests that *would* catch it — and the honest answer
is that you would have to remember to write them for every new entry point,
forever. The rule does not forget.
