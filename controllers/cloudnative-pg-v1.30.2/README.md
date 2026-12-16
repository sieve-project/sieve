# CloudNativePG v1.30.2

Release profile for the `default-metrics-lease` workload. It builds CloudNativePG
v1.30.2 (`30cca36d`) with Go 1.27.4 and client-go v0.37.2, and runs the workload
from `controllers/cloudnative-pg/workloads`. The workload, its checks and the
results are described in `controllers/cloudnative-pg/README.md`.

This release includes the start-up Lease gate from v1.30.1, so a failed copy of
the default monitoring ConfigMap stops the Cluster from starting instead of
leaving it healthy without a primary Lease.
