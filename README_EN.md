# Kubernetes Event Processing Operations Platform

Can the API keep accepting events when PostgreSQL stops accepting writes? Once the API has completed startup, it returns `202 Accepted` after Kafka acknowledges the event. The Worker reads events in partition order and commits the Kafka offset after a successful database write.

[Korean](README.md) · [English](README_EN.md) · [Public demo](https://vm118.js-banjiha.cloud/demo/order-dashboard.html) · [Grafana](https://vm118.js-banjiha.cloud/grafana/d/messaging-portfolio-overview/reliable-event-processing-operations-overview?orgId=1&refresh=5s) · [Swagger](https://vm118.js-banjiha.cloud/docs) · [Ops Agent](#investigating-incidents-with-ops-agent)

The lightweight demo shows event intake and persistence. Its incident investigation screen replays a recorded local experiment. [Deployment observations](docs/DEPLOYMENT_STATUS.md)

## Accepting requests during a database outage

`API → Kafka → Worker → Pgpool → PostgreSQL`

- **Acceptance.** The API responds after Kafka acknowledges the append. Final persistence may be delayed and status reads can fail while the database is down. New API Pods need the database to complete schema startup.
- **Persistence.** The Worker writes the event, request status and notification outbox entry in one transaction. Events with the same `stream_id` use the same Kafka key. The same-stream ordering experiment checked 100 events, with none missing or duplicated.

[Full architecture and notification path](docs/ARCHITECTURE.md) · [Why the project moved from Redis to Kafka](docs/PROJECT_EVOLUTION.md) · [GitOps release ordering](docs/GITOPS.md)

## What happens if the Worker exits just after a database commit?

In an isolated Kafka and PostgreSQL experiment, we stopped the Worker after it stored event A and before it committed the Kafka offset. On restart, the same consumer group received A again at partition 1, offset 0. The database still held one event and one outbox row for A, but the API reported a `persisted_at` timestamp about ten seconds later than the original.

We changed the status update to preserve the first timestamp when the same event is processed again. In the repeat run, A’s status JSON stayed identical across redelivery. A and B were stored in order, with one event, one status row and one outbox row per request. After processing B at offset 1, the group committed offset 2. This experiment covered a single Worker restart. [Compare the two runs](docs/TEST_RESULTS.md#core-offset-recovery)

## How much faster can more Workers clear a backlog?

A Worker waiting on the database can use little CPU even as events accumulate. The API uses a CPU-based HPA, while KEDA scales Workers using Kafka consumer lag. With 64 streams, we ran each configuration three times. The fixed configuration used two core Workers. In the KEDA configuration, core Workers scaled from two to four and notification Workers from one to two.

| Measurement | Fixed configuration | KEDA configuration | Change |
| --- | ---: | ---: | ---: |
| Mean backlog drain time | 222.49 s | 194.05 s | 12.78% shorter |
| Backlog throughput | 121.42 events/s | 137.67 events/s | 13.38% higher |

The backlog cleared 28.44 seconds sooner on average. API p95 latency rose by 6.49% in the same comparison. Scaling helped the system catch up after a burst, with a measurable cost to request latency. [Experiment conditions and results](docs/TEST_RESULTS.md)

## When Argo CD pruned the database namespace

Pruning the namespace removed PostgreSQL, Pgpool and their persistent volume claims. The existing data was lost. After reinstalling the database stack and restoring synchronous replication, the namespace was protected with `Prune=false`. A later restore drill recovered a **new backup taken after reinstallation**. Recovery from external storage after losing the host remains untested. [Incident history](docs/PROJECT_EVOLUTION.md)

## Rebuilding and resizing on OpenStack

Terraform removed and recreated 11 resources to rebuild the lightweight service from an empty state. Resizing the existing VM from 2 to 3 vCPUs restarted the service. After recovery, the original request ID returned the same event data, a new request was accepted, stored and retrieved, and the final Terraform plan showed zero changes. [OpenStack validation record](infra/terraform/envs/openstack-demo-lite/VALIDATION.md)

## Investigating incidents with Ops Agent

Ops Agent works from a snapshot of incident evidence. Code evaluates the observations and verifies recovery. The model compares those observations with runbooks and suggests likely causes and follow-up checks for operator review.

```mermaid
flowchart TD
    A[Incident evidence] --> B[Code observations]
    B --> D[Model investigation]
    C[Runbooks] --> D
    D --> E[Operator review]
    B --> F[Recovery checks]
    E --> G[Incident record]
    F --> G
```

Two local drills exercised a PostgreSQL row lock and a Worker startup failure. The Ops Agent cited the blocking session in the first case and the startup error log in the second. After rollback, code verified that 21/21 and 20/20 events had been persisted, respectively. The model withheld recovery proposals in both cases. [November 3 incident evaluation](docs/OPS_AGENT_EVALUATION.md) · [Development workflow and Codex's role](docs/AI_ENGINEERING_WORKFLOW.md)

## Validation scope by environment

| Environment | Verified scope |
| --- | --- |
| Single-node kind | Worker scaling, same-stream ordering and recovery from database and Worker faults. Node and availability-zone loss remain untested. |
| Single OpenStack VM | Lightweight deployment rebuild, CPU resize and data preservation |
| AWS | Migration design and static Terraform validation. Terraform plan and apply were not run. No AWS stack has been deployed. |

<details>
<summary><b>Design contracts and known gaps</b></summary>

### What `202 Accepted` means

`202` means that the request was appended to the Kafka ingress topic. It does not guarantee PostgreSQL persistence. The API validates JWT authentication, while the Worker validates stream membership, idempotency, and sequence during persistence.

Before the Worker creates a durable status row, `GET /v1/event-requests/{request_id}` can briefly return `404`. Deferring final membership validation also lets authenticated invalid-stream requests consume Kafka and Worker capacity. A production design needs rate limiting, per-user quotas, and an authorization cache or ACL snapshot.

### PostgreSQL outages and readiness

Kafka intake can continue during a PostgreSQL runtime outage only after the API has completed schema startup. A new API Pod cannot serve `/v1` or `/v2` while database startup is incomplete.

`/health/ready` primarily answers whether Kafka intake can be served. PostgreSQL HA degradation returns HTTP `200` with a degraded body, while schema, Kafka, and unsafe-secret failures return `503`. Worker probes only verify process and metrics-endpoint availability.

### Processing and delivery details

- Inline retry protects ordering and keeps the implementation small, but it can delay other partitions assigned to the same consumer.
- Argo CD sync waves are Secret `-3` -> migration Job `-2` -> Worker `-1` -> API `0`.

### Known gaps

| Current gap | Next work |
| --- | --- |
| Transactional outbox: isolated failure validation, image publication and local-ha runtime smoke verified | public demo rollout, load validation and completed-row retention policy |
| Brief status `404` after `202` | accepted-state contract or read model |
| Single-Worker restart verified. Recovery during partition reassignment across Workers remains untested. | Inject a failure during partition reassignment |
| Both migration Job and API startup run Alembic | single Kubernetes migration owner |
| Worker probes check the metrics TCP endpoint | consumer health endpoint |
| Expired degraded grace does not change HTTP behavior | remove grace or implement an expiry action |
| Backup remains on the same host/PVC | object-storage copy and cluster-loss restore |

Exactly-once processing, global ordering, production-grade HA, and autonomous remediation are not claimed.

</details>

<details>
<summary><b>Local run</b></summary>

```powershell
powershell -ExecutionPolicy Bypass -File scripts/quick_start_all.ps1
```

Docker Desktop is required on Windows. The script installs pinned kind, kubectl, and Helm binaries under `tools/`.

- Demo: `http://localhost/demo/order-dashboard.html`
- Swagger: `http://localhost/docs`
- Grafana: `http://localhost/grafana/d/messaging-portfolio-overview/reliable-event-processing-operations-overview?orgId=1&refresh=5s`

</details>

## Documentation

- Design: [Architecture](docs/ARCHITECTURE.md) · [Service Requirements](docs/SERVICE_REQUIREMENTS.md)
- Delivery: [GitOps](docs/GITOPS.md) · [AWS IaC Plan](docs/AWS_IAC_PLAN.md)
- Operations: [Observability](docs/OBSERVABILITY.md) · [Runbook](docs/RUNBOOK.md) · [Reliability Policy](docs/RELIABILITY_POLICY.md)
- Agent: [Ops Agent](docs/OPS_AGENT.md) · [Ops Agent CLI](ops_agent/README.md)
- Evidence: [Test Results](docs/TEST_RESULTS.md) · [Evidence Guide](results/README.md)
- Roadmap: [Improvement Roadmap](docs/IMPROVEMENT_ROADMAP.md)

## Contact

[jangwanko93@gmail.com](mailto:jangwanko93@gmail.com)
