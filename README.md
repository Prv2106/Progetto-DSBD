# DSBD Stock Alert Platform

A distributed stock-tracking and alerting platform built for the **Distributed Systems and Big Data** course at the **University of Catania** (Academic Year 2024/2025, Homework 3).

The system combines a gRPC user service, a CQRS persistence layer, a Kafka-based alert pipeline, Redis response caching, Prometheus monitoring and a Kubernetes deployment. Registered users follow a stock ticker, define optional price thresholds and receive email notifications when the latest value crosses a configured threshold.

---

## Overview

The platform is composed of independent services that communicate through synchronous gRPC calls and asynchronous Kafka topics.

### Key features

- **User management over gRPC** with registration, login, account deletion, ticker updates and threshold management.
- **CQRS separation** between write commands (`CQRS/command_service.py`) and read queries (`CQRS/query_service.py`).
- **Redis response cache** keyed by request and user identifiers to provide at-most-once request processing across server replicas.
- **Automated market data collection** from Yahoo Finance with a thread-safe circuit breaker protecting the external API.
- **Kafka alert pipeline** with three replicated brokers, ZooKeeper coordination and two topics: `to-alert-system` and `to-notifier`.
- **Email notifications** delivered through SMTP with STARTTLS.
- **White-box monitoring** with Prometheus metrics, alert rules and Alertmanager email notifications.
- **Kubernetes-native deployment** using Deployments, Services, PersistentVolumes, PersistentVolumeClaims and ordered startup through `initContainers`.

### Reference diagrams

Original diagrams from the course submission:

![Original project diagram](https://github.com/user-attachments/assets/6266ae11-1e20-47f5-89f5-09a37fa78156)

![Original monitoring diagram](https://github.com/user-attachments/assets/e830963e-f103-4e7e-9f74-1236294534c3)

---

## System Architecture

### Components

| Component | Directory | Responsibility |
|---|---|---|
| gRPC server | `gRPC/` | Exposes `UserService`, enforces validation, caches responses in Redis and exports metrics on port `9999`. |
| CLI client | `gRPC/client.py` | Interactive client with retry and reconnection handling. |
| CQRS command service | `CQRS/command_service.py` | Validates and executes write operations against MySQL. |
| CQRS query service | `CQRS/query_service.py` | Executes read queries against MySQL. |
| Data collector | `DataCollector/` | Polls Yahoo Finance, stores EUR prices, prunes stale data and publishes invalidation events. |
| Circuit breaker | `CircuitBreaker/` | Guards external calls with a CLOSED/OPEN/HALF_OPEN state machine. |
| Alert system | `AlertSystem/` | Scans the database for threshold crossings and publishes notifications. |
| Alert notifier | `AlertNotifierSystem/` | Sends deduplicated email notifications through SMTP. |
| Kafka administration | `KafkaAdmin/` | Creates topics and reports cluster metadata. |
| Database | `DB/` | MySQL schema, seed data and shared connection settings. |
| Monitoring | `Prometheus/` | Scrape configuration, alert rules and Alertmanager routing. |
| Kubernetes manifests | `Manifests/` | Deployments, Services, PersistentVolumes and PersistentVolumeClaims. |

### Architecture diagram

```mermaid
graph TD
    Client["Python CLI Client"]
    Server["gRPC User Service"]
    Redis["Redis Cache"]
    MySQL["MySQL"]
    Collector["Data Collector"]
    Breaker["Circuit Breaker"]
    Yahoo["Yahoo Finance API"]
    Kafka["Kafka Cluster"]
    ZK["ZooKeeper"]
    AlertSystem["Alert System"]
    Notifier["Email Notifier"]
    SMTP["SMTP Server"]
    Prom["Prometheus"]
    AM["Alertmanager"]
    Mail["Email Recipient"]

    Client -->|"user and stock RPCs"| Server
    Server <-->|"response cache"| Redis
    Server <-->|"CQRS reads and writes"| MySQL
    Collector -->|"ticker registry"| MySQL
    Collector -->|"guarded HTTP calls"| Breaker
    Breaker -->|"market data"| Yahoo
    Collector -->|"to-alert-system"| Kafka
    Kafka -->|"invalidation event"| AlertSystem
    AlertSystem -->|"threshold scan"| MySQL
    AlertSystem -->|"to-notifier"| Kafka
    Kafka -->|"alert messages"| Notifier
    Notifier -->|"SMTP over TLS"| SMTP
    SMTP -->|"email"| Mail
    ZK --- Kafka
    Prom -->|"scrape port 9999"| Server
    Prom -->|"scrape port 9999"| Collector
    Prom -->|"firing alerts"| AM
    AM -->|"notifications"| SMTP
```

### gRPC request lifecycle

Every RPC first checks Redis using the `request_id` and `user_id` metadata supplied by the client. Cache hits return the original response, while cache misses execute the operation, persist the result and update the cache.

```mermaid
sequenceDiagram
    autonumber
    participant Client as CLI Client
    participant Server as gRPC Server
    participant Cache as Redis
    participant DB as MySQL

    Client->>Server: RPC call with user_id and request_id metadata
    Server->>Cache: HGET request_id user_id
    alt Cached response exists
        Cache-->>Server: Serialized response
        Server-->>Client: Cached UserResponse
    else Cache miss
        Server->>DB: Execute CQRS command or query
        DB-->>Server: Result or database error
        Server->>Cache: HSET request_id user_id response
        Server-->>Client: Fresh UserResponse
    end
```

### Alert pipeline

```mermaid
sequenceDiagram
    autonumber
    participant DC as Data Collector
    participant DB as MySQL
    participant Kafka as Kafka Cluster
    participant AS as Alert System
    participant N as Email Notifier
    participant SMTP as SMTP Server

    DC->>DB: Insert price samples
    DC->>Kafka: Publish to to-alert-system
    Kafka-->>AS: Deliver invalidation event
    AS->>DB: Select users with crossed thresholds
    DB-->>AS: Matching profiles
    AS->>Kafka: Publish to to-notifier
    Kafka-->>N: Deliver alert batch
    N->>N: Deduplicate through in-memory cache
    N->>SMTP: STARTTLS login and send email
```

### Design decisions

- **CQRS:** commands and queries are encapsulated as dedicated objects, keeping SQL statements close to their validation rules.
- **At-most-once processing:** the gRPC server stores serialized responses in Redis under `(request_id, user_id)`; retries from the client therefore return the original response.
- **Circuit breaker:** the data collector and the notifier protect external dependencies (Yahoo Finance and SMTP) with failure thresholds and recovery timeouts.
- **Kafka delivery semantics:** consumers disable automatic commits and commit offsets synchronously after successful processing; the notifier processes messages in batches of ten.
- **Ordered startup:** Kubernetes `initContainers` wait for MySQL, ZooKeeper or at least one Kafka broker through `netcat` probes.
- **Persistent storage:** MySQL, ZooKeeper, Prometheus and Alertmanager use explicitly bound PersistentVolumes with `hostPath` storage suitable for Minikube.
- **Threshold convention:** `-1` disables a threshold, values in `[0, 1)` are rejected, and `high_value` must be greater than `low_value` when both are positive.

### Repository structure

```text
Progetto-DSBD/
├── AlertNotifierSystem/
│   ├── dockerfile-notifier          # Email notifier container image
│   ├── email_config.py              # SMTP host and credentials
│   └── notifier.py                  # Kafka consumer and email sender
├── AlertSystem/
│   ├── alert_system.py              # Threshold scan and notification producer
│   └── dockerfile-alertsystem       # Alert system container image
├── CQRS/
│   ├── command_service.py           # Write-side commands and validation
│   └── query_service.py             # Read-side queries
├── CircuitBreaker/
│   └── circuit_breaker.py           # Thread-safe circuit breaker
├── DataCollector/
│   ├── data_collector.py            # Market data collection loop
│   ├── dockerfile-datacollector     # Data collector container image
│   ├── metrics.py                   # Data collector Prometheus metrics
│   └── requirements.txt             # Python dependencies
├── DB/
│   ├── db_config.py                 # Shared MySQL connection settings
│   ├── dockerfile-mysql             # MySQL image with initialization
│   └── init.sql                     # Schema and seed data
├── gRPC/
│   ├── client.py                    # Interactive gRPC client
│   ├── dockerfile-server            # gRPC server container image
│   ├── metrics.py                   # Server Prometheus metrics
│   ├── server.py                    # UserService implementation
│   ├── usermanagement.proto         # Service and message contracts
│   ├── usermanagement_pb2.py        # Generated protobuf messages
│   └── usermanagement_pb2_grpc.py   # Generated gRPC stubs
├── KafkaAdmin/
│   ├── cluster_metadata.py          # Topic creation and metadata logging
│   ├── create_topic.py              # Topic provisioning helpers
│   └── dockerfile-kafka-admin       # Kafka admin container image
├── Manifests/
│   ├── Prometheus-config.yaml       # Prometheus Deployment, Service and PV/PVC
│   ├── alert-manager-kubernetes-config.yaml
│   ├── alert-notifier-config.yaml
│   ├── alert-system-config.yaml
│   ├── brokers-config.yaml          # ZooKeeper-coordinated Kafka brokers
│   ├── data-collector-config.yaml
│   ├── kafka-admin-config.yaml
│   ├── mysql-config.yaml
│   ├── redis-config.yaml
│   ├── server-config.yaml
│   └── zookeeper-config.yaml
├── Prometheus/
│   ├── alert-manager-config.yaml    # Alertmanager SMTP routing
│   ├── alert_rules.yaml             # PromQL alerting rules
│   ├── config.yml                   # Scrape and rule configuration
│   ├── dockerfile-alert-manager     # Alertmanager container image
│   └── dockerfile-prometheus        # Prometheus container image
└── README.md
```

> `gRPC/ools/` is a vendored copy of the `grpcio` runtime and is not part of the application source.

---

## Prerequisites

| Requirement | Version / Notes |
|---|---|
| Python | 3.9 (matches the Docker base images) |
| Docker | 24 or later |
| Minikube | 1.30 or later, with a working driver |
| kubectl | A version compatible with the Minikube cluster |
| MySQL | Provided by the `mysql` image; no local installation required |
| Redis | Provided by the `redis:6.2` image |
| Kafka and ZooKeeper | Provided by `confluentinc` images |
| Network access | Required for Yahoo Finance and the configured SMTP server |
| SMTP account | Required for email delivery |

No environment variables are read by the application code. Configuration is stored in Python modules and YAML files, as described in [Configuration](#configuration).

---

## Installation

### 1. Clone the repository

```bash
git clone <repository-url>
cd Progetto-DSBD
```

### 2. Configure credentials

Update the database, SMTP and Alertmanager settings before building or deploying:

- `DB/db_config.py`
- `DB/dockerfile-mysql`
- `AlertNotifierSystem/email_config.py`
- `Prometheus/alert-manager-config.yaml`

### 3. Build the container images

Most images use the repository root as the build context. The MySQL, Kafka Admin and Prometheus images use their own directory as context because their Dockerfiles reference files from that directory.

```bash
docker build -f DB/dockerfile-mysql -t <registry>/mysql-personalizzata:v1 DB
docker build -f gRPC/dockerfile-server -t <registry>/server-grpc:v1 .
docker build -f DataCollector/dockerfile-datacollector -t <registry>/data-collector-image:v1 .
docker build -f AlertSystem/dockerfile-alertsystem -t <registry>/alert-system:v1 .
docker build -f AlertNotifierSystem/dockerfile-notifier -t <registry>/alert-notifier:v1 .
docker build -f KafkaAdmin/dockerfile-kafka-admin -t <registry>/kafka-admin-image:v1 KafkaAdmin
docker build -f Prometheus/dockerfile-prometheus -t <registry>/prometheus:v1 Prometheus
docker build -f Prometheus/dockerfile-alert-manager -t <registry>/alert-manager:v1 Prometheus
```

The Kubernetes manifests reference prebuilt images under the `alberto2106` and `mygiuseppe09` Docker Hub accounts. Either publish the rebuilt images under those names or update the `image:` fields in `Manifests/` to match your registry.

### 4. Start Minikube

```bash
minikube start --driver=docker
```

### 5. Deploy the platform

```bash
kubectl apply -f Manifests/
```

Startup is coordinated by `initContainers`. The expected order is:

1. Alertmanager
2. Redis
3. MySQL
4. ZooKeeper
5. Kafka brokers
6. gRPC server
7. Alert system
8. Alert notifier
9. Data collector
10. Prometheus

Verify the deployment:

```bash
kubectl get pods
kubectl get services
```

### 6. Generate the gRPC stubs (optional)

The generated files are committed to the repository. Regenerate them only after modifying `gRPC/usermanagement.proto`:

```bash
python -m grpc_tools.protoc \
  -I gRPC \
  --python_out=gRPC \
  --grpc_python_out=gRPC \
  gRPC/usermanagement.proto
```

### 7. Run the client

The gRPC server Service exposes two endpoints. Use the first URL returned by Minikube, which corresponds to port `50051`:

```bash
minikube service grpc-server-service --url
python gRPC/client.py <port>
```

If the client modules are not on the Python path, run:

```bash
PYTHONPATH=gRPC python gRPC/client.py <port>
```

---

## Configuration

### Configuration files

| Setting | Location | Description |
|---|---|---|
| MySQL host, user, password, database | `DB/db_config.py` | Used by the gRPC server, data collector and alert system. |
| MySQL image credentials | `DB/dockerfile-mysql` | Must match `DB/db_config.py`. |
| Redis endpoint | `gRPC/server.py` | `redis:6379`, database `0`. |
| SMTP host, sender and password | `AlertNotifierSystem/email_config.py` | Used by the notifier for STARTTLS delivery. |
| Alertmanager SMTP and recipient | `Prometheus/alert-manager-config.yaml` | Used for Prometheus alert notifications. |
| Prometheus scrape targets | `Prometheus/config.yml` | Targets `prometheus-service:9090`, `data-collector-service:9999` and `grpc-server-service:9999`. |
| Alerting rules | `Prometheus/alert_rules.yaml` | `HighResponseTimePerRequest`, `LoginFailuresSpike`, `DrasticDropInMonitoredTickers` and `HighProductionLatency`. |
| Kafka bootstrap servers and topics | `KafkaAdmin/create_topic.py` | Three brokers, topics `to-alert-system` and `to-notifier`, one partition and replication factor three. |
| gRPC port | `gRPC/server.py` | Insecure listener on `[::]:50051`. |
| Metrics port | `gRPC/server.py`, `DataCollector/data_collector.py` | Prometheus HTTP server on port `9999`. |

### Exposed services

| Service | Type | Ports | NodePort |
|---|---|---|---|
| `grpc-server-service` | NodePort | `50051`, `9999` | `30051` for gRPC |
| `prometheus-service` | NodePort | `9090` | `30120` |
| `mysql-container` | ClusterIP | `3306` | - |
| `redis` | ClusterIP | `6379` | - |
| `alert-manager-service` | ClusterIP | `9093` | - |
| `zookeeper-service` | ClusterIP | `2181` | - |
| `kafka-broker-1-service` to `kafka-broker-3-service` | ClusterIP | `9092` | - |
| `data-collector-service` | ClusterIP | `9999` | - |

### CLI flags

The gRPC client requires a single positional argument:

```bash
python gRPC/client.py <port>
```

`<port>` is the local port of the gRPC endpoint exposed by Minikube.

### Threshold semantics

- `low_value` and `high_value` are optional; `-1` disables the corresponding threshold.
- `0` and values in `[0, 1)` are rejected during registration and updates.
- When both thresholds are positive, `high_value` must be greater than `low_value`.
- The average RPC accepts a number of values; when fewer rows are available, the response reports the actual count used.

### Security notes

- The repository contains database and SMTP credentials for the course environment. Rotate them and inject secrets through Kubernetes Secrets or a secret manager before any production use.
- The gRPC channel is insecure by design for the course setup. Add TLS and authentication for production deployments.
- The gRPC server seeds demo users at startup through `populate_db()`. The demo password is `1234`; remove or replace this seeding logic before production use.

---

## Usage and Examples

### Interactive client

```bash
minikube service grpc-server-service --url
PYTHONPATH=gRPC python gRPC/client.py 50051
```

Typical flow:

1. Select `1` to register an account, providing email, password, ticker and optional thresholds.
2. Select `2` to log in.
3. From the authenticated menu, update the ticker, manage thresholds, retrieve the latest value, compute averages or show account details.
4. Select `0` to log out or exit.

### gRPC API

| Method | Request | Response | Purpose |
|---|---|---|---|
| `RegisterUser` | `UserRegisterRequest` | `UserResponse` | Creates an account with a bcrypt password hash. |
| `LoginUser` | `UserLoginRequest` | `UserResponse` | Verifies credentials against the stored hash. |
| `UpdateUser` | `UserUpdateRequest` | `UserResponse` | Changes the followed ticker. |
| `DeleteUser` | `UserIdentifier` | `UserResponse` | Deletes the account. |
| `UpdateLowValue` | `LowThresholdRequest` | `UserResponse` | Updates or clears the lower threshold. |
| `UpdateHighValue` | `HighThresholdRequest` | `UserResponse` | Updates or clears the upper threshold. |
| `GetLatestValue` | `UserIdentifier` | `StockValueResponse` | Returns the most recent stored price. |
| `GetAverageValue` | `AverageRequest` | `AverageResponse` | Averages the most recent `num_values` samples. |
| `ShowDetails` | `UserIdentifier` | `DetailsResponse` | Returns ticker and thresholds. |

### Programmatic client example

Run the snippet from the repository root with `PYTHONPATH=gRPC`, or from the `gRPC/` directory.

```python
import uuid

import grpc
import usermanagement_pb2
import usermanagement_pb2_grpc

metadata = [
    ("user_id", "user@example.com"),
    ("request_id", str(uuid.uuid4())),
]

with grpc.insecure_channel("127.0.0.1:50051") as channel:
    stub = usermanagement_pb2_grpc.UserServiceStub(channel)
    response = stub.GetLatestValue(
        usermanagement_pb2.UserIdentifier(email="user@example.com"),
        timeout=2,
        metadata=metadata,
    )
    print(response.success, response.ticker, response.value, response.timestamp)
```

### Data collection

The collector starts 30 seconds after launch, registers Prometheus metrics on port `9999` and then:

1. Reads the distinct tickers followed by users.
2. Fetches the latest closing price from Yahoo Finance through the circuit breaker.
3. Converts the price from USD to EUR using a fixed rate of `0.9`.
4. Inserts the sample into the `Data` table.
5. Attempts to delete the oldest sample when a ticker exceeds 200 rows.
6. Publishes an invalidation message to `to-alert-system`.

Polling occurs every 2 minutes for the first 300 cycles and every hour afterwards. A deliberate 4-second delay before producing the Kafka message is retained to exercise the alerting path.

### Monitoring

Expose Prometheus locally:

```bash
minikube service prometheus-service --url
```

Scrape a metrics endpoint directly:

```bash
kubectl port-forward service/grpc-server-service 9999:9999
curl http://127.0.0.1:9999/metrics
```

Example PromQL queries:

```promql
histogram_quantile(0.8, rate(response_time_seconds_bucket[10m]))
increase(login_failures_total[5m])
delta(monitored_tickers[5m])
histogram_quantile(0.8, rate(production_latency_bucket[24h]))
```

### Alert rules

| Alert | Expression | Severity | Meaning |
|---|---|---|---|
| `HighResponseTimePerRequest` | `histogram_quantile(0.8, rate(response_time_seconds_bucket[10m])) > 2` | warning | The 80th percentile of gRPC response latency exceeds 2 seconds. |
| `LoginFailuresSpike` | `increase(login_failures_total[5m]) > 50` | critical | More than 50 failed logins occurred in 5 minutes. |
| `DrasticDropInMonitoredTickers` | `delta(monitored_tickers[5m]) < -10` | critical | The number of monitored tickers dropped by more than 10. |
| `HighProductionLatency` | `histogram_quantile(0.8, rate(production_latency_bucket[24h])) > 2` | critical | The 80th percentile of Kafka production latency exceeds 2 seconds. |

---

## Validation and Troubleshooting

The repository does not include an automated test suite. The following checks are recommended after changes:

```bash
python -m py_compile gRPC/server.py gRPC/client.py gRPC/metrics.py
python -m compileall -q CQRS DataCollector CircuitBreaker AlertSystem AlertNotifierSystem KafkaAdmin DB
```

Common checks:

```bash
kubectl get pods
kubectl describe pod <pod-name>
kubectl logs <pod-name>
kubectl get pv,pvc
```

- **Pods stuck in `Init`:** verify that the dependency Service is reachable and that `netcat` probes succeed.
- **Pending PersistentVolumeClaims:** verify that the `hostPath` directories exist or that the storage class `standard` is available in Minikube.
- **No emails:** verify the SMTP host, credentials and Alertmanager recipient configuration.
- **Client timeouts:** the client retries each RPC up to 20 times with a 2-second deadline and reconnects when the server reports `UNAVAILABLE`.

---

## License

No license file is included in this repository. Add an explicit license before redistributing the project.
