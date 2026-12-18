# Metadata histories

A metadata history case adds, changes and removes one label or annotation on a
custom resource whose template the operator copies onto a child object. It then
checks that the child ends up with exactly the metadata the parent asks for.
It targets operators that copy new entries but never remove old ones, or that
lose an update when several arrive close together.

Any profile can opt in by declaring a `metadata_subject` in `config.json`; see
[porting](../port.md#metadata-history-workloads-optional). cert-manager
(`spec.secretTemplate`) and External Secrets (`spec.target.template.metadata`)
declare one.

## Histories

Every history starts with no `sieve.testing/history` entry and has at most three
updates. `sieve.testing/keep=retained` stays declared throughout, so removing
the tested entry must not remove unrelated ones.

| Workload | History | Schedule |
| --- | --- | --- |
| `metadata-labels-settled` | add, change, remove a label | Wait for each update to converge |
| `metadata-labels-overlap` | the same | Wait for the add, then send change and remove without waiting |
| `metadata-annotations-settled` | add, change, remove an annotation | Wait for each update to converge |
| `metadata-annotations-overlap` | the same | Wait for the add, then send change and remove without waiting |

`--history-index` picks another history from the catalog: indexes 0 to 3 are
label histories and 4 to 7 annotation histories (add; add and change; add and
remove; add, change and remove).

The explorer adds two longer histories, each with three updates:

| History | Values |
| --- | --- |
| `remove-readd` | absent, one, absent, two |
| `restore-value` | absent, one, two, one |

Their workloads are named for the history and the hold point, for example
`metadata-labels-remove-readd-at-2-overlap`. They pair with a
[delivery overlap](delivery-overlap.md) hold after step 1 or step 2.

## Checks

Each update is a JSON patch that tests the parent's UID and previous spec. The
API response must show the requested spec. Then the runner checks:

- the parent is Ready for its current generation and the child is controlled
  by it;
- the child has every required entry and none of the removed ones;
- the final state holds for `--settle-seconds` (15 by default) on one Ready
  controller Pod, and a Pod restart resets that window;
- a fresh parent created directly in the final state produces an equivalent
  child: the same effective value, Secret type and monitored metadata. UIDs,
  names, timestamps, resourceVersions and certificate bytes are ignored.

Metadata can lag behind Ready, so a mismatch stays pending until the
convergence deadline (`--repair-timeout`, 180 seconds by default). A mismatch
left at the deadline is a violation. An API outage with no confirmed mismatch is
a convergence failure, not an operator defect.

The run writes `metadata-plan.json`, `metadata-observations.json` (inputs,
accepted updates and their times, parent and child snapshots, controller Pods
and monitor verdicts), `semantic-outcome.json`, and raw command journals under
`metadata-commands/`. Nothing is deleted during the run, so the evidence
survives a failure.

## Running

```sh
uv run --locked sieve learn -c cert-manager -w metadata-labels-overlap --build-oracle -r IMAGE_NAMESPACE
uv run --locked sieve test -c cert-manager -p PLAN -r IMAGE_NAMESPACE
```

To write a case's plan without a cluster:

```sh
uv run --locked python controllers/cert-manager/workloads/workload.py \
  metadata-labels-overlap OUTPUT/workload.log --plan-only
```

## Exploring hold points

`sieve metadata plan` freezes explorer cases for every profile with a metadata
subject, or for the profiles passed with `-c`. It starts nothing.

```sh
uv run --locked sieve metadata plan --max-cases 8 -o .cache/metadata-cases
```

`--max-cases` takes 1 to 16. Cases holding after step 2 come first, with
profiles interleaved. Each case directory has `case.json`, `control.yaml` and
`fault.yaml`; the two plans differ only in `observe` versus `hold`.
`exploration.json` records every file's SHA256. Existing output is never
overwritten.

Run each case's control and fault plan with `sieve test`, then pair the results
with the frozen selection:

```sh
uv run --locked sieve metadata report \
  --exploration .cache/metadata-cases/exploration.json \
  --case runs/test/RUN/CONTROL_CASE --case runs/test/RUN/FAULT_CASE \
  -o .cache/metadata-report.json
```

The report checks the frozen hashes, then counts attempts, controls, faults,
physically verified holds, covered update pairs and semantic results
separately. A hold counts as covered only with a healthy matched control that
saw every input, and a fault whose hold, release and end were all recorded. A
fault whose semantic check failed still counts as a verified hold. A control
that contains a hold is invalid. Repeating a case does not add coverage.

`sieve metadata summary --case DIR ... -o FILE` gives the same counts for the
fixed histories above, without an exploration file.

A strong finding is a lead. Review the raw evidence, reproduce it and check the
operator's upstream issues before calling it a new defect.
