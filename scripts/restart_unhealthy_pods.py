#!/usr/bin/env python3
"""
restart_unhealthy_pods.py — SRE Academy Lab L6.3: self-healing via pod restart.

Finds pods that are stuck in CrashLoopBackOff, or have been Not-Ready for
longer than a threshold, and restarts them by deleting them (their
controller, e.g. a Deployment or ReplicaSet, recreates them). Kubernetes
has no native "restart pod" API, so delete-and-let-the-controller-recreate
is the standard approach.

Usage:
    python restart_unhealthy_pods.py <namespace> [--max-actions N] [--apply]
                                      [--not-ready-minutes N]

Safety rules (per Lab Tasks success criteria for L6.3):
    - Defaults to dry-run; real deletes require --apply.
    - Never touches more than --max-actions pods in a single run
      (default 2). NOTE: this flag limits how many PODS this run acts on,
      not how many times a given pod has restarted — kept the name
      --max-actions rather than the original --max-restarts to avoid that
      exact confusion.
    - Skips "bare" pods with no owner reference (a Deployment, ReplicaSet,
      StatefulSet, Job, etc.) — a bare pod that gets deleted will NOT come
      back, so restarting it would make things worse, not better.
    - Every run is logged to restart_actions.log.
"""

import argparse
import datetime
import getpass
import logging
import sys

try:
    from kubernetes import client, config
    from kubernetes.client.rest import ApiException
except ImportError:
    sys.exit("Missing dependency. Run: pip install kubernetes")

LOG_FILE = "restart_actions.log"

logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s %(message)s",
)


def log_action(message: str) -> None:
    logging.info(message)
    print(f"[log] {message}")


def load_client():
    # Kubeconfig first: this covers trainees running from their own laptop
    # AND running directly (e.g. in CI, as this repo's dry-run.yml does) on
    # a self-hosted ARC runner — which is itself a Kubernetes Pod, so it
    # always has an incidental ServiceAccount token mounted for its OWN
    # host cluster. Trying in-cluster config first would silently succeed
    # against that unrelated host cluster instead of the kind cluster under
    # test, and fail with a confusing RBAC "Forbidden" rather than a clear
    # error. Fall back to in-cluster only when no kubeconfig exists at all
    # — the real case being the remediator Pod, which has no kubeconfig
    # file and must use its own in-cluster credentials.
    try:
        config.load_kube_config()
    except config.ConfigException:
        try:
            config.load_incluster_config()
        except Exception as exc:  # noqa: BLE001 - want a readable message, not a traceback
            sys.exit(
                "Could not load Kubernetes credentials (no kubeconfig found, and not "
                f"running in-cluster — is kind running? (`kind get clusters`)): {exc}"
            )
    return client.CoreV1Api()


def is_crash_looping(pod) -> bool:
    statuses = pod.status.container_statuses or []
    for status in statuses:
        if status.state and status.state.waiting:
            if status.state.waiting.reason == "CrashLoopBackOff":
                return True
    return False


def not_ready_for_longer_than(pod, minutes: int) -> bool:
    conditions = pod.status.conditions or []
    now = datetime.datetime.now(datetime.timezone.utc)
    for cond in conditions:
        if cond.type == "Ready" and cond.status == "False":
            if cond.last_transition_time is None:
                continue
            age = now - cond.last_transition_time
            return age > datetime.timedelta(minutes=minutes)
    return False


def has_owner(pod) -> bool:
    owners = pod.metadata.owner_references or []
    return len(owners) > 0


def find_candidates(core_api, namespace: str, not_ready_minutes: int):
    pods = core_api.list_namespaced_pod(namespace).items
    candidates = []
    skipped_bare = []
    for pod in pods:
        if pod.metadata.deletion_timestamp is not None:
            continue  # already terminating, leave it alone
        unhealthy = is_crash_looping(pod) or not_ready_for_longer_than(pod, not_ready_minutes)
        if not unhealthy:
            continue
        if not has_owner(pod):
            skipped_bare.append(pod.metadata.name)
            continue
        candidates.append(pod.metadata.name)
    return candidates, skipped_bare


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Find and restart (delete) unhealthy pods, within a safety cap."
    )
    parser.add_argument("namespace")
    parser.add_argument(
        "--max-actions",
        type=int,
        default=2,
        help="Maximum number of pods this run will act on (default: 2). "
        "This caps pods-per-run, not restarts-per-pod.",
    )
    parser.add_argument(
        "--not-ready-minutes",
        type=int,
        default=5,
        help="How long a pod must have been Not-Ready before it counts as unhealthy (default: 5).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete the candidate pods. Without this flag the script only lists them.",
    )
    args = parser.parse_args()

    core_api = load_client()
    candidates, skipped_bare = find_candidates(core_api, args.namespace, args.not_ready_minutes)
    user = getpass.getuser()

    if skipped_bare:
        print(
            f"Skipping {len(skipped_bare)} unhealthy pod(s) with no owning controller "
            f"(deleting these would not bring them back): {', '.join(skipped_bare)}"
        )

    if not candidates:
        print(f"No unhealthy, owned pods found in namespace '{args.namespace}'.")
        log_action(f"user={user} action=restart ns={args.namespace} result=NO_CANDIDATES")
        return

    acted_on = candidates[: args.max_actions]
    deferred = candidates[args.max_actions :]

    if not args.apply:
        print(f"[dry-run] Would restart {len(acted_on)} pod(s): {', '.join(acted_on)}")
        if deferred:
            print(
                f"[dry-run] {len(deferred)} more candidate(s) found but beyond "
                f"--max-actions ({args.max_actions}), deferred to a future run: {', '.join(deferred)}"
            )
        log_action(
            f"user={user} action=restart ns={args.namespace} "
            f"candidates={len(candidates)} would_act_on={acted_on} result=DRY_RUN"
        )
        return

    succeeded, failed = [], []
    for pod_name in acted_on:
        try:
            core_api.delete_namespaced_pod(pod_name, args.namespace)
            succeeded.append(pod_name)
        except ApiException as exc:
            failed.append((pod_name, exc.reason))

    print(f"Restarted {len(succeeded)} pod(s): {', '.join(succeeded) or '(none)'}")
    if failed:
        print(f"Failed to restart: {failed}")

    log_action(
        f"user={user} action=restart ns={args.namespace} "
        f"candidates={len(candidates)} restarted={succeeded} failed={failed} "
        f"deferred={deferred} result=APPLIED"
    )


if __name__ == "__main__":
    main()
