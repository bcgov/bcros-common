# Architecture Overview

This document explains how the BC Registries Notify Service receives and sends notifications. It covers the main services, message flow, providers, data, and deployment. Keep it up to date when these parts change.

In brief, the API accepts and saves notification requests, Pub/Sub queues them, and a delivery worker sends them through the selected provider and records the result.

For detailed behavior, see:

- [Notify API contract](notify-api/src/notify_api/static/openapi.yaml)

## 1. Project Structure

```text
notify-service/
├── notify-api/                         # Authenticated notification API
│   ├── src/notify_api/
│   │   ├── resources/                  # Flask API blueprints and endpoints
│   │   ├── services/                   # Provider selection and Pub/Sub publishing
│   │   ├── models/                     # SQLAlchemy/Pydantic shared data model
│   │   ├── config.py                   # Environment-backed application config
│   │   └── static/openapi.yaml         # OpenAPI API contract
│   ├── migrations/                     # Alembic database migrations
│   ├── tests/                          # API unit tests
│   ├── devops/                         # Cloud deployment and Kubernetes assets
│   ├── Dockerfile                      # Runtime and migration image stages
│   └── pyproject.toml                  # Dependencies and tooling
├── notify-delivery/                    # Pub/Sub push delivery worker
│   ├── src/notify_delivery/
│   │   ├── resources/                  # Provider-specific push endpoints
│   │   ├── services/providers/          # External provider adapters
│   │   ├── services/gcp_queue/          # Pub/Sub integration
│   │   └── config.py                   # Environment-backed worker config
│   ├── tests/                          # Delivery unit tests
│   ├── devops/                         # Cloud deployment assets
│   ├── Dockerfile                      # Distroless runtime image
│   └── pyproject.toml                  # Dependencies and tooling
├── docker-compose.yml                  # Local PostgreSQL container
├── run_local.sh                        # Local API and delivery startup script
└── create_pubsub_bc_notify.sh           # Local/project Pub/Sub setup helper
```

The API and delivery worker can be deployed separately. They share a database and must agree on notification fields, statuses, and event format.

## 2. High-Level System Diagram

```mermaid
flowchart LR
    Client[Authenticated API client] -->|HTTPS + OIDC| API[notify-api]
    API -->|SQLAlchemy| DB[(PostgreSQL / Cloud SQL)]
    API -->|Provider-specific CloudEvent| PubSub[Google Cloud Pub/Sub]
    PubSub -->|Push subscription| Delivery[notify-delivery]
    Delivery -->|Shared notification lookup| DB
    Delivery --> GC[GC Notify]
    Delivery --> BC["Notify (BC)"]
    BC -->|Status callback| API
    Delivery --> SMTP[SMTP]
    Delivery --> Housing[Housing provider]
    Delivery -->|History writes| DB
```

The API receives each request, saves it, and places a message on Pub/Sub. The message contains the notification ID. The delivery worker uses that ID to load the full notification, send it through a provider, and record the result.

### Business and deployment context

This diagram shows systems that may send requests to Notify and the known delivery paths. Some details, such as the API Gateway and OpenShift routing, are managed outside this repository.

```mermaid
flowchart LR
    Account[Account Mailer] --> Gateway[API Gateway]
    Business[Business Emailer] --> Gateway
    Names[Names Emailer] --> Gateway
    APIs[Other APIs] --> Gateway
    Partners[Partners] -.-> Gateway

    Gateway --> API[Notify API]
    API -->|Publish| PubSub[Google Cloud Pub/Sub]

    PubSub -->|QUEUED| Delivery[Notify Delivery]
    PubSub -->|FORWARDED| OCP[OpenShift - Gold<br/>Notify Delivery]
    Delivery -->|SENT| GC[GC Notify]
    Delivery <-->|Dev/Test |Safe[Safe List<br/>]
    Safe -->|SENT| BC["Notify (BC)"]
    Delivery -->|"SENT (Prod)"| BC["Notify (BC)"]
    BC -->|"Status callback (completed, failure)"| API
    OCP -->|Dev| Mailhog
    OCP -->|SENT| SMTP
```

The diagram is for context; use the API and event definitions in this repository for exact contracts. Verify the API Gateway, OpenShift routing, provider subscriptions, and planned GC Notify decommission date (**2026-12-30**) against current deployment settings before making operational changes. Mailhog is for development only.

## 3. Core Components

### 3.1 notify-api

**Purpose:** Accept authenticated notification requests, check them, save them, choose a provider, and queue them for delivery.

**Technology:** Python 3.12+, Flask, Flask-Pydantic, Pydantic, Flask-SQLAlchemy, PostgreSQL, Google Cloud Pub/Sub, HTTPX, OIDC/JWT.

**Application factory:** `notify_api.create_app`.

**API mounts:**

- `/meta`: service metadata and version information
- `/ops`: health and readiness endpoints
- `/api/v1`: notification submission and status lookup
- `/api/v2`: callback, resend, email validation, and safe-list endpoints
- `/docs`: Swagger UI for the OpenAPI document

### 3.2 Provider selection

The API checks these rules in order and uses the first match. Provider flags determine which provider is active.

| Email kind | Provider | Routing rule |
| --- | --- | --- |
| Long body | SMTP | The body exceeds 50,000 characters, whether it is HTML, Markdown, or plain text. This includes STRR emails. |
| HTML image in any format | SMTP | The body contains an actual `<img>` element outside Markdown code blocks and spans, including images mixed into Markdown. |
| STRR / Housing | Notify (BC) Housing → GC Notify Housing → SMTP | The validated product (`NotificationRequest._product`) is `STRR`, or `requestBy` is `STRR` (case-insensitive). Use the first enabled provider. |
| Large attachments | SMTP | Total decoded attachment content exceeds 6 MiB. |
| Other email | Notify (BC) → GC Notify → SMTP | Use the first enabled provider. |

Image and length checks take precedence over Housing routing. Housing routing takes precedence over the attachment-size check. The product check works even when `requestBy` differs or is missing. Content rules also apply when `requestBy` is missing or not a string.

If the selected provider is GC Notify or GC Notify Housing and the body is classified as HTML, the email goes through SMTP instead. Text and Markdown, including Markdown-starting mixed content with non-image HTML tags, use GC Notify. Notify (BC) and Notify (BC) Housing accept all three body types. The length and image constraints apply regardless of the enabled provider and are rechecked on email resends, along with the GC Notify HTML restriction. Tags inside Markdown code blocks and spans are treated as code, not actual images.

Routing and BC Notify delivery use matching body-format inference, ignoring leading whitespace:

- A body starting with an HTML tag or `<!DOCTYPE html>` is `html`, even when it contains Markdown syntax.
- Otherwise, Markdown syntax (headings, lists, emphasis, links or code markers) makes it `markdown`, even when it contains inline HTML.
- Without Markdown syntax, HTML tags make it `html`; other content is `text`.

BC Notify sends this format as `content.bodyType`. Only Markdown bodies receive Markdown hard-line-break processing; HTML and text are preserved. For example, `<p>**bold**</p>` is HTML, while `# Heading` followed by `<p>text</p>` is Markdown. There is no explicit body-format field, so incidental syntax can affect classification.

Housing routing checks `enable-bc-notify-housing`, then `enable-gc-notify`, and falls back to SMTP. Default routing checks `enable-bc-notify`, then `enable-gc-notify`, and falls back to SMTP.

**Hold flags.** The `queue-emails` flag holds email and the `queue-sms` flag holds SMS. Without LaunchDarkly, they fall back to the `QUEUE_EMAILS` and `QUEUE_SMS` settings, which default to off. While a flag is on, the API still selects a provider and stores each notification. It saves the notification with status `HELD`, returns `notifyStatus: HELD`, and does not publish it to Pub/Sub. The resend job skips the held channel. After the flag is turned off, the next resend run publishes each `HELD` notification, regardless of its age.

Each hold flag evaluation logs its value, source, and evaluation reason. `launchdarkly-cache` does not guarantee that the streaming connection is current; `config` indicates a fallback.

### 3.3 notify-delivery

**Purpose:** Receive queued work, load the notification, send it through the selected provider, and record the result. Notify (BC) and Notify (BC) Housing notifications stay in `SENT` until the provider sends a final status callback.

**Technology:** Python 3.12+, Flask, shared `notify-api` models, PostgreSQL, Google Cloud Pub/Sub, provider SDKs and HTTP clients.

**Application factory:** `notify_delivery.create_app`.

**Push mounts:**

- `/gcnotify/`: `bc.registry.notify.gc_notify`
- `/gcnotify-housing/`: `bc.registry.notify.housing`
- `/bc-notify/`: `bc.registry.notify.bc_notify`
- `/bc-notify-housing/`: `bc.registry.notify.bc_notify_housing`
- `/smtp/`: `bc.registry.notify.smtp`, used when `DEPLOYMENT_PLATFORM=OCP`
- `/ops/`: shared operational endpoints

A delivery handler returns `200` for accepted or stale work, `400` for invalid messages, and `500` for retryable processing failures.

### 3.4 Shared queue integration

The API uses the `gcp-queue` integration to send a CloudEvent to Pub/Sub. Each event identifies the API as its source, names the provider in its type (`bc.registry.notify.<provider>`), and includes a `notificationId`. The delivery worker checks the event type before processing it.

### 3.5 Notify (BC) callback lifecycle

After Notify (BC) or Notify (BC) Housing accepts a notification, `notify-delivery` saves the provider's response ID and marks the notification `SENT`. It keeps the notification and its content so the later callback can be matched to the send.

Notify (BC) sends status updates to the authenticated `/api/v2/callback/` endpoint. The API stores every update. Intermediate updates leave the notification active. A `success` or `completed` update marks it `DELIVERED`, writes its history, and removes the active notification and content. The archive job does not archive Notify (BC) notifications in `SENT`, because they may still receive a callback.

### 3.6 Resend flow

| Process | Timing / limits | Status / action |
| --- | --- | --- |
| `POST /api/v2/resend` → Pub/Sub | Every 30 minutes; Email Age 10 minutes–48 hours; 5 retries | Resend `Notification` record status in `PENDING`, `QUEUED`, `FAILURE`; success → `QUEUED` |
| Release held work | Any age; no retry limit | `HELD` → `QUEUED` after the channel's hold flag is turned off |
| Hold flags on | `queue-emails` / `queue-sms` | Skip that channel; when both flags are on, skip the whole job, including archiving |
| Archive | Email Age > 30 days | Unresolved → `EXPIRED`; retain Notify (BC) `SENT` for callback; never archive `HELD` |

## 4. Data Stores

### 4.1 PostgreSQL / Cloud SQL

**Purpose:** Shared persistence for notification work, notification content, attachments, callbacks, safe-list entries, and delivery history.

**Access:** Flask-SQLAlchemy with either the Cloud SQL Connector or a Cloud SQL Auth Proxy sidecar. The configured schema is controlled by `NOTIFY_DATABASE_SCHEMA`.

**Important models:**

- `Notification`: queued work, current status/provider, and pending Notify (BC) response ID
- `Content`: email body and related content
- `Attachment`: inline or URL-backed attachments
- `NotificationHistory`: durable delivery result/history
- `Callback`: legacy GC Notify callback state and response
- `BCNotifyCallback`: Notify (BC) status event envelope and provider details
- `SafeList`: development recipient restriction

**Migration owner:** `notify-api/migrations/`. Delivery depends on the resulting schema and compatible shared models.

### 4.2 Google Cloud Pub/Sub

**Purpose:** Asynchronous communication between API ingress and provider delivery.

**Topics:** Configured by `DELIVERY_GCNOTIFY_TOPIC`, `DELIVERY_GCNOTIFY_HOUSING_TOPIC`, `DELIVERY_SMTP_TOPIC`, `DELIVERY_BC_NOTIFY_TOPIC`, and `DELIVERY_BC_NOTIFY_HOUSING_TOPIC`.

Topic names, subscriptions, retry policy, dead-letter topics, and retention are deployment-owned and are not fully defined in this repository.

## 5. External Integrations / APIs

| Integration | Purpose | Method |
| --- | --- | --- |
| Google Cloud Pub/Sub | Queue delivery work and invoke delivery handlers | `gcp-queue` integration and authenticated push |
| PostgreSQL / Cloud SQL | Shared notification persistence | SQLAlchemy/pg8000 or psycopg |
| GC Notify | Standard notification delivery | Provider adapter/API client |
| Notify (BC) | Preferred standard and Housing delivery when enabled | Provider adapter/API client |
| Notify (BC) callback | Asynchronous delivery status for Notify (BC) sends | Authenticated callback event at `/api/v2/callback/` |
| SMTP | HTML, large-inline-attachment, or fallback delivery | SMTP provider adapter |
| Housing service | STRR-specific notifications when Notify (BC) Housing is disabled | Housing provider adapter |
| OIDC/JWT issuer | API authentication and role extraction | JWT/OIDC configuration |
| MillionVerifier | Email validation, when configured | HTTP API |

Provider credentials, endpoint URLs, and secret references are deployment-owned. They must not be placed in this document.

## 6. Deployment & Infrastructure

**Cloud provider:** Google Cloud Platform, with deployment assets also supporting an OCP platform path for SMTP delivery.

**Runtime packaging:** Both services build non-root distroless Python runtime images. `notify-api` also has a separate migration image whose entrypoint runs `flask db upgrade`.

**Infrastructure represented in this repository:**

- Docker and Docker Compose for local development
- Kubernetes and Google Cloud deployment assets under each service's `devops/` directory
- Cloud Deploy configuration under `devops/gcp/`
- Cloud SQL Connector or Cloud SQL Auth Proxy sidecar database connectivity
- Google Cloud Pub/Sub push subscriptions

**Local ports:**

- PostgreSQL: host `5433`
- `notify-api`: `5001`
- `notify-delivery`: `5002`

**CI/CD:** The package READMEs reference BC Registries workflows in the parent `bcros-common` repository. Workflow definitions are not present in this repository subtree, so pipeline stages and promotion rules must be verified from the parent repository before documenting them as facts.

**Monitoring and logging:** Structured logging is used in application code. Production dashboards, alerts, trace destinations, log queries, SLOs, and escalation policy are not defined in this repository.

## 7. Security Considerations

**Authentication:**

- API business endpoints use OIDC/JWT authentication.
- Role extraction uses `realm_access.roles`.
- Pub/Sub delivery authentication can validate the push identity and JWT according to delivery configuration.

**Authorization:** API roles include `SYSTEM`, `PUBLIC_USER`, `STAFF`, and `JOB`, with endpoint-specific restrictions.

**Data protection:**

- Database passwords, provider credentials, OIDC secrets, and API keys are environment/secret configuration and must not be committed.
- Runtime images run as non-root users.
- Logs must not contain notification bodies, attachment bytes, credentials, JWTs, or unrestricted recipient data.
- Development mode can restrict recipients through the database safe list.

**Security follow-up:** Confirm TLS termination, secret manager references, Pub/Sub service-account bindings, network controls, data retention, and incident response procedures from deployment configuration.

## 8. Development & Testing Environment

**Prerequisites:** Python 3.12+, `uv`, Docker, and Docker Compose.

**Local setup:** Run `./run_local.sh` from the repository root after creating the environment file expected by the script. The script starts PostgreSQL, applies migrations, and starts both Flask services. It does not emulate Pub/Sub.

**Test commands:**

```bash
cd notify-api
uv run python -m pytest
uv run ruff check .

cd ../notify-delivery
uv run python -m pytest
uv run ruff check .
```

**Test framework:** pytest with coverage, mocking, and marker support.

**Code quality:** Ruff for linting and formatting. Pydantic/Flask-Pydantic for request validation. `uv` manages dependencies.

**Testing limitation:** Most repository tests are unit tests. End-to-end Pub/Sub, provider, cloud database, deployment, and cross-version compatibility tests require external infrastructure or a dedicated harness.

## 9. Future Considerations / Roadmap

The following items are architectural follow-ups identified from the current implementation:

- Define provider-level idempotency to prevent duplicate sends during at-least-once Pub/Sub retries.
- Add or standardize delivery liveness/readiness endpoints.
- Decide how URL-backed attachment size should be validated, including timeout and SSRF controls.
- Document and test API/delivery compatibility during shared model and migration rollouts.
- Centralize a non-secret configuration inventory for topics, subscriptions, provider flags, and deployment environments.
- Add production SLOs, alert thresholds, dead-letter handling, and operator escalation documentation.

These are recommendations, not committed delivery dates.

## 10. Project Identification

| Field | Value |
| --- | --- |
| Project name | BC Registries Notify Service |
| Repository | `bcgov/bcros-common`, `notify-service` subtree |
| Repository URL | <https://github.com/bcgov/bcros-common> |
| Primary contact/team | BC Registries; confirm current operational owner in deployment documentation |
| Last updated | 2026-09-22 |
| Canonical architecture document | `ARCHITECTURE.md` |

## 11. Glossary / Acronyms

| Term | Definition |
| --- | --- |
| API | Application Programming Interface; here, the authenticated `notify-api` service |
| Notify (BC) | BC Government notification provider integration |
| CloudEvent | Structured event envelope used between API and delivery |
| GC Notify | Government of Canada Notify provider integration |
| OCP | OpenShift Container Platform deployment path |
| OIDC | OpenID Connect authentication protocol |
| Pub/Sub | Google Cloud asynchronous messaging service |
| STRR | Short-term rental regulation request identifier used for Housing routing |
| SMTP | Simple Mail Transfer Protocol used for email delivery |
| SLO | Service Level Objective |
| Worker | `notify-delivery`, the asynchronous provider execution service |
