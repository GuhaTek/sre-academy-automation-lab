# SRE Academy — Automation Lab (L6-L7)

Hands-on Kubernetes automation lab: scaling, self-healing, HPA, and
alert-to-remediation. Runs on a standalone `kind` (Kubernetes-in-Docker)
cluster — no shared infrastructure, no dependency on any other track.

## Start here

- **Trainees**: [docs/QUICKSTART.md](docs/QUICKSTART.md) — step-by-step
  runbook to install, deploy, and run the lab.
- **Instructors / maintainers**: [docs/SETUP.md](docs/SETUP.md) — the
  same steps with rationale, known limitations, and what to check before
  a live session.
- **Handoff / history**: [docs/HANDOFF.md](docs/HANDOFF.md) — background
  on decisions made and issues found while building this track.

## What's in here

| Path | Contents |
|---|---|
| `docs/` | Quickstart, setup guide, handoff notes |
| `manifests/` | Kubernetes manifests for the sample app, probes, HPA, and the remediation webhook |
| `scripts/` | `scale.py`, `restart_unhealthy_pods.py`, `cleanup.py` — the automation exercises (L6) |
| `webhook/` | Alert-to-remediation webhook (L7.3) |
| `ci/` | `test_lab.sh` — end-to-end test run against a real `kind` cluster |
| `.github/workflows/` | CI pipeline that runs `ci/test_lab.sh` on every change |

## Status

Validated end-to-end both in CI (`.github/workflows/dry-run.yml`, against
a real `kind` cluster) and on a real trainee machine (Windows 11 + WSL2),
including the full alert → webhook → auto-remediation flow firing for
real.
