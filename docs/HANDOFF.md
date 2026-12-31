# SRE Academy Automation Lab - Context Handoff

This document summarizes a chat session's worth of work so it can be handed to
a different Claude session (e.g. Claude Code in VS Code) as context. Everything
below reflects the current, confirmed state - not the many earlier wrong
assumptions along the way (kept here only where it matters for why something
is built the way it is).

## Who's involved

- **Sushil ("offset")** - SRE at GuhaTek Consulting Services, building this
  automation track.
- **Anuprabha M V** - teammate, co-building the automation track.
- This track's manager assigned the SRE Academy training work and owns
  track-level decisions.
- A separate engineer is building the parallel **observability** track
  (separate from this one).

## What this is

GuhaTek's "SRE Academy" training has (at least) two tracks:
- **Observability** - currently a native-Linux setup (no Docker, no
  Kubernetes) running Spring PetClinic with Prometheus/Grafana/Jaeger/
  OpenSearch installed directly on the host (branch
  `sre-otel-production-linux` of `dharsanv-guhateh/sre-otel-observability-lab`).
- **Automation** (Sushil & Anuprabha's - this repo) - L6-L7: scaling scripts,
  pod/container restart, cleanup, and self-healing capabilities.

## Key decision: the two tracks are separate environments

The original ask said self-healing should use "Kubernetes healthchecks."
Over several rounds of back-and-forth (the environment assumption kept
shifting - minikube, then docker-compose, then native-Linux-no-k8s for
the observability side), management was asked directly to clarify, and
confirmed:

> "purely native kube" = an **actual Kubernetes cluster** (`kind` or
> similar suggested), **not** the observability track's
> native-Linux/no-Kubernetes setup.

So: **this automation track runs its own standalone `kind` cluster**,
completely decoupled from whatever the observability track does. This
is deliberate and confirmed, not an open question.

## Sample app

Spring PetClinic - specifically the **monolith**
(`github.com/spring-projects/spring-petclinic`), not the separate
`spring-petclinic-microservices` repo. This repo was provided directly
as the target for this lab.

Important facts discovered by actually reading the upstream repo's `k8s/`
folder (don't rebuild this from assumptions - it's vendored into this repo):
- `k8s/petclinic.yml` + `k8s/db.yml` are ready-to-apply manifests - **no
  image build needed**, they use a public pre-built image `dsyer/petclinic`
  (Docker Hub, untagged = `latest` - a third-party dependency, not ours).
- The app's container is named **`workload`**, not `petclinic` - matters for
  any strategic-merge patch targeting it by name.
- Liveness/readiness probes already ship in the upstream manifest, at
  `/livez` and `/readyz` (enabled via
  `management.endpoint.health.probes.add-additional-paths=true`), NOT
  `/actuator/health/liveness` style paths.
- The app needs **Postgres** (a Secret + sidecar Deployment,
  `servicebinding.io/postgresql` binding) to pass readiness.
- The app's Service listens on **port 80** (→ targetPort 8080 on the pod) -
  port 8080 itself is not exposed on the Service.
- `/vets.html` is a confirmed-real endpoint (`VetController.java`,
  `@GetMapping("/vets.html")`), good for load-testing.

## Repo layout (what's been built)

```
sre-academy-automation-lab/    # repo name (see "Repo" section below)
├── .github/workflows/dry-run.yml   # CI: runs the full lab on ARC self-hosted runners
├── ci/test_lab.sh                  # end-to-end dry-run script: creates kind cluster,
│                                   # deploys everything, asserts real behavior at each step
├── docs/SETUP.md                   # full manual walkthrough for trainees/instructors
├── manifests/
│   ├── petclinic-app.yml           # vendored from upstream spring-petclinic k8s/petclinic.yml
│   ├── petclinic-db.yml            # vendored from upstream spring-petclinic k8s/db.yml
│   ├── probes-patch.yaml           # adds CPU requests (needed for HPA) to the "workload" container
│   ├── hpa.yaml                    # HorizontalPodAutoscaler, 2-6 replicas, 50% CPU target
│   ├── load-generator.yaml         # 6 concurrent busybox pods hitting /vets.html for the HPA demo
│   ├── remediator-deployment.yaml  # deploys the webhook receiver + RBAC (namespace "ops")
│   └── alertmanager-remediation-route.yaml  # routes KubePodNotReady alert to the webhook
├── scripts/
│   ├── scale.py                    # L6.2: safe deployment scaling (dry-run default, --apply to act)
│   ├── restart_unhealthy_pods.py   # L6.3: deletes CrashLoopBackOff/stuck-NotReady pods (owned pods only)
│   └── cleanup.py                  # L6.4: removes Failed pods + finished Jobs
└── webhook/
    ├── remediator.py               # Flask webhook: Alertmanager POST → calls restart_unhealthy_pods.py
    ├── Dockerfile
    └── requirements.txt
```

All three Python scripts use the official Kubernetes Python client directly
(no `kubectl` shelling out), default to dry-run, require `--apply` for real
changes, and log every action to a local `.log` file.

## Real bugs found and fixed while building this

These were caught by actually reading upstream sources and reasoning through
runtime behavior - not by running the real cluster (this build environment
couldn't reach Docker Hub to actually spin up `kind`, see "Known
limitations" below).

1. **In-cluster credentials bug (found, then found again)**: all three
   scripts' `load_client()`/`load_clients()` originally only called
   `config.load_kube_config()` (needs `~/.kube/config`). But the remediator
   webhook runs `restart_unhealthy_pods.py` *from inside its own Pod* via
   `subprocess` - there's no kubeconfig file there, only a service-account
   token. **The self-healing path (the whole point of L7.3) would have
   failed every time it actually tried to act.** First fix: try
   `config.load_incluster_config()` first, fall back to `load_kube_config()`.
   **That introduced a second, real bug**, caught by actually running
   `ci/test_lab.sh` against a live `arc-dev` run (not predicted up front):
   a self-hosted ARC runner job is *itself* a Kubernetes Pod on the host
   cluster, so it always has its own incidental service-account token
   mounted too - unrelated to the throwaway `kind` cluster the job just
   created. Preferring in-cluster config meant the scripts, when run
   directly in CI, silently bound to the **ARC host cluster's** API server
   instead of the test's `kind` cluster, and failed with a confusing RBAC
   `Forbidden` reading a deployment that simply didn't exist there. Final
   fix: flip the order - `load_kube_config()` first (correct for a laptop
   trainee AND for direct CI invocation), falling back to
   `load_incluster_config()` only when no kubeconfig exists at all, which
   is the real signal for "running inside the remediator Pod."
2. **Wrong container name in `probes-patch.yaml`**: originally targeted
   container name `petclinic`; the real upstream container is named
   `workload`. A Kubernetes strategic-merge patch matches containers by
   name - applying the wrong name would have **added a second, broken
   container** instead of patching the real one. Fixed, and simplified the
   file to only add CPU requests (since probes already ship upstream).
3. **Wrong port in `load-generator.yaml`**: hit the petclinic Service on
   `:8080`, but the Service only exposes `:80` (mapped to the pod's
   targetPort 8080). That request would never connect, so the HPA demo would
   silently never see load. Fixed to `:80`.

## CI setup (the point of pushing this to GitHub)

This sandbox's network only allows GitHub + package registries - it could
**not** pull `kindest/node` from Docker Hub to actually run `kind`, and
building `kubectl` from source hit the same wall (Go module proxy + dozens
of `k8s.io`/`sigs.k8s.io`/`golang.org` vanity-import redirects are all
blocked). So **none of this has been tested against a real live cluster
yet** - only YAML-validated and `py_compile`-checked.

Plan: push to GitHub, run `.github/workflows/dry-run.yml` on GuhaTek's
existing self-hosted ARC runners (which should have normal internet
access), and let `ci/test_lab.sh` actually prove this works end-to-end -
real `kind` cluster, real Postgres + PetClinic, real script runs with
assertions, real Helm install of kube-prometheus-stack, real remediator pod
exec'd into to confirm the in-cluster-credentials fix actually works.

**`.github/workflows/dry-run.yml` needs its `runs-on:` label edited** to
match the actual ARC runner labels in the GuhaTek org before it'll pick up a
job - currently a placeholder (`[self-hosted, linux]`).

## Repo

- Attempted to create `GuhaTek/sre-academy-labs` directly via the GitHub
  MCP tool - failed: the Claude GitHub App doesn't have org-admin access to
  create repos in GuhaTek. **You'll need to create the repo yourself** (or
  have an org admin do it), then push these files.
- Originally created as **`GuhaTek/sre-academy-labs`** (plural), on the
  assumption it might eventually house multiple labs within this
  automation track. Renamed to **`GuhaTek/sre-academy-automation-lab`**
  on 2026-12-31 to make the track scope explicit - this repo is
  specifically the kind-based automation track (L6-L7), not an umbrella
  for every SRE Academy track (the separate native-Linux observability
  track stays in its own repo).
- Should be **private**.

## Known limitations / still open

- **Fully run end-to-end twice now**: once in CI against a real `kind`
  cluster (`.github/workflows/dry-run.yml` run 52502477518), and once by
  a real trainee on Windows 11 + WSL2 (Docker Desktop), all the way
  through to a confirmed real remediation action
  (`result=APPLIED`). See `docs/SETUP.md`'s "Known limitations" for the
  full list of real bugs found and fixed across both runs - several were
  only ever going to surface on a real machine (PID 1's SIGSTOP being
  silently dropped by the kernel, JVM startup throttled to death by the
  CPU limit, the alert/remediation-script criteria never overlapping).
- PID 1 inside `dsyer/petclinic` is confirmed to be the JVM itself
  (`java org.springframework.boot.loader.launch.JarLauncher`), not a
  shell wrapper - verified via `ps aux` on the WSL2 run. This is now
  moot for the "break it" demo anyway, since `kill -STOP 1` doesn't work
  on any container's PID 1 regardless (see `docs/SETUP.md`); step 5 uses
  `kubectl delete pod` or scaling down the DB dependency instead.
- `dsyer/petclinic` is a third-party Docker Hub image, untagged (`latest`)
  - pin a digest if you want the training session to be reproducible
  regardless of what's on Docker Hub that day.
- Decision pending on whether an externally-provided webhook receiver
  will be used instead of the one built here (`webhook/remediator.py`) -
  not yet confirmed either way; this repo's webhook is built, deployed,
  and confirmed working end-to-end regardless.

## User preferences to carry over

- Never commit, push, or make infrastructure changes without explicit
  review first.
- Validate assumptions against actual evidence (repo files, cluster state)
  before proceeding - don't state conclusions that aren't grounded in
  something actually observed.
- Prefer safe, minimal, well-scoped changes - one thing at a time.
