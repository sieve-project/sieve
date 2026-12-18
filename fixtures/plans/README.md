# Plan contract fixtures

`restart.yaml` and `missed-state.yaml` are Secret Generator schedules. Both the
Python and Go validators load them. `missed-state.yaml` includes the reviewed
Secret-reconciler scope for plan 7. `invalid-cases.json` applies one mutation
at a time to `restart.yaml`, and both validators must reject every case.

`generation/cases.yaml` records complete generator outputs: create, delete,
update, patch, status writes, annotated calls, all three missed-state branches
and both stale-state pause timings. Tests compare whole plans, including
occurrence counts, expressions and optional fields.

Changing these files changes fault behavior, so review it on its own. CI does
not regenerate them.
