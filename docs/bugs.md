# Bugs found by Sieve

## Newer controller profiles

| Bug | Controller | Found with | Status |
| --- | --- | --- | --- |
| [cloudnative-pg#12094](https://github.com/cloudnative-pg/cloudnative-pg/issues/12094): a failed copy of the default monitoring ConfigMap can stop a new Cluster from starting | cloudnative-pg | `default-metrics-lease-blocked` workload | Open |
| [prometheus-operator#8960](https://github.com/prometheus-operator/prometheus-operator/issues/8960): a recreated Prometheus can report Available while its StatefulSet has the old owner UID | prometheus-operator | `owner-handoff-rejected` workload | Fixed by [#8961](https://github.com/prometheus-operator/prometheus-operator/pull/8961) |
| [prometheus-operator#8982](https://github.com/prometheus-operator/prometheus-operator/issues/8982): a replacement Prometheus can report Available with zero replicas while the old StatefulSet is terminating | prometheus-operator | `owner-handoff-finalizer` workload | Fixed by [#8984](https://github.com/prometheus-operator/prometheus-operator/pull/8984) |
| [prometheus-operator#9117](https://github.com/prometheus-operator/prometheus-operator/issues/9117): a StatefulSet update rejected by an admission policy can delete Prometheus | prometheus-operator | [Write denial](faults/write-denial.md) | Open, fix proposed in [#9118](https://github.com/prometheus-operator/prometheus-operator/pull/9118) |
| [keda#8372](https://github.com/kedacore/keda/issues/8372): changing `scaleTargetRef.name` can restore the new target to the old target's replica count | keda | `target-handoff` workload | Open, fix proposed in [#8397](https://github.com/kedacore/keda/pull/8397) |
| [helm-controller#1653](https://github.com/fluxcd/helm-controller/issues/1653): a controller restart during upgrade can lose release history and prevent rollback | helm-controller | Intermediate state, `failed-upgrade-remediation` | Open |
| [kustomize-controller#1803](https://github.com/fluxcd/kustomize-controller/issues/1803): a failed apply stage can leave resources created by an earlier stage out of inventory | kustomize-controller | `partial-apply-rejected` workload | Open, confirmed by a maintainer |
| [opentelemetry-operator#5964](https://github.com/open-telemetry/opentelemetry-operator/issues/5964): a recreated ClusterObservability reports Ready while Collectors still reference the deleted instance | opentelemetry-operator | `cluster-ownership-handoff-blocked` workload | Open |

## OSDI'22 evaluation

These are the bugs reported in the [OSDI'22 paper](https://www.usenix.org/conference/osdi22/presentation/sun).
[Reproduction steps](reprod.md) cover the intermediate, stale and unobserved
state bugs.

### [datastax/cass-operator](https://github.com/datastax/cass-operator)
https://k8ssandra.atlassian.net/browse/K8SSAND-559 confirmed (stale state)
<!-- previously https://github.com/datastax/cass-operator/issues/412 -->

https://k8ssandra.atlassian.net/browse/K8SSAND-1023 confirmed and fixed by us (intermediate state)

https://k8ssandra.atlassian.net/browse/K8SSAND-1362 pending (intermediate state)

### [instaclustr/cassandra-operator](https://github.com/instaclustr/cassandra-operator)
https://github.com/instaclustr/cassandra-operator/issues/398 confirmed and fixed by us (unobserved state)

https://github.com/instaclustr/cassandra-operator/issues/400 confirmed and fixed by us (indirect, data structure misuse)

https://github.com/instaclustr/cassandra-operator/issues/402 confirmed and fixed by us (stale state)

https://github.com/instaclustr/cassandra-operator/issues/407 confirmed and fixed by us (stale state)

https://github.com/instaclustr/cassandra-operator/issues/410 pending (indirect, application specific)

### [Orange-OpenSource/casskop](https://github.com/Orange-OpenSource/casskop)
https://github.com/Orange-OpenSource/casskop/issues/316 confirmed and fixed by us (stale state)

https://github.com/Orange-OpenSource/casskop/issues/321 confirmed (stale state)

https://github.com/Orange-OpenSource/casskop/issues/342 confirmed (unobserved state)

https://github.com/Orange-OpenSource/casskop/issues/370 confirmed and fixed by us (intermediate state)

### [elastic/cloud-on-k8s](https://github.com/elastic/cloud-on-k8s)
https://github.com/elastic/cloud-on-k8s/issues/5249 confirmed and fixed by us (stale state)

https://github.com/elastic/cloud-on-k8s/issues/5274 confirmed (stale state)

### [percona/percona-server-mongodb-operator](https://github.com/percona/percona-server-mongodb-operator)
https://jira.percona.com/browse/K8SPSMDB-430 confirmed and fixed by us (stale state)

https://jira.percona.com/browse/K8SPSMDB-433 confirmed (stale state)

https://jira.percona.com/browse/K8SPSMDB-434 confirmed and fixed by us (indirect, NPE)

https://jira.percona.com/browse/K8SPSMDB-438 confirmed (stale state)

https://jira.percona.com/browse/K8SPSMDB-578 confirmed and fixed by us (intermediate state)

https://jira.percona.com/browse/K8SPSMDB-579 confirmed and fixed by us (intermediate state)

https://jira.percona.com/browse/K8SPSMDB-585 confirmed (unobserved state)

https://jira.percona.com/browse/K8SPSMDB-590 confirmed and fixed (indirect, potential new pattern)

https://jira.percona.com/browse/K8SPSMDB-591 pending (indirect, application specific)

### [Orange-OpenSource/nifikop](https://github.com/Orange-OpenSource/nifikop)
https://github.com/konpyutaika/nifikop/issues/49 confirmed and fixed (intermediate state)
<!-- previously https://github.com/Orange-OpenSource/nifikop/issues/130 -->

https://github.com/konpyutaika/nifikop/issues/79 confirmed (intermediate state)

https://github.com/konpyutaika/nifikop/issues/86 pending (indirect)

### [rabbitmq/cluster-operator](https://github.com/rabbitmq/cluster-operator)
https://github.com/rabbitmq/cluster-operator/issues/648 confirmed and fixed by us (stale state)

https://github.com/rabbitmq/cluster-operator/issues/653 confirmed and fixed by devs (stale state)

https://github.com/rabbitmq/cluster-operator/issues/758 confirmed (unobserved state)

https://github.com/rabbitmq/cluster-operator/issues/782 confirmed and fixed by devs (intermediate state)

### [percona/percona-xtradb-cluster-operator](https://github.com/percona/percona-xtradb-cluster-operator)
https://jira.percona.com/browse/K8SPXC-716 confirmed and fixed by us (stale state)

https://jira.percona.com/browse/K8SPXC-725 confirmed (stale state)

https://jira.percona.com/browse/K8SPXC-763 confirmed (stale state)

https://jira.percona.com/browse/K8SPXC-896 confirmed and fixed by us (intermediate state)

https://jira.percona.com/browse/K8SPXC-897 confirmed and fixed by us (intermediate state)

https://jira.percona.com/browse/K8SPXC-918 confirmed (unobserved state)

https://jira.percona.com/browse/K8SPXC-979 pending (intermediate state)

### [yugabyte/yugabyte-operator](https://github.com/yugabyte/yugabyte-operator)
https://github.com/yugabyte/yugabyte-operator/issues/33 pending (indirect, crd error)

https://github.com/yugabyte/yugabyte-operator/issues/35 pending (stale state)

https://github.com/yugabyte/yugabyte-operator/issues/36 pending (stale state)

https://github.com/yugabyte/yugabyte-operator/issues/39 pending (unobserved state)

https://github.com/yugabyte/yugabyte-operator/issues/43 pending (indirect, application specific)

### [pravega/zookeeper-operator](https://github.com/pravega/zookeeper-operator)
https://github.com/pravega/zookeeper-operator/issues/312 confirmed and fixed by us (stale state)

https://github.com/pravega/zookeeper-operator/issues/314 confirmed and fixed by us (stale state)

https://github.com/pravega/zookeeper-operator/issues/410 confirmed (indirect, potential new pattern)

https://github.com/pravega/zookeeper-operator/issues/453 pending (unobserved state)
