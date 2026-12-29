#!/usr/bin/env python3
"""
scale.py — SRE Academy Lab L6.2: safe deployment scaling.

Cross-platform (Windows/Ubuntu) replacement for the original scale.sh.
Uses the Kubernetes Python client directly rather than shelling out to
kubectl, so behaviour is identical on every laptop regardless of shell.

Usage:
    python scale.py <namespace> <deployment> <replicas> [--dry-run] [--apply]

Safety rules (per Lab Tasks success criteria for L6.2):
    - Refuses replica counts outside 1-10.
    - If the namespace looks like production (starts with "prod"),
      requires the operator to type the deployment name back to confirm.
    - Defaults to dry-run; real changes require --apply.
    - Every invocation is logged (timestamp, user, action, result) to
      scale_actions.log in the current directory.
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
    sys.exit(
        "Missing dependency. Run: pip install kubernetes\n"
        "(This script needs the official Kubernetes Python client.)"
    )

MIN_REPLICAS = 1
MAX_REPLICAS = 10

LOG_FILE = "scale_actions.log"

logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s %(message)s",
)


def log_action(message: str) -> None:
    """Write one line to the log file AND echo it to the terminal."""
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
    return client.AppsV1Api()


def is_prod_namespace(namespace: str) -> bool:
    return namespace.lower().startswith("prod")


def confirm_prod_action(namespace: str, deployment: str) -> bool:
    print(
        f"\nNamespace '{namespace}' looks like production.\n"
        f"Type the deployment name exactly ('{deployment}') to continue, "
        "or anything else to abort."
    )
    typed = input("> ").strip()
    return typed == deployment


def current_replicas(apps_api, namespace: str, deployment: str) -> int:
    try:
        dep = apps_api.read_namespaced_deployment(deployment, namespace)
    except ApiException as exc:
        sys.exit(f"Could not read deployment '{deployment}' in '{namespace}': {exc.reason}")
    return dep.spec.replicas


def scale_deployment(apps_api, namespace: str, deployment: str, replicas: int) -> None:
    patch = {"spec": {"replicas": replicas}}
    apps_api.patch_namespaced_deployment_scale(deployment, namespace, patch)


def main() -> None:
    parser = argparse.ArgumentParser(description="Safely scale a Deployment's replica count.")
    parser.add_argument("namespace")
    parser.add_argument("deployment")
    parser.add_argument("replicas", type=int)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would happen without changing anything (this is also the default).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually perform the scale. Without this flag the script only simulates.",
    )
    args = parser.parse_args()

    # --dry-run is implied unless --apply is explicitly passed.
    dry_run = not args.apply

    if args.replicas < MIN_REPLICAS or args.replicas > MAX_REPLICAS:
        sys.exit(
            f"Refusing: {args.replicas} replicas is outside the allowed range "
            f"[{MIN_REPLICAS}-{MAX_REPLICAS}]."
        )

    apps_api = load_client()
    before = current_replicas(apps_api, args.namespace, args.deployment)
    user = getpass.getuser()

    if is_prod_namespace(args.namespace) and not dry_run:
        if not confirm_prod_action(args.namespace, args.deployment):
            log_action(
                f"user={user} action=scale ns={args.namespace} deploy={args.deployment} "
                f"target={args.replicas} result=ABORTED (prod confirmation failed)"
            )
            sys.exit("Aborted: confirmation did not match.")

    if dry_run:
        print(
            f"[dry-run] Would scale {args.namespace}/{args.deployment} "
            f"from {before} -> {args.replicas} replicas. "
            f"Re-run with --apply to actually do this."
        )
        log_action(
            f"user={user} action=scale ns={args.namespace} deploy={args.deployment} "
            f"before={before} target={args.replicas} result=DRY_RUN"
        )
        return

    try:
        scale_deployment(apps_api, args.namespace, args.deployment, args.replicas)
    except ApiException as exc:
        log_action(
            f"user={user} action=scale ns={args.namespace} deploy={args.deployment} "
            f"before={before} target={args.replicas} result=ERROR detail={exc.reason}"
        )
        sys.exit(f"Scale failed: {exc.reason}")

    print(f"Scaled {args.namespace}/{args.deployment} from {before} -> {args.replicas} replicas.")
    log_action(
        f"user={user} action=scale ns={args.namespace} deploy={args.deployment} "
        f"before={before} target={args.replicas} result=APPLIED"
    )


if __name__ == "__main__":
    main()
