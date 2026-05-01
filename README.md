# GitHub Data Pipeline on Minikube

A production-quality data pipeline that pulls GitHub API data into PostgreSQL, running on Minikube with full observability via **OpenTelemetry → Prometheus → Grafana**.

---

## Architecture

```
GitHub API
    │
    ▼
┌─────────────────────────────────────────────────────────┐
│  Kubernetes (Minikube)  ─── namespace: github-pipeline  │
│                                                         │
│  ┌──────────────────┐     ┌────────────────────────┐   │
│  │  Pipeline CronJob│────▶│  PostgreSQL             │   │
│  │  (Python script) │     │  (commits, PRs,         │   │
│  │                  │     │   issues, releases,     │   │
│  │  fetch.py        │     │   repo_stats,           │   │
│  │  transform.py    │     │   pipeline_runs)        │   │
│  │  load.py         │     └────────────────────────┘   │
│  └────────┬─────────┘                                   │
│           │ OTel (gRPC)                                  │
│           ▼                                             │
│  ┌──────────────────┐                                   │
│  │  OTel Collector  │──── traces ──▶ logs               │
│  │                  │──── metrics ─▶ Prometheus         │
│  └──────────────────┘                                   │
│           │                                             │
│           ▼                                             │
│  ┌──────────────────┐     ┌────────────────────────┐   │
│  │  Prometheus      │────▶│  Grafana Dashboard      │   │
│  │  (scrape + alert)│     │  (pre-built panels)     │   │
│  └──────────────────┘     └────────────────────────┘   │
└─────────────────────────────────────────────────────────┘
```

**What the pipeline collects from GitHub:**
- Commits (last 24 hours, configurable)
- Pull Requests (all states)
- Issues (all states, PRs filtered out)
- Releases
- Repository metadata (stars, forks, open issues, language)

**What Grafana shows:**
- Records ingested per entity type over time
- Pipeline run duration (p50 / p95 / p99)
- GitHub API call rate and error rate
- API rate limit remaining
- DB upsert throughput and latency
- Per-entity fetch duration

---

## Prerequisites

Install these tools first (all free):

| Tool | Version | Install |
|------|---------|---------|
| Docker | 24+ | https://docs.docker.com/get-docker/ |
| Minikube | 1.33+ | https://minikube.sigs.k8s.io/docs/start/ |
| kubectl | 1.29+ | https://kubernetes.io/docs/tasks/tools/ |

You also need a **GitHub Personal Access Token** (PAT):
1. Go to https://github.com/settings/tokens/new
2. Select scopes: `repo` (read access is enough for public repos — no scopes needed for public repos, but a token increases rate limits from 60 to 5000 req/hour)
3. Copy the token

---

## Step 1 — Start Minikube

```bash
# Start with enough resources for all components
minikube start --cpus=4 --memory=4096 --driver=docker

# Verify it's running
kubectl get nodes
# Expected: NAME       STATUS   ROLES           AGE   VERSION
#           minikube   Ready    control-plane   ...
```

---

## Step 2 — Build the Pipeline Docker Image

The Minikube cluster has its own Docker daemon. Build directly inside it so the image is available without pushing to a registry.

```bash
# Point your shell's Docker at Minikube's Docker daemon
eval $(minikube docker-env)

# Build the image (from the project root)
docker build -t github-data-pipeline:latest ./pipeline/

# Verify it exists inside Minikube
docker images | grep github-data-pipeline
```

---

## Step 3 — Configure Your Secrets and Target Repo

### 3a. Set your GitHub token and DB password

The easiest way (avoids editing YAML manually):

```bash
kubectl create namespace github-pipeline

kubectl create secret generic pipeline-secrets \
  --namespace github-pipeline \
  --from-literal=GITHUB_TOKEN='ghp_YOUR_TOKEN_HERE' \
  --from-literal=POSTGRES_PASSWORD='changeme'
```

> If you want to use the YAML file instead, base64-encode your values:
> ```bash
> echo -n 'ghp_YOUR_TOKEN' | base64
> echo -n 'changeme' | base64
> # Paste the output into k8s/02-secret.yaml, then skip the kubectl create above
> ```

### 3b. Set the target repository

Edit `k8s/01-configmap.yaml` and change:
```yaml
GITHUB_OWNER: "kubernetes"   # ← your org or GitHub username
GITHUB_REPO:  "kubernetes"   # ← your repository name
```

For example, to track the VS Code repo:
```yaml
GITHUB_OWNER: "microsoft"
GITHUB_REPO:  "vscode"
```

---

## Step 4 — Deploy Everything

Apply manifests in order (namespace first, then dependencies, then the pipeline):

```bash
# Namespace (skip if you already created it in Step 3a)
kubectl apply -f k8s/00-namespace.yaml

# Config and secrets
kubectl apply -f k8s/01-configmap.yaml
kubectl apply -f k8s/02-secret.yaml   # skip if you used kubectl create secret

# PostgreSQL
kubectl apply -f k8s/postgres/

# OTel Collector
kubectl apply -f k8s/monitoring/otel-collector/

# Prometheus
kubectl apply -f k8s/monitoring/prometheus/

# Grafana (datasource + dashboard auto-provisioned)
kubectl apply -f k8s/monitoring/grafana/

# Pipeline CronJob (runs every hour)
kubectl apply -f k8s/pipeline/
```

### Verify all pods are Running

```bash
kubectl get pods -n github-pipeline -w
```

Expected output (after ~60 seconds):
```
NAME                              READY   STATUS    RESTARTS
grafana-xxxxxxxxxx-xxxxx          1/1     Running   0
otel-collector-xxxxxxxxxx-xxxxx   1/1     Running   0
postgres-xxxxxxxxxx-xxxxx         1/1     Running   0
prometheus-xxxxxxxxxx-xxxxx       1/1     Running   0
```

---

## Step 5 — Run the Pipeline Manually (First Test)

The CronJob runs automatically every hour, but let's trigger it now to see data immediately:

```bash
# Create a one-off Job from the CronJob
kubectl create job --from=cronjob/github-pipeline manual-run-1 \
  -n github-pipeline

# Watch the job logs in real time
kubectl logs -n github-pipeline \
  -l job-name=manual-run-1 \
  --follow
```

You should see output like:
```
2026-04-30 10:00:01 INFO pipeline.main — === Pipeline starting: kubernetes/kubernetes ===
2026-04-30 10:00:02 INFO pipeline.main — Connecting to PostgreSQL …
2026-04-30 10:00:03 INFO pipeline.main — Fetching commits …
2026-04-30 10:00:05 INFO fetch — Fetched 142 commits from kubernetes/kubernetes
2026-04-30 10:00:05 INFO load — Upserted 142 rows into commits (0.31s)
...
2026-04-30 10:00:30 INFO pipeline.main — === Pipeline finished in 27.4s — success | commits=142 PRs=100 issues=100 releases=50 ===
```

---

## Step 6 — Open Grafana

```bash
# Opens Grafana in your browser automatically
minikube service grafana -n github-pipeline
```

Login: **admin / admin**

Navigate to **Dashboards → GitHub Pipeline → GitHub Data Pipeline** to see all panels.

---

## Step 7 — Open Prometheus

```bash
minikube service prometheus -n github-pipeline
```

Try these queries in the Prometheus UI:

```promql
# Total records ingested by type
sum by(entity) (github_pipeline_pipeline_records_ingested_total)

# Pipeline run duration p95
histogram_quantile(0.95, rate(github_pipeline_pipeline_run_duration_seconds_bucket[10m]))

# GitHub API error rate
rate(github_pipeline_github_api_errors_total[5m])

# GitHub rate limit remaining
github_pipeline_github_rate_limit_remaining
```

---

## Verify Data in PostgreSQL

```bash
# Open a psql shell in the Postgres pod
kubectl exec -it -n github-pipeline \
  $(kubectl get pod -n github-pipeline -l app=postgres -o jsonpath='{.items[0].metadata.name}') \
  -- psql -U pipeline -d github_data
```

```sql
-- Check what was loaded
SELECT table_name, (SELECT COUNT(*) FROM information_schema.columns 
  WHERE table_name = t.table_name) as cols
FROM information_schema.tables t
WHERE table_schema = 'public';

-- See recent commits
SELECT sha, author_login, committed_at, additions, deletions
FROM commits
ORDER BY committed_at DESC
LIMIT 10;

-- Pipeline run history
SELECT repo_full_name, run_at, duration_sec, commits_loaded, 
       prs_loaded, issues_loaded, status
FROM pipeline_runs
ORDER BY run_at DESC;

-- PR merge time stats
SELECT 
  ROUND(AVG(EXTRACT(epoch FROM (merged_at - created_at))/3600)::numeric, 1) AS avg_hours_to_merge,
  COUNT(*) FILTER (WHERE merged_at IS NOT NULL) AS merged,
  COUNT(*) FILTER (WHERE state = 'open') AS open_prs
FROM pull_requests;
```

---

## Useful Commands

```bash
# See all resources in the namespace
kubectl get all -n github-pipeline

# Check CronJob schedule and history
kubectl get cronjob -n github-pipeline
kubectl get jobs -n github-pipeline

# Stream pipeline logs from the most recent job
kubectl logs -n github-pipeline \
  $(kubectl get pod -n github-pipeline -l app=github-pipeline \
    --sort-by=.status.startTime -o jsonpath='{.items[-1].metadata.name}') \
  --follow

# Check OTel Collector logs
kubectl logs -n github-pipeline -l app=otel-collector --tail=50

# Port-forward Grafana locally without NodePort
kubectl port-forward -n github-pipeline svc/grafana 3000:3000

# Port-forward Prometheus
kubectl port-forward -n github-pipeline svc/prometheus 9090:9090

# Reload Prometheus config without restart
kubectl exec -n github-pipeline \
  $(kubectl get pod -n github-pipeline -l app=prometheus -o jsonpath='{.items[0].metadata.name}') \
  -- wget -qO- --post-data='' http://localhost:9090/-/reload
```

---

## Changing the Pipeline Schedule

Edit `k8s/pipeline/00-cronjob.yaml` and change the `schedule` field:

| Schedule | Cron expression |
|----------|----------------|
| Every hour | `0 * * * *` |
| Every 30 minutes | `*/30 * * * *` |
| Every 6 hours | `0 */6 * * *` |
| Daily at midnight | `0 0 * * *` |

Then re-apply: `kubectl apply -f k8s/pipeline/00-cronjob.yaml`

---

## Cleanup

```bash
# Remove everything (keeps Minikube itself)
kubectl delete namespace github-pipeline

# Stop Minikube
minikube stop

# Delete Minikube entirely
minikube delete
```

---

## Troubleshooting

**Pipeline pod CrashLoopBackOff**
```bash
kubectl describe pod -n github-pipeline <pod-name>
kubectl logs -n github-pipeline <pod-name> --previous
```
Common cause: wrong GitHub token in secret, or Postgres not ready yet.

**OTel Collector not receiving data**
```bash
# Check health endpoint
kubectl exec -n github-pipeline <otel-pod> -- wget -qO- http://localhost:13133/
```

**Grafana shows "No data"**  
Wait for at least one pipeline run to complete, then metrics will start appearing. Metrics are exported every 30s from the pipeline and scraped by Prometheus every 15s.

**Minikube running out of memory**  
Increase resources: `minikube start --cpus=4 --memory=6144`

---

## Project Structure

```
github-data-pipeline/
├── pipeline/
│   ├── main.py          # Entry point — orchestrates fetch → transform → load
│   ├── fetch.py         # GitHub API client (commits, PRs, issues, releases)
│   ├── transform.py     # Flattens raw JSON into clean dicts
│   ├── load.py          # PostgreSQL upserts + schema creation
│   ├── metrics.py       # OpenTelemetry tracing + metrics setup
│   ├── requirements.txt
│   └── Dockerfile
└── k8s/
    ├── 00-namespace.yaml
    ├── 01-configmap.yaml      ← Edit GITHUB_OWNER and GITHUB_REPO here
    ├── 02-secret.yaml         ← Template — use kubectl create secret instead
    ├── postgres/
    │   ├── 00-pvc.yaml
    │   ├── 01-deployment.yaml
    │   └── 02-service.yaml
    ├── pipeline/
    │   └── 00-cronjob.yaml    ← Edit schedule here
    └── monitoring/
        ├── otel-collector/    ← OTel config + deployment
        ├── prometheus/        ← Prometheus config + alerts + deployment
        └── grafana/           ← Grafana + auto-provisioned dashboard
```
# monitoring-pipeline
