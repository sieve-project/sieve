# Sieve: Automated Reliability Testing for Kubernetes Controllers/Operators

[![License](https://img.shields.io/badge/License-BSD%202--Clause-green.svg)](https://opensource.org/licenses/BSD-2-Clause)
[![Unit Tests](https://github.com/sieve-project/sieve/actions/workflows/unit-tests.yml/badge.svg)](https://github.com/sieve-project/sieve/actions/workflows/unit-tests.yml)
[![Instrumented Builds](https://github.com/sieve-project/sieve/actions/workflows/instrumented-builds.yml/badge.svg)](https://github.com/sieve-project/sieve/actions/workflows/instrumented-builds.yml)
[![Kind Image Build](https://github.com/sieve-project/sieve/actions/workflows/kind-image-build.yml/badge.svg)](https://github.com/sieve-project/sieve/actions/workflows/kind-image-build.yml)
[![Controller Image Build](https://github.com/sieve-project/sieve/actions/workflows/example-controller-image-build.yml/badge.svg)](https://github.com/sieve-project/sieve/actions/workflows/example-controller-image-build.yml)

1. [Overview](#overview)
2. [Faults](#faults)
3. [Requirements](#requirements)
4. [Getting started](#getting-started)
5. [Repository layout](#repository-layout)
6. [Bugs found by Sieve](#bugs-found-by-sieve)
7. [Contributing](#contributing)
8. [Learn more](#learn-more)
9. [Artifact evaluation](#artifact-evaluation)

## Overview

The Kubernetes ecosystem has thousands of controllers that manage applications
and platform features. A controller's correctness is critical, because it
manages deployment, scaling and configuration. Asynchrony, failures, network
issues and restarts can all break it, which leads to safety and liveness
violations.

Sieve helps developers test their controllers by injecting faults
deterministically and finding dormant bugs at development time. It does not
require changes to the controller, and it can reproduce the bugs it finds.

To use Sieve, port the controller and provide end-to-end workloads (see
[Getting started](#getting-started)). Sieve instruments the controller by
intercepting the event handlers in `client-go` and `controller-runtime`. It runs
in two stages. The learning stage runs a workload, traces the controller's
events and finds promising points to inject faults. It writes test plans, which
the testing stage executes. A test plan names the fault and the point in the
execution to inject it.

<p align="center">
  <img src="docs/sieve-arch.png" width="70%"/>
</p>

We welcome users who want to test their controllers with Sieve and are happy to
help port them.

## Faults

| Fault | What it does |
| --- | --- |
| Intermediate state | Restarts the controller in the middle of a reconcile, so it sees a partly updated cluster. |
| Unobserved state | Changes the interleaving of informer and reconciler goroutines so the controller misses some events. |
| Stale state | Points the controller at a lagging API server in an HA cluster. |
| [Write denial](docs/faults/write-denial.md) | Rejects some of the controller's API writes for a while, then checks that it reports the failure and recovers. |
| [Child repair](docs/faults/child-repair.md) | Deletes or changes an object the controller owns and checks that it is repaired. |
| [Metadata histories](docs/faults/metadata-histories.md) | Adds, changes and removes labels and annotations that the controller copies to a child. |
| [Delivery overlap](docs/faults/delivery-overlap.md) | Holds a reconcile after it reads an older input until a newer one is delivered. |

The first three are generated from a traced run. The rest are driven by a
controller's workloads. See [faults](docs/faults/README.md) for details.

## Requirements

* Linux on amd64 for builds and clusters; unit tests and style checks also run on macOS
* Docker, usable without sudo
* An image namespace for local tags; registry write access is needed only with `--push`
* [uv](https://docs.astral.sh/uv/getting-started/installation/); `uv sync --locked` installs the pinned Python environment
* [Go](https://go.dev/doc/install) 1.27.5 (the host toolchain; controller builds pin their own)
* [kind](https://kind.sigs.k8s.io/) and [kubectl](https://kubernetes.io/docs/reference/kubectl/kubectl/)

Run `uv run --locked sieve doctor` to check the host.

## Getting started

```sh
uv sync --locked
uv run --locked sieve --help
uv run --locked sieve build -m all --kubernetes-version v1.24.10
uv run --locked sieve build -c kubernetes-secret-generator -m all
uv run --locked sieve learn -c kubernetes-secret-generator -w create-update-recreate
uv run --locked sieve test -c kubernetes-secret-generator -p path/to/plan.yaml
uv run --locked sieve report
```

The first build makes the kind node images for the Kubernetes version in the
profile's `config.json`; the second builds the controller images. Learning runs
the workload twice, writes oracles to `runs/oracles/` and test plans to
`runs/learn/<run-id>/`. Add `--batch` to `sieve test` to run a folder of plans.
The [Secret Generator profile](controllers/kubernetes-secret-generator/README.md)
is a small complete example.

To test your own controller, start with `uv run --locked sieve controller init
NAME` and follow the [porting guide](docs/port.md). The
[architecture guide](docs/architecture.md) describes the execution flow and
module boundaries. Local settings go in `configs/local.json`; defaults ship with
the package.

## Repository layout

| Directory | Purpose |
| --- | --- |
| `src/sieve_tool/` | The `sieve` CLI: builds, runtime, analysis, oracles and shared workloads |
| `go/` | Client hooks, fault coordinator and instrumenter |
| `controllers/` | Controller profiles: build, deploy, workloads and README |
| `fixtures/` | Reviewed plans, traces and oracle results that tests compare against |
| `infra/` | Kubernetes storage manifests and optional Ansible provisioning |
| `tests/` | Unit, fixture contract and controller profile tests |
| `docs/` | Guides, fault descriptions and bug lists |
| `.cache/` | Downloaded sources, binaries and cluster setup (ignored) |
| `runs/` | Results, learned plans and learned oracles (ignored) |

## Bugs found by Sieve

Sieve found 46 bugs in 10 controllers for the OSDI'22 paper, and 8 more in 6
controllers since. They are listed [here](docs/bugs.md), with
[steps](docs/reprod.md) to reproduce the intermediate, unobserved and stale
state bugs. If you report a bug found with Sieve, we would appreciate a mention.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, tests, style checks and
dependency updates. We welcome feedback and
[contributions](https://github.com/sieve-project/sieve/issues/93). Please use
GitHub issues for questions and bug reports.

## Learn more

Talks:
* [OSDI 2022](https://www.youtube.com/watch?v=eEdTn9Mj4sE) (18 minutes)
* [KubeCon 2021](https://www.youtube.com/watch?v=6JnhjgOaZVk) (27 minutes)
* [HotOS 2021](https://www.youtube.com/watch?v=l1Ze_Xd7gME&list=PLl-7Fg11LUZe_6cCrz6sVvTbE_8SEobNB) (10 minutes)

Research papers:
* [Automatic Reliability Testing for Cluster Management Controllers](https://www.usenix.org/conference/osdi22/presentation/sun) <br>
Xudong Sun, Wenqing Luo, Jiawei Tyler Gu, Aishwarya Ganesan, Ramnatthan Alagappan, Michael Gasch, Lalith Suresh, and Tianyin Xu. In Proceedings of the 16th USENIX Symposium on Operating Systems Design and Implementation (OSDI'22), Carlsbad, CA, USA, Jul. 2022.
* [Reasoning about modern datacenter infrastructures using partial histories](https://sigops.org/s/conferences/hotos/2021/papers/hotos21-s11-sun.pdf) <br>
Xudong Sun, Lalith Suresh, Aishwarya Ganesan, Ramnatthan Alagappan, Michael Gasch, Lilia Tang, and Tianyin Xu. In Proceedings of the 18th Workshop on Hot Topics in Operating Systems (HotOS-XVIII), Virtual Event, May 2021.

Others:
* [Paper review](https://www.micahlerner.com/2022/07/24/automatic-reliability-testing-for-cluster-management-controllers.html) by [Micah Lerner](https://www.micahlerner.com/)
* [KBE Insider interview](https://www.youtube.com/watch?v=-W2gsCGRBN0)

## Artifact evaluation

To reproduce the evaluation results in [Automatic Reliability Testing for Cluster Management Controllers](https://www.usenix.org/conference/osdi22/presentation/sun), follow the instructions on the [osdi-ae branch](https://github.com/sieve-project/sieve/tree/osdi-ae#readme).
