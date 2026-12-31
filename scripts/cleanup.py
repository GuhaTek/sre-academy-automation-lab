#!/usr/bin/env python3
"""
cleanup.py - SRE Academy Lab L6.4: remove finished Jobs and failed/evicted pods.

Cross-platform (Windows/Ubuntu) replacement for the original cleanup.sh.
Uses the Kubernetes Python client, not kubectl field-selectors, so the
logic is explicit and testable rather than depending on exactly which
fields the installed kubectl/server version supports.

Usage:
    python cleanup.py <namespace> [--apply]

Behaviour:
    - Lists pods with status.phase == "Failed" (this includes, but is not
      limited to, Evicted pods - the script prints each pod's reason so
      you can see why before deleting).
    - Lists Jobs whose .status.succeeded >= 1.
    - Defaults to dry-run; deletions require --apply.
    - Idempotent: running it twice with nothing left to clean is a no-op,
      not an error.
    - Logs every run to cleanup_actions.log.
"""

import argparse
import getpass
import logging
import sys

try:
    from kubernetes import client, config
    from kubernetes.client.rest import ApiException
except ImportError:
    sys.exit("Missing dependency. Run: pip install kubernetes")

LOG_FILE = "cleanup_actions.log"

logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s %(message)s",
)


def log_action(message: str) -> None:
    logging.info(message)
    print(f"[log] {message}")


def load_clients():
    # Kubeconfig first: this covers trainees running from their own laptop
    # AND running directly (e.g. in CI, as this repo's dry-run.yml does) on
    # a self-hosted ARC runner - which is itself a Kubernetes Pod, so it
    # always has an incidental ServiceAccount token mounted for its OWN
    # host cluster. Trying in-cluster config first would silently succeed
    # against that unrelated host cluster instead of the kind cluster under
    # test, and fail with a confusing RBAC "Forbidden" rather than a clear
    # error. Fall back to in-cluster only when no kubeconfig exists at all
    # - the real case being the remediator Pod, which has no kubeconfig
    # file and must use its own in-cluster credentials.
    try:
        config.load_kube_config()
    except config.ConfigException:
        try:
            config.load_incluster_config()
        except Exception as exc:  # noqa: BLE001 - want a readable message, not a traceback
            sys.exit(
                "Could not load Kubernetes credentials (no kubeconfig found, and not "
                f"running in-cluster - is kind running? (`kind get clusters`)): {exc}"
            )
    return client.CoreV1Api(), client.BatchV1Api()


def find_failed_pods(core_api, namespace: str):
    pods = core_api.list_namespaced_pod(namespace).items
    failed = []
    for pod in pods:
        if pod.status.phase == "Failed":
            reason = pod.status.reason or "Unknown"
            failed.append((pod.metadata.name, reason))
    return failed


def find_finished_jobs(batch_api, namespace: str):
    jobs = batch_api.list_namespaced_job(namespace).items
    finished = []
    for job in jobs:
        succeeded = job.status.succeeded or 0
        if succeeded >= 1:
            finished.append(job.metadata.name)
    return finished


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Clean up finished Jobs and failed/evicted pods in a namespace."
    )
    parser.add_argument("namespace")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete. Without this flag the script only lists what it would remove.",
    )
    args = parser.parse_args()

    core_api, batch_api = load_clients()
    user = getpass.getuser()

    failed_pods = find_failed_pods(core_api, args.namespace)
    finished_jobs = find_finished_jobs(batch_api, args.namespace)

    if not failed_pods and not finished_jobs:
        print(f"Nothing to clean up in namespace '{args.namespace}'.")
        log_action(f"user={user} action=cleanup ns={args.namespace} result=NOTHING_TO_DO")
        return

    print("Failed pods found:")
    for name, reason in failed_pods:
        print(f"  - {name} (reason: {reason})")
    print("Finished Jobs found:")
    for name in finished_jobs:
        print(f"  - {name}")

    if not args.apply:
        print("\n[dry-run] Nothing deleted. Re-run with --apply to actually remove these.")
        log_action(
            f"user={user} action=cleanup ns={args.namespace} "
            f"failed_pods={[p[0] for p in failed_pods]} finished_jobs={finished_jobs} "
            f"result=DRY_RUN"
        )
        return

    deleted_pods, pod_errors = [], []
    for name, _reason in failed_pods:
        try:
            core_api.delete_namespaced_pod(name, args.namespace)
            deleted_pods.append(name)
        except ApiException as exc:
            pod_errors.append((name, exc.reason))

    deleted_jobs, job_errors = [], []
    for name in finished_jobs:
        try:
            # Foreground propagation so completed Pods owned by the Job go too.
            batch_api.delete_namespaced_job(
                name,
                args.namespace,
                propagation_policy="Foreground",
            )
            deleted_jobs.append(name)
        except ApiException as exc:
            job_errors.append((name, exc.reason))

    print(f"\nDeleted {len(deleted_pods)} pod(s), {len(deleted_jobs)} job(s).")
    if pod_errors or job_errors:
        print(f"Errors: pods={pod_errors} jobs={job_errors}")

    log_action(
        f"user={user} action=cleanup ns={args.namespace} "
        f"deleted_pods={deleted_pods} pod_errors={pod_errors} "
        f"deleted_jobs={deleted_jobs} job_errors={job_errors} result=APPLIED"
    )


if __name__ == "__main__":
    main()
