"""Fixtures shared by the unit tests."""

import base64
import copy
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from support import ROOT, write_command


@pytest.fixture
def metadata_cluster(tmp_path):
    state = tmp_path / "cluster.json"
    state.write_text(json.dumps({"resources": {}, "revision": 0}))
    executable = tmp_path / "kubectl"
    write_command(
        executable,
        r"""
import base64,copy,json,os,sys,time
from pathlib import Path
path=Path(os.environ['METADATA_TEST_CLUSTER']);cluster=json.loads(path.read_text());resources=cluster['resources'];args=sys.argv[1:]
if args[:2]==['--namespace','default']:args=args[2:]
def key(kind,name):return kind.lower()+'/'+name
def save(obj):
    meta=obj.setdefault('metadata',{});meta.setdefault('namespace','default');meta.setdefault('generation',1);meta.setdefault('uid',key(obj['kind'],meta['name'])+'-uid')
    cluster['revision']+=1;meta['resourceVersion']=str(cluster['revision']);resources[key(obj['kind'],meta['name'])]=obj;return obj
def reconcile(parent):
    kind=parent['kind'];meta=parent['metadata'];generation=meta['generation']
    parent['status']={'conditions':[{'type':'Ready','status':'True','observedGeneration':generation}],'syncedResourceVersion':str(generation)+'-fixture'}
    child=copy.deepcopy(resources.get(key('secret',meta['name']),{'apiVersion':'v1','kind':'Secret','metadata':{'name':meta['name'],'labels':{'unmanaged.example/keep':'external'},'annotations':{}},'data':{}}))
    child['metadata']['ownerReferences']=[{'uid':meta['uid'],'name':meta['name'],'kind':kind,'controller':True}]
    if kind=='Certificate':
        template=parent['spec']['secretTemplate'];child['data']=json.loads(Path(os.environ['METADATA_TEST_TLS']).read_text());child['type']='kubernetes.io/tls'
    else:
        template=parent['spec']['target']['template']['metadata'];child['data']={'marker':base64.b64encode(b'expected-value').decode()};child['type']='Opaque'
    if cluster.get('block_change_until_remove') and any(m.get('sieve.testing/history')=='two' for m in template.values()):return
    if cluster.get('wrong_owner'):child['metadata']['ownerReferences'][0]['uid']='wrong'
    oldmanaged=cluster.setdefault('managed',{}).get(meta['name'],{})
    for channel in ('labels','annotations'):
        values=child['metadata'].setdefault(channel,{})
        for name in oldmanaged.get(channel,[]):
            if not (cluster.get('sticky_cleanup') and name=='sieve.testing/history' and name not in template.get(channel,{})):values.pop(name,None)
        values.update(template.get(channel,{}))
        if cluster.get('drop_keep') and generation>=2:values.pop('sieve.testing/keep',None)
    cluster['managed'][meta['name']]={c:list(template.get(c,{})) for c in ('labels','annotations')}
    save(child)
if args[0] in ('apply','create'):
    obj=json.load(sys.stdin);result=copy.deepcopy(save(obj))
    if obj['kind'] in ('ExternalSecret','Certificate'):reconcile(obj)
    else:obj['status']={'conditions':[{'type':'Ready','status':'True','observedGeneration':1}]}
elif args[0]=='get':
    if args[1]=='pods':
        if cluster.get('delay_removal_pod_get') and any(o.get('metadata',{}).get('generation')==4 for o in resources.values()):time.sleep(1)
        operator=args[args.index('-l')+1].split('=',1)[1];workers=cluster.get('workers',10);flag='--concurrent-workers=' if operator=='cert-manager' else '--concurrent='
        result={'items':[{'metadata':{'name':'controller','uid':'controller-uid'},'spec':{'containers':[{'args':[flag+str(workers)]}]},'status':{'conditions':[{'type':'Ready','status':'True'}]}}]}
        if cluster.get('extra_unready'):
            other=copy.deepcopy(result['items'][0]);other['metadata']['uid']='other-controller';other['status']['conditions'][0]['status']='False';result['items'].append(other)
    else:
        result=copy.deepcopy(resources.get(key(args[1],args[2])))
        pending=cluster.get('pending',{}).get(args[2]) if args[1]=='secret' else None
        if pending:
            pending['reads']-=1
            if pending['reads']==0:resources[key('secret',args[2])]=pending['child'];del cluster['pending'][args[2]]
elif args[0]=='patch':
    obj=resources[key(args[1],args[2])];before=copy.deepcopy(obj);changes=json.loads(args[args.index('-p')+1]);cluster.setdefault('patches',[]).append(changes)
    for change in changes:
        parts=[v.replace('~1','/').replace('~0','~') for v in change['path'].split('/')[1:]];cursor=obj
        for part in parts[:-1]:cursor=cursor[part]
        name=parts[-1]
        if change['op']=='test':assert cursor[name]==change['value']
        elif cluster.get('ignore_updates') and change['path'].startswith('/spec/'):continue
        elif change['op']=='remove':del cursor[name]
        else:cursor[name]=change['value']
    if obj['spec']!=before['spec']:obj['metadata']['generation']+=1
    oldchild=copy.deepcopy(resources.get(key('secret',args[2])));result=copy.deepcopy(save(obj));reconcile(obj)
    if cluster.get('metadata_lag_reads') and oldchild:
        cluster.setdefault('pending',{})[args[2]]={'reads':cluster['metadata_lag_reads'],'child':copy.deepcopy(resources[key('secret',args[2])])};resources[key('secret',args[2])]=oldchild
    if cluster.get('emit_overlap_trace'):
        with Path(os.environ['METADATA_TEST_TRACE']).open('a') as trace:
            if obj['metadata']['generation']==2:
                trace.write('[SIEVE-BEFORE-RECONCILE]\tfixture.Reconcile\tcall-1\tSIEVE-V2:instance-1\n')
                trace.write('[SIEVE-AFTER-CACHE-READ]\tGet\t'+obj['kind'].lower()+'\tdefault\t'+args[2]+'\tfixture.Reconcile\tNoError\t'+json.dumps(result)+'\tSIEVE-V2:call-1\n')
            if obj['metadata']['generation']==3:
                trace.write('[SIEVE-BEFORE-HEAR]\t7\tUpdated\t'+obj['kind'].lower()+'\t'+json.dumps(result)+'\n[SIEVE-AFTER-HEAR]\t7\n')
            if obj['metadata']['generation']==4:trace.write('[SIEVE-AFTER-RECONCILE]\tfixture.Reconcile\tcall-1\tSIEVE-V2:instance-1\n')
    if cluster.get('bad_update_response'):
        field=cluster['bad_update_response'];result['metadata'][field]={'generation':2.5,'resourceVersion':before['metadata']['resourceVersion'],'name':'other','namespace':'other'}[field]
else:raise SystemExit('unsupported kubectl command '+repr(args))
path.with_name(path.name+'.tmp').write_text(json.dumps(cluster));path.with_name(path.name+'.tmp').replace(path)
if result is not None:
    if args[0]=='create' and not ('-o' in args and args[args.index('-o')+1]=='json'):
        print(result['kind'].lower()+'/'+result['metadata']['name']+' created')
    else:print(json.dumps(result))
""",
    )
    openssl = shutil.which("openssl")
    assert openssl
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-keyout",
            str(key),
            "-subj",
            "/CN=managed-child.example.test",
            "-addext",
            "subjectAltName=DNS:managed-child.example.test",
            "-days",
            "1",
            "-out",
            str(cert),
        ],
        capture_output=True,
        check=True,
        timeout=30,
        env={"PATH": os.defpath},
    )
    tls = tmp_path / "tls.json"
    tls.write_text(
        json.dumps(
            {
                "tls.crt": base64.b64encode(cert.read_bytes()).decode(),
                "tls.key": base64.b64encode(key.read_bytes()).decode(),
            }
        )
    )
    return {
        "PATH": os.pathsep.join((str(tmp_path), str(Path(openssl).parent), os.defpath)),
        "PYTHONPATH": str(ROOT / "src"),
        "METADATA_TEST_CLUSTER": str(state),
        "METADATA_TEST_TLS": str(tls),
        "METADATA_TEST_TRACE": str(tmp_path / "sieve-server.log"),
    }


@pytest.fixture
def overlap_trace(tmp_path):
    old = {
        "kind": "ExternalSecret",
        "metadata": {
            "namespace": "default",
            "name": "subject",
            "uid": "parent-1",
            "generation": 2,
            "resourceVersion": "11",
            "labels": {"sieve.testing/state": "metadata-1-add"},
        },
        "spec": {"template": {"key": "one"}},
    }
    new = copy.deepcopy(old)
    new["metadata"].update(
        generation=3,
        resourceVersion="14",
        labels={"sieve.testing/state": "metadata-2-change"},
    )
    new["spec"] = {"template": {"key": "two"}}
    lines = [
        "[SIEVE-BEFORE-RECONCILE]\toperator.Reconcile\tcall-1\tSIEVE-V2:instance-1\n",
        "[SIEVE-AFTER-CACHE-READ]\tGet\texternalsecret\tdefault\tsubject\toperator.Reconcile\tNoError\t"
        + json.dumps(old)
        + "\tSIEVE-V2:call-1\n",
        "[SIEVE-BEFORE-HEAR]\t7\tUpdated\texternalsecret\t" + json.dumps(new) + "\n",
        "[SIEVE-AFTER-HEAR]\t7\n",
        "[SIEVE-AFTER-RECONCILE]\toperator.Reconcile\tcall-1\tSIEVE-V2:instance-1\n",
    ]
    path = tmp_path / "trace.log"
    path.write_text("".join(lines))
    return path, lines, [old, new]
