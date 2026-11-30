"""Run in the disposable release lab probe pod, using the checkout Worker."""
import json
import os
import sys
from pathlib import Path

sys.path[:0] = ['/tmp/core-lab', '/probe', '/service']
from worker import main as core
from kafka import KafkaConsumer, TopicPartition
from portfolio.config import settings
from scripts.outbox_fault_probe import STATE, database, seed

trace = Path('/tmp/core-deliveries.jsonl')


def log(entry):
    with trace.open('a') as output:
        print(json.dumps(entry), file=output, flush=True)


def coords(record):
    return dict(topic=record.topic, partition=record.partition, offset=record.offset,
                request_id=record.value['request_id'])


def snapshot():
    entries = [json.loads(line) for line in trace.read_text().splitlines()]
    first = entries[0]
    tp = TopicPartition(first['topic'], first['partition'])
    audit = KafkaConsumer(bootstrap_servers=settings.kafka_bootstrap_servers,
                          group_id=settings.kafka_consumer_group, enable_auto_commit=False)
    try:
        committed = audit.committed(tp)
    finally:
        audit.close()
    result = {}
    with database() as conn, conn.cursor() as cur:
        for event in json.loads(STATE.read_text())['events']:
            rid = event['request_id']
            cur.execute('SELECT id, room_id, room_seq, payload FROM messages WHERE request_id=%s', (rid,))
            messages = cur.fetchall()
            cur.execute('SELECT status_json FROM request_statuses WHERE request_id=%s', (rid,))
            statuses = [row[0] for row in cur.fetchall()]
            cur.execute('SELECT o.message_id FROM notification_outbox o JOIN messages m ON m.id=o.message_id WHERE m.request_id=%s', (rid,))
            result[rid] = dict(messages=messages, statuses=statuses, outbox=cur.fetchall())
    return dict(group=settings.kafka_consumer_group, committed=committed, events=result, trace=entries)


def run(phase):
    assert Path(core.__file__).resolve() == Path('/tmp/core-lab/worker/main.py')
    ids = [e['request_id'] for e in json.loads(STATE.read_text())['events']]
    original_handler = core._handle_ingress_record
    original_commit = core._commit_processed_record

    def handle(record):
        log(dict(phase=phase, action='delivery', **coords(record)))
        return original_handler(record)

    def commit(consumer, record):
        if phase == 'crash':
            assert record.value['request_id'] == ids[0]
            log(dict(phase=phase, action='before_offset_commit', **coords(record)))
            os._exit(71)
        original_commit(consumer, record)
        if record.value['request_id'] == ids[1]:
            os._exit(0)

    core._handle_ingress_record = handle
    core._commit_processed_record = commit
    core.run_kafka_worker_loop()


if __name__ == '__main__':
    assert os.environ['K8S_NAMESPACE'].startswith('release-lab-')
    phase = sys.argv[1]
    if phase == 'seed':
        print(json.dumps(seed(2)))
    elif phase == 'snapshot':
        print(json.dumps(snapshot()))
    else:
        run(phase)
