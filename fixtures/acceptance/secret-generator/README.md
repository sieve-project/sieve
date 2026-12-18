# Secret Generator acceptance schedules

The twelve schedules that the acceptance suite replays. `suite.json` records
their SHA-256 hashes and the pinned controller and Kubernetes versions. Five
schedules restart the controller; seven make it miss an intermediate state by
holding a read.

The two-case smoke selection uses restart plan 1 and missed-state plan 7.
Plan 7 carries a reviewed `pauseBy` scope on the Secret reconciler, so the
StringSecret reconciler can recreate the Secret that the resume trigger needs.

Learning still runs twice per acceptance run. The suite replays these fixed
schedules against the fresh reference instead of newly generated plans, whose
identities can change. Do not update hashes or schedules to make a failing run
pass; review any behavior change on its own.
