# CloudNativePG v1.30.2

CloudNativePG v1.30.2 at commit `30cca36d32328a78dc96c51db966ce629d5b72db`, with
Go 1.27.4 and client-go v0.37.2. `deploy.sh` checks the v1.30.2 release manifest
by SHA256 and uses the same operator Deployment as `cloudnative-pg`, with only
the image and Sieve tag changed.

This profile runs `default-metrics-lease` and `default-metrics-lease-blocked`
from `controllers/cloudnative-pg/workloads`; see the
[CloudNativePG profile](../cloudnative-pg/README.md) for what they check.
v1.30.2 includes the start-up Lease gate from v1.30.1, so a failed copy of the
default monitoring ConfigMap stops the Cluster from starting instead of leaving
it healthy without a Lease.

## Running

```sh
uv run --locked sieve build -c cloudnative-pg-v1.30.2 -m all -r REGISTRY
uv run --locked sieve vanilla -c cloudnative-pg-v1.30.2 -w default-metrics-lease -r REGISTRY
uv run --locked sieve vanilla -c cloudnative-pg-v1.30.2 -w default-metrics-lease-blocked -r REGISTRY
```
