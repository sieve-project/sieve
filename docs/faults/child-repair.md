# Child repair

A child repair case deletes or corrupts an object that the operator owns, while
leaving its parent alone, and checks that the operator puts the child back.
It targets operators that only reconcile when the parent changes, or that
repair a deleted child but not a changed one.

Child repair runs in vanilla mode and needs no instrumented build. It can also
be learned and tested like any other workload, so the restart and missed-state
faults apply while the operator repairs the child.

## Workloads

| Workload | What it does to the child |
| --- | --- |
| `delete-child` | Deletes it with a UID precondition. Repair needs a new child with a new UID. |
| `drift-child` | Changes one field with a UID-tested patch. Repair needs the field restored. |

Profiles can add variants. cert-manager's `delete-child-miss-*-updates` and
`drift-child-miss-*-updates` send quick parent, issuer or child updates first,
so learned plans can make the operator miss some of them.

## Run sequence

1. Run the profile's setup, then wait until the parent and child exist, the
   child is controlled by the parent, and the profile's `healthy` check passes.
2. Record both objects, then delete or patch the child. The API response must
   name the original child. A drift case must also show the new value in the
   response, so a patch that did nothing fails here.
3. Wait up to `--repair-timeout` seconds for repair. The parent's UID,
   generation and spec must not change while waiting. The child must be owned
   by the parent and pass `healthy`; after a deletion it must also have a new
   UID.
4. Keep checking for `--settle-seconds` (15 by default). A repair that does
   not hold fails.

`repair-observations.json` records the objects before and after, the mutation
response and a status: `repaired`, `setup_failed`, `mutation_failed`,
`parent_changed`, `repair_timeout` or `repair_lost`. It is written on failure
too. Only a repaired run writes `FINISH-SIEVE-TEST`. API calls are journaled
under `repair-commands/`.

A failure is a lead, not a defect claim. Some operators document that they only
watch the parent, so check the operator's watches and upstream history first.

## Adding a profile

Write a target with four methods and pass it to
`sieve_tool.workloads.child_repair.run`:

- `setup(wait)`: create the parent and anything it needs. `wait(predicate,
  description)` polls until the predicate is true or the timeout passes.
- `observe()`: return `{"parent_after": ..., "child_after": ...}`, with `None`
  for a missing object.
- `healthy(observation)`: whether the child has the content the parent asks for.
- `mutate(workload, child)`: delete or change the child and return a
  `Mutation(response, observed)`. `delete_child` and `mutate_secret` cover the
  common cases.

```python
from sieve_tool.workloads.child_repair import run


def main(arguments):
    return run(arguments, SecretTarget(), timeout=300)
```

Route `delete-child` and `drift-child` to `main` from the profile's
`workload.py`. See `controllers/rabbitmq-operator/workloads/child_repair.py` for
a Service and `controllers/kubernetes-secret-generator/workloads/child_repair.py`
for a Secret.

## Running

```sh
uv run --locked sieve vanilla -c PROFILE -w delete-child -r IMAGE_NAMESPACE
uv run --locked sieve vanilla -c PROFILE -w drift-child -r IMAGE_NAMESPACE
```
