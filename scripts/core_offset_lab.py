"""Exercise DB commit followed by process death before the ingress offset commit."""
import json
import subprocess
import tarfile
import io
from datetime import datetime, timezone

from release_failure_lab import Lab, ROOT

context = 'kind-messaging-ha'
image = 'docker.io/library/messaging-portfolio@sha256:bc1d2280acb2dd1f6ebefe271252ba9186a6e4d7cd5060c7a186f95ed4d1118c'
run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
lab = Lab(context, image, run_id)
out = ROOT / 'results' / 'core-offset-recovery' / run_id
out.mkdir(parents=True)
cmd = ['kubectl', '--context', context, 'exec', '-n', lab.namespace, '-i', 'probe', '--']


def phase(name, expected=0):
    result = subprocess.run(cmd + ['python', '/tmp/core-lab/scripts/core_offset_probe.py', name],
                            capture_output=True, timeout=150)
    (out / (name + '.log')).write_bytes(result.stderr)
    if result.returncode != expected:
        raise RuntimeError(f'{name}: exit {result.returncode}, expected {expected}')
    return json.loads(result.stdout) if result.stdout.strip() else None


def verify(before, after):
    a,b = after['events']
    t = after['trace']
    assert [(e['phase'],e['action'],e['request_id']) for e in t] == [
        ('crash','delivery',a),('crash','before_offset_commit',a),('restart','delivery',a),('restart','delivery',b)]
    assert len({(e['topic'],e['partition']) for e in t}) == 1
    assert t[0]['offset'] == t[1]['offset'] == t[2]['offset'] < t[3]['offset']
    assert before['committed'] is None or before['committed'] <= t[0]['offset']
    assert after['committed'] == t[3]['offset'] + 1
    old = before['events'][a]
    new = after['events'][a]
    assert old['messages'] == new['messages'] and old['outbox'] == new['outbox']
    first_status, = old['statuses']
    final_status, = new['statuses']
    changed = sorted(k for k in first_status.keys() | final_status.keys()
                     if first_status.get(k) != final_status.get(k))
    assert first_status['persisted_at'] and final_status['persisted_at'] == first_status['persisted_at']
    assert not changed
    assert not any(before['events'][b].values())
    for seq,rid in enumerate((a,b),1):
        event = after['events'][rid]
        msg, = event['messages']
        status, = event['statuses']
        assert msg[2:] == [seq, {'sequence':seq}] and status['request_id']==rid and status['status']=='persisted'
        assert (status['room_id'],status['room_seq'],status['message_id']) == (msg[1],seq,msg[0])
        assert event['outbox'] == [[msg[0]]]
    assert after['events'][a]['messages'][0][1] == after['events'][b]['messages'][0][1]
    return changed


report = dict(result='INCOMPLETE', source=lab.command(['git','rev-parse','HEAD']).strip(),
              namespace=lab.namespace, context=context, image=image,
              state_store_blob=lab.command(['git','hash-object','portfolio/state_store.py']).strip())
try:
    lab.bootstrap()
    lab.successful_sync('0.1.0')
    lab.kubectl('scale','deployment/worker','-n',lab.namespace,'--replicas=0')
    lab.wait('no competing worker', lambda: not lab.get('pods', namespace=lab.namespace)['items']
             or all(p['metadata']['labels'].get('app') != 'worker' for p in lab.get('pods',namespace=lab.namespace)['items']))
    lab.kubectl('exec','-n',lab.namespace,'probe','--','mkdir','/tmp/core-lab')
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz') as tar:
        for pattern in ['worker/*.py','portfolio/**/*.py','scripts/outbox_fault_probe.py','scripts/core_offset_probe.py']:
            for path in ROOT.glob(pattern):
                tar.add(path, arcname=path.relative_to(ROOT))
    subprocess.run(cmd + ['tar','xzf','-','-C','/tmp/core-lab'],input=archive.getvalue(),check=True)
    phase('seed')
    phase('crash', 71)
    before = report['after_exit'] = phase('snapshot')
    phase('restart')
    after = report['after_restart'] = phase('snapshot')
    report['changed_status_fields'] = verify(before, after)
    report['result']='PASS'
finally:
    (out/'summary.json').write_text(json.dumps(report,indent=2))
    lab.cleanup()
    report['cleanup']=lab.report['cleanup']
    (out/'summary.json').write_text(json.dumps(report,indent=2))
