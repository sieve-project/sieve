# Oracle behavior contracts

Each gzip JSON document holds oracle inputs and the reviewed expectations for
them: learned state, event counts, field masks, controller-family exclusions,
verdicts and saved result fields. `tests/contracts` compares the oracle against
them. CI never regenerates them.

| File | Covers |
| --- | --- |
| `secret-generator-all-pass.json.gz` | 12 Secret Generator test runs that all pass |
| `secret-generator-two-failures.json.gz` | The same 12 schedules, with two missed-state runs that did not complete |
| `operands.json.gz` | Missing and extra resources and fields, ownership, list order, type changes, event counts, panics, workload errors, incomplete injections and nonzero process exits |
| `learning.json.gz` | Differing fields, list positions, baseline resource identities and controller families during learning |

The Secret Generator documents come from real runs. Generated credentials are
replaced with numbered fixture values, already-masked annotations and managed
fields are removed, and logs keep only the lines that validation and panic
checks read. Plans are rendered with sorted YAML keys, so member order in the
JSON cannot change the saved plan text.

Known limitations, such as how learning treats type changes, are recorded as
they are. Read a document with `gzip -dc PATH`. Do not update an expectation to
make a change pass; review any verdict or masking change on its own.
