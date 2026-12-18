# Write-denial testing

A write-denial case blocks some of an operator's API writes for a while, then
lifts the block, and checks how the operator copes. It targets a common class
of operator bugs: an API write fails, and the operator drops the error, reports
success anyway, or never retries.

The block is a ValidatingAdmissionPolicy that matches only the operator's
ServiceAccount, so the harness and other clients can still write the same
objects. It runs in vanilla mode and needs no instrumented build. The operator
sees the same error it would get from a real admission webhook, policy engine
or quota.

## Case kinds

| Kind | Blocked write | What the workload does |
| --- | --- | --- |
| `create-at-start` | CREATE of a child | Blocks first, then creates the parent |
| `update` | UPDATE or PATCH of a child | Waits for a healthy parent, blocks, then changes the parent |
| `delete` | DELETE of a child | Waits for a healthy parent, blocks, then changes or removes the parent so the child must go |
| `status` | UPDATE of the parent's status | Waits for a healthy parent, blocks, then changes the parent |

Each rule must deny its kind's operation. It may also deny other operations on the
same target, for example CREATE in an `update` case, so an operator that deletes
the child to get around the failed update cannot create it again.

A case lists one or more rules (group, version, resource, optional `status`
subresource, namespace, and an exact name or a `prefix*`). It also gives a
probe write that the harness makes as the operator to prove the block.

## Run sequence

1. Prepare prerequisites and, except for `create-at-start`, wait for a healthy
   baseline.
2. Apply the policy. Poll a server-side dry run of the probe write, made as the
   operator (`--as`), until the API server rejects it with the case's message.
   The same dry run by the harness user must succeed.
3. Read the denial count from `apiserver_validating_admission_policy_check_total`.
   The count includes dry runs, so it is read after the last proof request.
4. Create the parent or run the adapter's trigger, then hold the block for
   `deny_seconds`, sampling the parent and the denial count.
5. Read the count again, collect the evidence that the failure surfaced, and
   switch the binding to `Audit`. Poll the probe until it is no longer denied.
6. Wait up to `--recovery-timeout` for the adapter's healthy predicate to hold
   for `--stable-seconds`.
7. Delete the policy and binding. A cleanup failure turns the run into a
   harness error.

## Checks and verdicts

The denial message is `sieve write denial <case-id>`. The API server includes it
in the error the operator receives, so the runner can search for it.

| Check | Passes when | Failure means |
| --- | --- | --- |
| `write_attempted` | The operator's denial count rose during the hold | The case is not judged (`not_exercised`) |
| `failure_surfaced` | The message appears in an operator log line, a Warning event on the parent, or the parent's status | `weak_finding` |
| `no_false_ready` (required cases only) | The parent did not report ready once `--stable-seconds` had passed since the first denied write | `strong_finding` |
| `recovered` | The healthy predicate held after the lift | `strong_finding` |

`harness_error` covers an unproven block or lift, a failed command, an
unready baseline, and failed cleanup. Those runs have no
`semantic-outcome.json` and no `FINISH-SIEVE-TEST` marker.

The grace in `no_false_ready` matters when the parent's ready flag does not
track its generation: the old status can stand until the operator writes the
failure.

Each case also picks the status reason the API server returns. `Invalid`
(422) is the admission policy default. `Forbidden` (403) is what webhook
policy engines and ResourceQuota return. Operators can treat the two
differently, so a case can be defined in both forms.

A strong finding is a lead, not a defect claim. Before calling it a defect,
review the operator's source and upstream history. Some writes are optional by
design, so a weak finding can be expected behavior.

`write-denial-control-<case-id>` runs the same setup and trigger with no block.
It must pass before a denial result for that case is trusted.

## Adding an adapter

Put `denial_target.py` in the profile's `workloads` directory and expose
`ADAPTER`, an object with:

- `operator_username`: `system:serviceaccount:<namespace>:<name>`
- `operator`: an `OperatorRef` (namespace, Deployment, container) for logs
- `field_managers`: the operator's `managedFields` manager names (leave empty to
  discover them with the catalog)
- `catalog_case`: the case whose setup the catalog run uses
- `cases()`, `prepare`, `create_parent`, `parent`, `parent_ready`,
  `baseline_ready`, `trigger`, and `healthy`, as described in
  `src/sieve_tool/workloads/write_denial.py`
- optionally `describe(case, api)`: a small dict naming the state of the
  children `healthy` checks. The runner records it with the parent's final
  status under `recovery.final`, so a failed recovery shows what was missing.

Then route the workloads from the profile's `workload.py`. `WRITE_DENIAL`
sends every `write-denial-*` workload to the runner with `denial_target.ADAPTER`:

```python
from sieve_tool.workloads.registry import WRITE_DENIAL, dispatch

ROUTES = {**WRITE_DENIAL, "other-workload": run_other}

if __name__ == "__main__":
    raise SystemExit(dispatch(ROUTES, run_default))
```

## Running

```sh
uv run --locked sieve vanilla -c PROFILE -w write-denial-catalog -r IMAGE_NAMESPACE
uv run --locked sieve vanilla -c PROFILE -w write-denial-control-CASE -r IMAGE_NAMESPACE
uv run --locked sieve vanilla -c PROFILE -w write-denial-CASE -r IMAGE_NAMESPACE
uv run --locked sieve report --write-denial --results runs/vanilla
```

`write-catalog.json` lists each object the operator wrote and the cases that
cover it. Writes with no covering case are candidates for new cases.
