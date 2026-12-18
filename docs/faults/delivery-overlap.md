# Delivery overlap

Controllers are meant to be level triggered: a reconcile that reads an old input
should be followed by one that reads the new input. A delivery overlap case
makes that happen on purpose. It holds one reconcile after it has read an older
parent, delivers a newer parent to the informer, then lets the held reconcile
finish. Any wrong final state comes from the operator acting on the old read.

The case has two parts: test-mode observations that record which reconcile read
which input, and a scheduler hold that forces the overlap.

## Observations

`coverageResources` in a test plan lists up to sixteen exact
`resource/namespace/name` keys. For those objects the instrumented operator
reports when each annotated reconcile begins and ends, every successful cache
Get, and every completed informer delivery. Wildcards are rejected. Plans
without the field emit nothing new. These records need a test-mode image built
after the hooks were added; older images do not emit them.

`sieve metadata coverage` reads a collected coordinator log and the workload's
observations and looks for this order:

1. an identified reconcile begins;
2. it reads an older acknowledged input;
3. the informer begins delivering a newer input for the same UID, with the
   exact spec, generation, phase and resourceVersion the API accepted;
4. that delivery completes;
5. the same reconcile on the same controller instance ends.

```sh
uv run --locked sieve metadata coverage RESULT/sieve-server.log \
  --observations RESULT/metadata-observations.json \
  -o review/metadata-coverage.json
```

Exit status 0 means at least one witness was found; 1 means none, or the
evidence was invalid. This shows that an input arrived during a reconcile that
had read an older one. It does not show two reconciles of the same key running
at once.

## Holding a read

`deliveryOverlap` turns the observation into a fault:

```yaml
workload: metadata-labels-overlap
actions: []
coverageResources:
  - externalsecret/default/sieve-metadata-subject
deliveryOverlap:
  mode: hold
  resourceKey: externalsecret/default/sieve-metadata-subject
  reconciler: github.com/external-secrets/external-secrets/pkg/controllers/externalsecret.(*Reconciler).Reconcile
  holdPhase: metadata-2-change
  releasePhase: metadata-3-remove
  timeoutSeconds: 20
```

- `mode` is `observe` or `hold`. `observe` runs the same schedule without a
  hold and serves as the control.
- `resourceKey` must also be in `coverageResources`, and `actions` must be
  empty.
- `reconciler` is the exact function name, including a pointer receiver.
- `holdPhase` and `releasePhase` are distinct values of the
  `sieve.testing/state` label.
- `timeoutSeconds` is 1 to 60.

The coordinator holds the first full cache Get, by the named reconciler, of the
parent in `holdPhase`. Metadata-only reads do not arm it. It releases the call
only after the informer completes delivery of the same UID at the next
generation in `releasePhase`. Other reconciles, workers and objects keep
running. A deadline, cancellation or observer error ends the attempt and
releases the call.

The workload drives the hold. It reads the coordinator's state from inside the
kind node:

```sh
/sieve/coordinator/sieve-coordinator overlap status --timeout-seconds 25
/sieve/coordinator/sieve-coordinator overlap held --timeout-seconds 25
/sieve/coordinator/sieve-coordinator overlap completed --timeout-seconds 25
```

In hold mode it waits for `held`, checks the held UID, generation and
reconcile, submits the next update, then waits for `completed` with the
release version before checking convergence.

## Proof

A hold counts only when the trace shows the full begin, Get, delivery, end
order, and the coordinator recorded one matching hold, release and completion
that agree with the workload's receipts. The hold must be bound to the version
actually read, and the release to the newer accepted input. A finished process
alone proves nothing. `sieve report --proofs` lists physical proof, semantic
outcome and raw oracle alarms separately.

## Running

Generate matched control and fault plans with `sieve metadata plan` (see
[metadata histories](metadata-histories.md#exploring-hold-points)), rebuild the
test images, run the control first, then the fault:

```sh
uv run --locked sieve build -c external-secrets -m test -r IMAGE_NAMESPACE
uv run --locked sieve test -c external-secrets -p CASE/control.yaml -r IMAGE_NAMESPACE
uv run --locked sieve test -c external-secrets -p CASE/fault.yaml -r IMAGE_NAMESPACE
```
