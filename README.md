# Kubernetes 기반 이벤트 처리 운영 플랫폼

PostgreSQL 쓰기가 멈추면 API도 요청을 거절해야 할까? 이 프로젝트에서는 요청 수락과 DB 저장을 분리했습니다. 이미 기동한 API는 이벤트를 Kafka에 기록한 뒤 `202 Accepted`를 반환합니다. Worker는 같은 스트림의 이벤트를 파티션에 기록된 순서대로 읽고, 정상 처리한 이벤트를 PostgreSQL에 저장한 뒤 Kafka offset을 커밋합니다.

[한국어](README.md) · [English](README_EN.md) · [공개 경량 데모](https://vm118.js-banjiha.cloud/demo/order-dashboard.html) · [Grafana](https://vm118.js-banjiha.cloud/grafana/d/messaging-portfolio-overview/reliable-event-processing-operations-overview?orgId=1&refresh=5s) · [Swagger](https://vm118.js-banjiha.cloud/docs) · [Ops Agent](#ops-agent로-장애-원인-조사)

공개 데모에서는 이벤트 수락과 저장을 살펴볼 수 있습니다. 장애 조사 화면은 로컬 실험 기록을 재생합니다. [배포 환경과 관측 시점](docs/DEPLOYMENT_STATUS.md)

## DB 장애 중에도 요청을 받는 구조

`API → Kafka → Worker → Pgpool → PostgreSQL`

- **수락 시점** — Kafka 기록이 성공하면 API가 응답합니다. DB가 중단된 동안에는 최종 저장과 상태 조회가 지연될 수 있습니다. 새 API Pod는 DB 스키마 초기화를 마쳐야 요청을 받습니다.
- **저장 시점** — Worker는 이벤트, 요청 상태, 알림 발행 예정 기록(outbox)을 한 트랜잭션에 저장합니다. 같은 `stream_id`를 Kafka key로 사용합니다. 같은 스트림의 순서 실험에서 100건을 점검했고 누락·중복은 0건이었습니다.

[전체 아키텍처와 알림 경로](docs/ARCHITECTURE.md) · [Redis에서 Kafka로 전환한 이유](docs/PROJECT_EVOLUTION.md) · [배포 순서와 GitOps](docs/GITOPS.md)

## DB 저장 직후 Worker가 종료되면 어떻게 될까?

Kafka와 PostgreSQL을 띄운 격리 환경에서 첫 이벤트 A를 DB에 저장한 직후, Kafka offset을 커밋하기 전에 Worker를 종료했습니다. 같은 consumer group에서 Worker를 재시작하자 A가 파티션 1의 offset 0으로 다시 전달됐습니다. A의 이벤트와 outbox는 각각 한 건이었지만, API가 반환한 최초 저장 시각 `persisted_at`은 원래 값보다 약 10초 늦어졌습니다.

같은 이벤트를 다시 처리할 때 최초 시각을 보존하도록 상태 갱신 코드를 수정했습니다. 같은 조건으로 재실험하자 A의 상태 JSON은 재전달 전후에 일치했습니다. A와 B는 순서대로 저장됐고 요청별 event·status·outbox는 각각 1행이었습니다. Worker가 B(offset 1)까지 처리한 뒤 그룹이 커밋한 offset은 2였습니다. 검증 범위는 단일 Worker 재시작입니다. [최초 실패와 수정 후 결과 비교](docs/TEST_RESULTS.md#core-offset-recovery)

## Worker를 늘리면 밀린 이벤트가 얼마나 빨리 처리될까?

Worker가 DB 응답을 기다리는 동안에는 CPU 사용률이 낮아도 이벤트가 밀릴 수 있습니다. API에는 CPU 기반 HPA를 적용하고, Worker에는 Kafka consumer lag를 기준으로 동작하는 KEDA를 적용했습니다. 로컬 환경에서 64개 스트림에 부하를 주고 두 구성을 각각 3회 비교했습니다. 고정 구성에서는 core Worker를 2개로 유지했습니다. KEDA 구성에서는 core Worker가 2개에서 4개로, notification Worker가 1개에서 2개로 늘어났습니다.

| 측정값 | 고정 구성 | KEDA 구성 | 변화 |
| --- | ---: | ---: | ---: |
| 평균 backlog 해소 시간 | 222.49초 | 194.05초 | 12.78% 감소 |
| backlog 처리율 | 121.42건/초 | 137.67건/초 | 13.38% 증가 |

밀린 이벤트를 평균 28.44초 빨리 처리했지만 API 응답 시간 p95는 6.49% 늘었습니다. 이 실험에서 확장의 이득은 backlog가 쌓인 뒤의 복구 시간에 있었습니다. [실험 조건과 결과](docs/TEST_RESULTS.md)

## Argo CD가 DB namespace를 삭제한 사고

Argo CD의 prune으로 namespace와 그 안의 PostgreSQL·Pgpool·PVC가 삭제됐고 기존 데이터를 잃었습니다. DB 스택을 재설치한 뒤 동기 복제 상태를 복구하고 namespace에 `Prune=false`를 적용했습니다. 이후 복원 리허설에서 확인한 것은 **재설치 후 새로 만든 백업의 복원**입니다. 호스트 자체를 잃었을 때 외부 백업으로 복구하는 실험은 남아 있습니다. [사고 경위와 후속 조치](docs/PROJECT_EVOLUTION.md)

## OpenStack에서 재구축과 사양 변경 검증

Terraform으로 리소스 11개를 삭제한 뒤 빈 상태에서 경량 서비스를 다시 구축했습니다. 기존 VM을 2 vCPU에서 3 vCPU로 변경하는 동안 서비스가 재시작됐습니다. 복구 후 변경 전 request ID로 이벤트 내용을 대조하고, 새 요청의 수락·저장·조회와 최종 Terraform plan의 변경 사항 0건을 확인했습니다. [OpenStack 실행 기록](infra/terraform/envs/openstack-demo-lite/VALIDATION.md)

## Ops Agent로 장애 원인 조사

Ops Agent는 장애 당시 수집한 로그와 지표를 바탕으로 원인을 조사합니다. 코드는 관측값을 판정하고 복구 여부를 확인합니다. 모델은 관측값을 런북과 대조해 운영자가 검토할 원인 후보와 다음 확인 항목을 제시합니다.

```mermaid
flowchart TD
    A[장애 증거] --> B[코드 관측]
    B --> D[모델 조사]
    C[런북] --> D
    D --> E[운영자 검토]
    B --> F[복구 확인]
    E --> G[사건 기록]
    F --> G
```

로컬에서 PostgreSQL 행 잠금과 Worker 기동 실패를 각각 재현했습니다. Ops Agent는 잠금 대기 관계와 기동 오류 로그를 근거로 원인 후보를 제시했습니다. 장애 조건을 해제한 뒤 코드로 각각 21/21건과 20/20건의 저장을 확인했습니다. 두 사례 모두 모델은 복구 제안을 보류했습니다. [11월 3일 장애 조사 기록](docs/OPS_AGENT_EVALUATION.md) · [개발 과정과 Codex의 역할](docs/AI_ENGINEERING_WORKFLOW.md)

## 환경별 검증 범위

| 환경 | 확인한 범위 |
| --- | --- |
| 단일 노드 kind | Worker 확장, 처리 순서, DB·Worker 장애 후 복구. 노드·AZ 장애는 미검증 |
| OpenStack 단일 VM | 경량 환경 재구축, CPU 변경, 데이터 보존 |
| AWS | 마이그레이션 설계와 Terraform 정적 검증. AWS `plan` / `apply`는 실행하지 않았으며 현재 AWS에 배포된 Terraform stack은 없습니다. |

<details>
<summary><b>설계 계약과 알려진 제약</b></summary>

### `202 Accepted`

`202`는 **Kafka ingress append 성공**을 뜻하며 PostgreSQL persistence 완료를 보장하지 않습니다. JWT는 API에서 확인하지만 stream membership, idempotency, sequence는 Worker persistence 단계에서 검증합니다.

Worker가 status row를 만들기 전에는 `GET /v1/event-requests/{request_id}`가 잠시 `404`를 반환할 수 있습니다. 최종 membership 검증을 Worker로 미뤄 인증된 잘못된 stream 요청도 Kafka·Worker 자원을 소비할 수 있으므로 운영 환경 전환에는 rate limit, per-user quota, authorization cache 또는 ACL snapshot이 필요합니다.

### PostgreSQL 장애와 readiness

API가 schema startup을 완료한 뒤 발생한 PostgreSQL runtime outage에서는 Kafka intake를 계속 받을 수 있습니다. DB가 없는 상태에서 새 API Pod가 기동하면 schema startup이 끝나지 않아 `/v1`·`/v2` 요청을 `503`으로 차단합니다.

`/health/ready`는 Kafka intake 가능 여부를 중심으로 판정합니다. PostgreSQL HA guardrail 이탈은 `degraded`와 HTTP `200`, schema·Kafka·auth secret hard failure는 `503`으로 노출합니다. Worker probe는 프로세스와 metrics endpoint 생존만 확인합니다.

### 처리·관측 계약

- inline retry는 ordering과 구현 단순성을 얻는 대신 다른 할당 partition의 처리를 지연시킬 수 있습니다.
- DLQ summary는 append-only topic의 최근 표본이며 `by_reason`, `replayable`, `blocked`를 보여줍니다. 현재 unresolved backlog를 뜻하지 않습니다.
- Argo CD sync wave는 Secret `-3` → migration Job `-2` → Worker `-1` → API `0`으로 구성합니다.

### 알려진 제약

| 현재 경계 | 다음 작업 |
| --- | --- |
| Outbox 격리 장애 검증·이미지 게시·local-ha 기본 runtime 검증 완료 | public demo rollout·부하 검증과 완료 row 보관 정책 |
| `202` 직후 짧은 status `404` 가능 | accepted-state 계약 또는 read model |
| 단일 Worker 재시작 검증 완료. 다중 Worker 간 파티션 재할당 중 복구는 미검증 | 파티션 재할당 중 장애 주입 |
| migration Job과 API startup이 모두 Alembic 실행 | Kubernetes migration owner를 Job으로 단일화 |
| Worker probe가 metrics TCP 생존만 확인 | consumer 처리 상태용 health endpoint |
| degraded grace 만료가 HTTP 동작을 바꾸지 않음 | grace 제거 또는 만료 행동 구현 |
| backup이 같은 host/PVC에 존재 | object storage copy와 cluster-loss restore |

exactly-once, global ordering, production-grade HA, autonomous remediation을 주장하지 않습니다.

</details>

<details>
<summary><b>로컬 실행</b></summary>

```powershell
powershell -ExecutionPolicy Bypass -File scripts/quick_start_all.ps1
```

Windows에서는 Docker Desktop만 설치하면 되며, `quick_start_all.ps1`이 `scripts/bootstrap_tools.ps1`을 호출해 pinned kind·kubectl·Helm을 `tools/`에 준비합니다.

```powershell
powershell -ExecutionPolicy Bypass -File scripts/check_portfolio_status.ps1 -Context kind-messaging-ha -SkipArgoCd
```

- Demo: `http://localhost/demo/order-dashboard.html`
- Swagger: `http://localhost/docs`
- Grafana: `http://localhost/grafana/d/messaging-portfolio-overview/reliable-event-processing-operations-overview?orgId=1&refresh=5s`

[Quick Start](docs/QUICK_START.md) · [Demo Guide](docs/DEMO_GUIDE.md)

</details>

## 문서 지도

- 발전 과정: [Project Evolution](docs/PROJECT_EVOLUTION.md) · [Patch Notes](docs/PATCH_NOTES.md)
- 설계: [Architecture](docs/ARCHITECTURE.md) · [Service Requirements](docs/SERVICE_REQUIREMENTS.md)
- 배포: [GitOps](docs/GITOPS.md) · [AWS IaC Plan](docs/AWS_IAC_PLAN.md)
- 관측·대응: [Observability](docs/OBSERVABILITY.md) · [Runbook](docs/RUNBOOK.md) · [Reliability Policy](docs/RELIABILITY_POLICY.md)
- Agent: [Ops Agent](docs/OPS_AGENT.md) · [Ops Agent CLI](ops_agent/README.md)
- 검증: [Test Results](docs/TEST_RESULTS.md) · [Evidence Guide](results/README.md)
- 개선: [Improvement Roadmap](docs/IMPROVEMENT_ROADMAP.md)
- 전체 운영 점검: [Service Process Checklist](docs/SERVICE_PROCESS_CHECKLIST.md)

## Contact

[jangwanko93@gmail.com](mailto:jangwanko93@gmail.com)
