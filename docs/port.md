## Testing a new controller:
To test a new controller using Sieve, please first run `uv run --locked sieve controller init your-controller`.
It will create a folder like this
```
controllers/
  |- your-controller/
    |- config.json
    |- build/
      |- build.sh
    |- deploy/
      |- deploy.sh
    |- workloads/
      |- workload.py
```
It takes four steps to get started with testing the controller:
1. provide the Dockerfile and necessary steps to build the controller in `build.sh`
2. provide the necessary files to deploy the controller and the steps to deploy in `deploy.sh`
3. provide test workloads
4. fill in the `config.json`

### Build
The first step is to make Sieve able to instrument and build the controller image.

Sieve's instrumentation is automatic. It will download the `controller-runtime` and `client-go` libraries required by the controller, instrument the libraries and modify the `go.mod` file of the controller to point to the instrumented libraries. The instrumented libraries are stored in the `sieve-dependency/` folder. To make sure the controller can be successfully built, please copy the Dockerfile used for building the controller image to the `your-controller/build/Dockerfile` and modify the Dockerfile, typically by adding `COPY sieve-dependency/ sieve-dependency/`. As an example, see the [`Dockerfile`](../controllers/zookeeper-operator/build/Dockerfile#L17) we prepared for the zookeeper-operator.

Besides, the user also needs to fill the `your-controller/build/build.sh` with the commands to build the controller images. The script is supposed to be run by Sieve in the controller project directory to build the image with the modified Dockerfile. As an example, please refer to the [`build.sh`](../controllers/zookeeper-operator/build/build.sh) we prepared for the zookeeper-operator.

After that, please specify following entries in `your-controller/config.json`:
- `github_link`: the link to git clone the controller project
- `commit`: the commit to build and test
- `kubernetes_version`: the version of Kubernetes to test the controller with (e.g., v1.23.1)
- `client_go_version`: the version of the `client-go` used by the controller
- `dockerfile_path`: the relative path from the cloned controller project to the Dockerfile in the project
- `controller_image_name`: the name of the image built by `your-controller/build/build.sh` (e.g., your-controller/latest)

Now run `uv run --locked sieve build -c your-controller -m learn`. This command will do the following:
1. download the controller project to `.cache/controllers/your-controller`
2. download and instrument the `controller-runtime` and `client-go` libraries used by the controller
3. copy the instrumented libraries to `.cache/controllers/your-controller/sieve-dependency`
4. modify the `.cache/controllers/your-controller/go.mod` to add the instrumented libraries as dependency
5. copy the (modified) Dockerfile provided by the user to `dockerfile_path` inside `.cache/controllers/your-controller`
6. copy the `build.sh` provided by the user to `.cache/controllers/your-controller`
7. run the `build.sh` to build the image


### Deploy
The second step is to make Sieve able to deploy the controller in a kind cluster.

The user needs to copy the necessary files (e.g., YAML files for installing the controller deployment, CRDs and other resources) to `your-controller/deploy`. The user also needs to modify the controller deployment by doing the following:
1. Add a label: `sievetag: your-controller`. So sieve can find the pod during testing. See [this example](../controllers/zookeeper-operator/deploy/default_ns/operator.yaml#L10).
2. Set the controller image repo name to `${SIEVE-DR}`, and set the image tag to `${SIEVE-DT}`. So sieve can switch to different images when testing different bug patterns. See [this example](../controllers/zookeeper-operator/deploy/default_ns/operator.yaml#L21).
3. Import configmap `sieve-testing-global-config` as Sieve needs to pass some some configurations to the instrumented controller. See [this example](../controllers/zookeeper-operator/deploy/default_ns/operator.yaml#L44).
4. Specify env variables `KUBERNETES_SERVICE_HOST` and `KUBERNETES_SERVICE_PORT`. This is used for testing stale-stateing bugs. See [this example](../controllers/zookeeper-operator/deploy/default_ns/operator.yaml#L39).
5. Set `imagePullPolicy` to `IfNotPresent` so that the user does not need to push the image to a remote registry. See [this example](../controllers/zookeeper-operator/deploy/default_ns/operator.yaml#L27)
6. Set all the namespace to `default` as for now Sieve can only work with the default namespace

After that, please fill the `your-controller/deploy/deploy.sh` with the steps to deploy the controller to a Kubernetes cluster. As an example, please refer to the [`deploy.sh`](../controllers/zookeeper-operator/deploy/deploy.sh) we prepared for the zookeeper-operator.

please specify following entries in `your-controller/config.json`:
- `custom_resource_definitions`: the list of the custom resource definitions managed by the controller in lower case
- `controller_pod_label`: the `sievetag` label set to the controller pod
- `controller_deployment_file_path`: the relative path from `sieve` to the YAML file that is modified by the user

### Test
The last step is to prepare the end-to-end test workloads. The user needs to provide a command for Sieve to run the test workload by filling the `test_command` argument array in `your-controller/config.json`. The command should accept an argument to specify which test case to run. As an example, please refer to the [test command](../controllers/zookeeper-operator/config.json#L9) we used for the zookeeper-operator which calls a Python script. The Python script implements two test cases.

One common challenge to implement end-to-end test workloads is to know when the cluster becomes stable after each test command. For example, a single `kubectl` command that creates/updates/deletes the custom resource object might trigger a lot of controller actions that create/update//delete secondary objects that are owned by the custom resource object. The best practice is to wait until the cluster is stable before issuing the next command or ending the test workload, since this generates a stable cluster state sequence. Sieve detects bugs by checking cluster state sequence, and unstable sequence can lead to false alarms. Sieve provides APIs (e.g., `wait_for_pod_status`) for users to specify the waiting condition like waiting for certain status (terminated, running) of certain resource (pod, statefulset).

As an example, imagine that if the last command in the workload deletes the custom resource object, which will trigger a series of pod/statefulset deletions. If we do not end the test workload before all the objects are deleted, the end state might or might not contain the pod/statefulset objects depending on how fast Kubernetes GC is so in that particular run. And the inconsistency between the end states could make Sieve report many false alarms.

Of course, if a bug gets triggered and prevents the controller's action forever, it is not a false alarm bug an exciting true alarm. The `wait_for_pod_status` has a default timeout (i.e., 10min) which should be more than enough for most controller actions. If the timeout is reached, Sieve will report it as an alarm.

### Optional `config.json` keys
Keys appear in `config.json` in the same order as the fields of
`ControllerConfig` in `src/sieve_tool/config.py`. A profile needs only the
required keys above plus any of these:

- `annotated_reconcile_functions`: maps a source file to the reconcile function
  in it, so Sieve can tell which reconciler made each request.
- `container_name`: the controller container, when the Pod has more than one.
- `test_setting`: per-workload settings, keyed by workload name:
  - `num_workers`: extra kind worker nodes (not reconcile workers);
  - `num_apiservers`: API servers in the kind cluster;
  - `use_csi_driver`: install the CSI hostpath driver;
  - `process_timeouts`: overrides for the timeouts in `sieve_config.json`;
  - `write_trigger`: `occurrence` makes intermediate-state plans trigger on the
    Nth write to an object instead of on the state that write produces;
  - `independent_updates`: the workload changes objects on its own while the
    controller runs; unobserved-state plans then target updates the controller
    may miss, and a read pause must prove that it missed one;
  - `generated_name_prefixes`: `resource/namespace/prefix*` keys; writes to
    objects whose generated names start with a prefix are counted together.
- `end_state_checker_mask` and `state_update_summary_checker_mask`: fields or
  objects that differ between correct runs and must not raise alarms.
- `apis_to_instrument`: extra library functions to trace, for controllers whose
  important writes do not go through client-go directly.
- `cherry_pick_commits`: commits applied after checking out `commit`.
- `apimachinery_version`, `go_mod`, `vendored_controller_runtime_path`,
  `vendored_client_go_path`, `vendored_sieve_client_path`: for controllers that
  vendor their dependencies.
- `loosen_reconciler_boundary`: keep writes made outside a traced reconcile
  invocation instead of dropping them from the analysis.
- `metadata_subject`: see below.

If a profile copies files from the controller's repository, such as CRDs, RBAC
or a Dockerfile, add the upstream license as `UPSTREAM-LICENSE` in the profile
directory. Files that `deploy.sh` downloads and checks by SHA256 at deploy time
do not need it.

### Metadata history workloads (optional)
A controller that copies labels or annotations from a custom resource onto a
child object can opt into the bounded metadata history cases. Declare the
custom resource in `config.json`:

```json
"metadata_subject": {
    "kind": "Certificate",
    "resource": "certificate",
    "reconciler": "github.com/cert-manager/cert-manager/pkg/controller/certificates/issuing.(*controller).ProcessItem",
    "template_path": ["secretTemplate"]
}
```

- `kind`: the custom resource kind.
- `resource`: the lower-case resource name used in Sieve resource keys.
- `reconciler`: the reconcile function that handles it; it must also be listed
  in `annotated_reconcile_functions`.
- `template_path`: where, inside the resource's `spec`, the metadata copied to
  the child is declared.

`sieve metadata plan` then freezes control and fault plans for every declared
subject, and `sieve metadata report`, `summary` and `coverage` review the
executed cases. Sieve adds `test_setting` entries for the metadata workloads
and `bounded-sequences`; set an entry yourself only to change it. See
[metadata histories](faults/metadata-histories.md) for what the cases check.

### Workload faults (optional)
A profile can add [write denial](faults/write-denial.md) cases with a
`denial_target.py` adapter and [child repair](faults/child-repair.md) cases with
a small target class. Both run in vanilla mode.

Now you are all set. To test your controllers, just build the images:
```
uv run --locked sieve build -m all --kubernetes-version v1.24.10
uv run --locked sieve build -c your-controller -m all
```
First run Sieve learning stage
```
uv run --locked sieve learn -c your-controller -w your-test-workload-name --build-oracle
```
Sieve will generate the test plans for intermediate-states, unobserved-states and stale-states testing patterns in `runs/learn/<run-id>/your-controller/your-test-workload-name/learn/{intermediate-state, unobserved-state, stale-state}`.

If you want to run one of the test plans:
```
uv run --locked sieve test -c your-controller -p path-to-the-test-plan
```
Sieve will report any bugs it find after the test case is finished.

If you want to run all the test plans in a folder:
```
uv run --locked sieve test -c your-controller -p path-to-the-folder --batch
```
Results and raw logs are written under `runs/test/<run-id>/`. Use `--output <directory>` to choose a result root. Existing per-plan results are never overwritten.
You can focus on the test results that indicate potential bugs by
```
uv run --locked sieve report
```
and it will report
```
Please refer to the following test results for potential bugs found by Sieve
test-result-1
test-result-2
test-result-3
...
```

Each test result file contains information for debugging:
```
{
    "your-controller": {
        "your-test-workload": {
            "test": {
                "path-to-the-test-plan": {
                    "duration": xxx,
                    "injection_completed": xxx,
                    "workload_completed": xxx,
                    "number_errors": xxx,
                    "detected_errors": xxx,
                    "no_exception": xxx,
                    "exception_message": xxx,
                    "test_config_content": xxx,
                    "host": xxx
                }
            }
        }
    }
}
```
and you might need to look into the controller to figure out the bug.

To help diagnosis, you can reproduce the test failure by
```
uv run --locked sieve test -c your-controller -p path-to-the-test-plan
```
