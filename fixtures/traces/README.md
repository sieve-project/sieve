# Trace behavior fixtures

Most cases hold a coordinator trace and the expected decoded fields, operation
intervals, graph vertices and edges, derived differences and counters, and
generated plans. Compression and relaxed reconciler boundaries are checked
separately (`expected-<compress>-<loosen>.json.gz`). `dual-informer` holds only
a trace; its test checks the cache histories and observer selection directly.

| Case | Covers |
| --- | --- |
| `secret-generator`, `rabbitmq` | Real learning runs |
| `interleaved` | Out-of-order IDs, concurrent reconcilers, Get and List reads, null and missing objects, trivial reconciles, writes outside a reconciler, and operations cut off at the end of a trace |
| `annotated` | Annotated writes outside a reconciler and their filtering |
| `dual-informer` | Separate cache histories for a full-object and a metadata-only informer on the same resource (External Secrets) |

Two existing behaviors are kept on purpose. An annotated write inside a
reconciler is unsupported, because its event has no `set_range`. The decoded
`from_cache` flag is kept as it is. Changing either is a separate behavior
change.

Traces from real runs have credentials replaced with numbered fixture values,
annotations and managed fields removed, and ordinary log lines blanked so line
positions stay the same. In `dual-informer`, the three metadata-only Secret
receipts are marked `metadata-informer`.

Files are gzip-compressed. Read one with `gzip -dc PATH`. CI only compares the
expectations; it does not regenerate them.
