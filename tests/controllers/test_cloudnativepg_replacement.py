"""Pooler identity replacement through the public workload/Kubernetes boundary."""

import json
import os
import subprocess
import sys

import pytest

from support import ROOT, write_command


@pytest.fixture
def replacement_cluster(tmp_path):
    state = tmp_path / "cluster.json"
    command = tmp_path / "kubectl"
    write_command(
        command,
        r"""
import json,os,sys,time
from pathlib import Path
if sys.argv[1:]==['version','--client']:
 print(json.dumps({'clientVersion':{'gitVersion':'fixture'}}));raise SystemExit(0)
path=Path(os.environ['CNPG_REPLACEMENT_CLUSTER']);s=json.loads(path.read_text());a=sys.argv[1:]
if a[:2]==['--namespace','default']:a=a[2:]
verb=a[0]
def save():
 tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(s));tmp.replace(path)
def emit(obj):save();print(json.dumps(obj) if obj is not None else '')
def resource(kind,name,uid,spec):return {'apiVersion':'postgresql.cnpg.io/v1' if kind in ('Pooler','Cluster') else 'v1','kind':kind,'metadata':{'name':name,'namespace':'default','uid':uid,'generation':1,'resourceVersion':str(s.get('version',1))},'spec':spec}
def child(kind):
 p=s.get('pooler')
 if not p:return None
 old=s.get(kind)
 if s.get('scenario')=='old-owner' and old:return old
 obj=resource('Deployment' if kind=='deployment' else 'Service','sieve-pooler',kind+'-'+p['metadata']['uid'],{'replicas':p['spec']['instances']} if kind=='deployment' else {})
 if kind=='deployment':obj['spec']['template']=p['spec'].get('template',{'spec':{'containers':[{'name':'pgbouncer','readinessProbe':{'tcpSocket':{'port':5432},'periodSeconds':10,'timeoutSeconds':5,'failureThreshold':3,'successThreshold':1}}]}})
 if kind=='deployment' and (s.get('scenario')=='ignore-probe-override' or (s.get('scenario')=='reset-probe-after-replacement' and s.get('deleted'))):
  obj['spec']['template']=json.loads(json.dumps(obj['spec']['template']));obj['spec']['template']['spec']['containers'][0]['readinessProbe']['periodSeconds']=10
 obj['metadata']['ownerReferences']=[{'uid':p['metadata']['uid'],'kind':'Pooler','name':'sieve-pooler','controller':True}]
 obj['status']={'readyReplicas':p['spec']['instances'],'replicas':p['spec']['instances'],'observedGeneration':1}
 s[kind]=obj;return obj
if verb in ('apply','create'):
 obj=json.load(sys.stdin);k=obj['kind'].lower();s['version']=s.get('version',0)+1
 uid=k+'-'+str(s['version']);r=resource(obj['kind'],obj['metadata']['name'],uid,obj['spec']);r['metadata'].update(obj['metadata'])
 if k=='cluster':r['status']={'readyInstances':3,'currentPrimary':'sieve-db-1','targetPrimary':'sieve-db-1'}
 s[k]=r;emit(r)
elif verb=='get':
 k=a[1].split('.')[0].rstrip('s')
 if k in ('deployment','service'):emit(child(k))
 elif k=='pod' and len(a)>2 and a[2]=='sieve-client':
  s['client_status_reads']=s.get('client_status_reads',0)+1
  lag=s.get('scenario')=='client-status-lag' and s.get('stopped') and s['client_status_reads']<3
  obj=s['pod'];obj['status']={'phase':'Running','containerStatuses':[{'name':r,'state':{'terminated':{'exitCode':0}} if s.get('stopped',{}).get(r) and not lag else {'running':{}}} for r in ('pooler','direct')]};emit(obj)
 elif k=='pod':
  items=[]
  for i in range(1,4):
   obj=resource('Pod','sieve-db-'+str(i),'pod-'+str(i),{});obj['metadata']['ownerReferences']=[{'uid':s['cluster']['metadata']['uid'],'kind':'Cluster','controller':True}];obj['status']={'conditions':[{'type':'Ready','status':'True'}]};items.append(obj)
  if s.get('scenario')=='shared-cluster-label':
   obj=resource('Pod','sieve-pooler-xyz','pooler-pod',{});obj['metadata']['ownerReferences']=[{'uid':'pooler-replicaset','kind':'ReplicaSet','controller':True}];obj['status']={'conditions':[{'type':'Ready','status':'True'}]};items.append(obj)
  emit({'items':items})
 else:emit(s.get(k))
elif verb=='patch':
 k=a[1].split('.')[0].rstrip('s');obj=s[k];operations=json.loads(a[a.index('-p')+1])
 for op in operations:
  parts=op['path'].strip('/').split('/');parent=obj
  for part in parts[:-1]:parent=parent.setdefault(part,{})
  if op['op']=='test':
   if parent.get(parts[-1])!=op['value']:raise SystemExit('UID precondition failed')
  else:parent[parts[-1]]=op['value']
 s['version']+=1;obj['metadata']['resourceVersion']=str(s['version']);emit(obj)
elif verb=='delete':
 body=json.load(sys.stdin);obj=s['pooler']
 if body['preconditions']['uid']!=obj['metadata']['uid']:raise SystemExit('UID precondition failed')
 s.setdefault('deleted',[]).append(obj['metadata']['uid']);s['pooler']=None
 emit({'kind':'Status','status':'Success','details':{'uid':obj['metadata']['uid']}})
elif verb=='logs':
 route=a[a.index('-c')+1];seq=0
 while True:
  s=json.loads(path.read_text())
  if s.get('stopped',{}).get(route):break
  seq+=1;n=time.time_ns()+(15_000_000_000 if s.get('scenario')=='client-wall-forward-step' and s.get('deleted') else 0);offset=15_000_000_000 if s.get('scenario')=='client-monotonic-gap' and s.get('deleted') else 0;ok=not(s.get('scenario')=='client-corrupt' and s.get('deleted') and route=='pooler')
  print(json.dumps({'kind':'query','route':route,'host':route,'seq':seq,'started_ns':n,'ended_ns':n,'monotonic_started_ns':time.monotonic_ns()+offset,'monotonic_ended_ns':time.monotonic_ns()+offset,'ok':ok,'returncode':0,'timed_out':False,'stdout':'32|528|32\n' if ok else '31|496|31\n','stderr':''}),flush=True);time.sleep(0.01)
 if s.get('scenario')!='client-truncated':print(json.dumps({'kind':'terminal','route':route,'attempts':seq,'reason':'stop','ended_ns':time.time_ns()}),flush=True)
elif verb=='exec':
 if a[1]=='sieve-client':
  s.setdefault('stopped',{})[a[a.index('-c')+1]]=True;save();raise SystemExit(0)
 statement=a[-1]
 if 'pg_is_in_recovery' in statement:print('f' if a[1]=='sieve-db-1' else 't')
 elif 'json_agg' in statement:print(json.dumps([[i,'ack-'+str(i)] for i in range(1,32 if s.get('scenario')=='lost-data' and s.get('deleted') else 33)]))
 else:print('')
 save()
else:raise SystemExit('Unsupported operation')
""",
    )
    # Initialize the external executable before measuring scenario deadlines.
    subprocess.run(
        [str(command), "version", "--client"],
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return state, {
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "CNPG_REPLACEMENT_CLUSTER": str(state),
    }


def run_workload(tmp_path, environment, workload="pooler-replacement"):
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "controllers/cloudnative-pg/workloads/workload.py"),
            workload,
            str(tmp_path / "workload.log"),
            "--ready-timeout",
            "2",
            "--poll-interval",
            "0.01",
            "--replacement-delay",
            "0.01",
            "--observe-seconds",
            "0.05",
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_pooler_replacement_requires_new_identity_owned_children_and_database_data(
    tmp_path, replacement_cluster
):
    state, environment = replacement_cluster
    state.write_text(json.dumps({"scenario": "healthy"}))
    result = run_workload(tmp_path, environment)
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads((tmp_path / "replacement-observations.json").read_text())
    assert (
        evidence["old_pooler"]["metadata"]["uid"]
        != evidence["new_pooler"]["metadata"]["uid"]
    )
    assert (
        evidence["delete_response"]["details"]["uid"]
        == evidence["old_pooler"]["metadata"]["uid"]
    )
    assert evidence["new_pooler"]["spec"]["instances"] == 2
    assert len(evidence["database_rows"]) == 3
    checks = json.loads((tmp_path / "semantic-outcome.json").read_text())["checks"]
    assert checks and all(check["passed"] for check in checks)


@pytest.mark.parametrize(
    "scenario,failed_check",
    [
        ("old-owner", "replacement_owns_children"),
        ("lost-data", "acknowledged_sql_rows_preserved"),
    ],
)
def test_replacement_rejects_stale_ownership_and_missing_acknowledged_rows(
    tmp_path, replacement_cluster, scenario, failed_check
):
    state, environment = replacement_cluster
    state.write_text(json.dumps({"scenario": scenario}))
    result = run_workload(tmp_path, environment)
    assert result.returncode == 1, result.stdout + result.stderr
    evidence = json.loads((tmp_path / "replacement-observations.json").read_text())
    assert evidence["status"] == "semantic_failure"
    checks = json.loads((tmp_path / "semantic-outcome.json").read_text())["checks"]
    assert {c["name"]: c["passed"] for c in checks}[failed_check] is False
    assert "FINISH-SIEVE-TEST" not in (tmp_path / "workload.log").read_text()


def test_replacement_checks_only_database_pods_with_the_current_cluster_owner(
    tmp_path, replacement_cluster
):
    state, environment = replacement_cluster
    state.write_text(json.dumps({"scenario": "shared-cluster-label"}))
    result = run_workload(tmp_path, environment)
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads((tmp_path / "replacement-observations.json").read_text())
    assert set(evidence["database_rows"]) == {"sieve-db-1", "sieve-db-2", "sieve-db-3"}
    assert len(evidence["database_pods"]) == 3


@pytest.mark.parametrize(
    "scenario", ["healthy", "client-status-lag", "client-wall-forward-step"]
)
def test_replacement_client_measurements_cover_both_routes_and_recovery(
    tmp_path, replacement_cluster, scenario
):
    state, environment = replacement_cluster
    state.write_text(json.dumps({"scenario": scenario}))
    result = run_workload(tmp_path, environment, "pooler-replacement-clients")
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads((tmp_path / "replacement-observations.json").read_text())
    assert set(evidence["clients"]) == {"pooler", "direct"}
    for route in ("pooler", "direct"):
        records = [
            json.loads(line)
            for line in (tmp_path / ("client-" + route + ".jsonl"))
            .read_text()
            .splitlines()
        ]
        assert records[-1]["kind"] == "terminal"
        assert evidence["clients"][route]["attempts"] >= 6
        assert evidence["clients"][route]["recovered"] is True
    assert (
        evidence["client_events"]["clients_warm"]["wall_ns"]
        < evidence["client_events"]["delete_requested"]["wall_ns"]
    )


@pytest.mark.parametrize(
    "scenario,failed_check",
    [
        ("client-corrupt", "client_query_results_correct"),
        ("client-truncated", "continuous_client_evidence_complete"),
    ],
)
def test_replacement_does_not_accept_corrupt_or_incomplete_client_measurements(
    tmp_path, replacement_cluster, scenario, failed_check
):
    state, environment = replacement_cluster
    state.write_text(json.dumps({"scenario": scenario}))
    result = run_workload(tmp_path, environment, "pooler-replacement-clients")
    assert result.returncode == 1, result.stdout + result.stderr
    checks = json.loads((tmp_path / "semantic-outcome.json").read_text())["checks"]
    assert {c["name"]: c["passed"] for c in checks}[failed_check] is False
    assert "FINISH-SIEVE-TEST" not in (tmp_path / "workload.log").read_text()
    assert (tmp_path / "client-pooler.jsonl").stat().st_size > 0


def test_fast_probe_profile_preserves_tcp_health_and_configures_both_identities(
    tmp_path, replacement_cluster
):
    state, environment = replacement_cluster
    state.write_text(json.dumps({"scenario": "healthy"}))
    result = run_workload(tmp_path, environment, "pooler-replacement-fast-probe")
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads((tmp_path / "replacement-observations.json").read_text())
    expected = {
        "tcpSocket": {"port": 5432},
        "periodSeconds": 1,
        "timeoutSeconds": 5,
        "failureThreshold": 3,
        "successThreshold": 1,
    }
    for key in ("old_pooler", "new_pooler"):
        assert evidence[key]["spec"]["template"]["spec"]["containers"] == [
            {"name": "pgbouncer", "readinessProbe": expected}
        ]
    checks = json.loads((tmp_path / "semantic-outcome.json").read_text())["checks"]
    assert {c["name"]: c["passed"] for c in checks}[
        "one_second_tcp_readiness_preserved"
    ] is True


def test_fast_probe_profile_stops_before_fault_when_override_was_ignored(
    tmp_path, replacement_cluster
):
    state, environment = replacement_cluster
    state.write_text(json.dumps({"scenario": "ignore-probe-override"}))
    result = run_workload(tmp_path, environment, "pooler-replacement-fast-probe")
    assert result.returncode == 1, result.stdout + result.stderr
    evidence = json.loads((tmp_path / "replacement-observations.json").read_text())
    assert evidence["status"] == "harness_or_setup_failure"
    assert "readiness probe was not applied" in evidence["error"]
    assert not json.loads(state.read_text()).get("deleted")
    assert "armed_old_pooler" not in evidence


def test_fast_probe_profile_rejects_probe_reset_after_replacement(
    tmp_path, replacement_cluster
):
    state, environment = replacement_cluster
    state.write_text(json.dumps({"scenario": "reset-probe-after-replacement"}))
    result = run_workload(tmp_path, environment, "pooler-replacement-fast-probe")
    assert result.returncode == 1, result.stdout + result.stderr
    evidence = json.loads((tmp_path / "replacement-observations.json").read_text())
    assert evidence["status"] == "semantic_failure"
    checks = json.loads((tmp_path / "semantic-outcome.json").read_text())["checks"]
    assert {c["name"]: c["passed"] for c in checks}[
        "one_second_tcp_readiness_preserved"
    ] is False
    assert all(
        c["passed"] for c in checks if c["name"] != "one_second_tcp_readiness_preserved"
    )
    assert "FINISH-SIEVE-TEST" not in (tmp_path / "workload.log").read_text()


def test_replacement_client_evidence_rejects_real_elapsed_gap_with_stable_wall_clock(
    tmp_path, replacement_cluster
):
    state, environment = replacement_cluster
    state.write_text(json.dumps({"scenario": "client-monotonic-gap"}))
    result = run_workload(tmp_path, environment, "pooler-replacement-clients")
    assert result.returncode == 1, result.stdout + result.stderr
    checks = json.loads((tmp_path / "semantic-outcome.json").read_text())["checks"]
    assert {c["name"]: c["passed"] for c in checks}[
        "continuous_client_evidence_complete"
    ] is False
