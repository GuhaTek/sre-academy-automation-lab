#!/usr/bin/env python3
"""
remediator.py — SRE Academy Lab L7.3: alert-to-remediation webhook receiver.

Why this exists (this is the answer to Ganesh's "what's the use case"
question): Alertmanager can only send an HTTP POST when an alert fires —
it cannot run a script by itself. This is the small service that sits on
the receiving end of that POST, decides whether the alert is one it's
allowed to act on, applies a cool-down so a flapping alert doesn't
trigger a restart every few seconds, and then calls the L6.3
restart-unhealthy-pods logic for real.

Deploy this in the "ops" namespace (per the original Lab Tasks
prerequisites) and point an Alertmanager webhook_configs route at it,
e.g.:

    route:
      receiver: remediator
      matchers:
        - alertname = "KubePodNotReady"
    receivers:
      - name: remediator
        webhook_configs:
          - url: http://remediator.ops:8080/alert

Safety rules:
    - Only acts on alerts whose namespace label matches ALLOWED_NAMESPACE
      (default: petclinic). Anything else is logged and ignored.
    - Cool-down: skips a second action for the same deployment within
      COOLDOWN_MINUTES (default 10) of the last one, and logs the skip.
    - Calls restart_unhealthy_pods.py with --max-actions 1 --apply — one
      pod per trigger, not a mass restart.

Run:
    pip install flask
    python remediator.py
"""

import datetime
import logging
import os
import subprocess
import sys

try:
    from flask import Flask, jsonify, request
except ImportError:
    sys.exit("Missing dependency. Run: pip install flask")

ALLOWED_NAMESPACE = os.environ.get("ALLOWED_NAMESPACE", "petclinic")
COOLDOWN_MINUTES = int(os.environ.get("COOLDOWN_MINUTES", "10"))
RESTART_SCRIPT = os.environ.get(
    "RESTART_SCRIPT", os.path.join(os.path.dirname(__file__), "..", "scripts", "restart_unhealthy_pods.py")
)

app = Flask(__name__)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("remediator")

# In-memory cool-down tracker: {deployment_name: last_action_datetime}.
# A restart of this process clears it — fine for a training lab; a
# production version would persist this somewhere durable.
_last_action: dict[str, datetime.datetime] = {}


def in_cooldown(deployment: str) -> bool:
    last = _last_action.get(deployment)
    if last is None:
        return False
    return datetime.datetime.now() - last < datetime.timedelta(minutes=COOLDOWN_MINUTES)


def run_remediation(namespace: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            RESTART_SCRIPT,
            namespace,
            "--max-actions",
            "1",
            "--apply",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )


@app.route("/alert", methods=["POST"])
def alert():
    payload = request.get_json(force=True, silent=True) or {}
    alerts = payload.get("alerts", [])

    results = []
    for a in alerts:
        labels = a.get("labels", {})
        alertname = labels.get("alertname", "unknown")
        namespace = labels.get("namespace", "unknown")
        deployment = labels.get("deployment") or labels.get("pod", "unknown")

        if namespace != ALLOWED_NAMESPACE:
            log.info(
                "Ignoring alert=%s namespace=%s (only acting on namespace=%s)",
                alertname, namespace, ALLOWED_NAMESPACE,
            )
            results.append({"alertname": alertname, "action": "ignored_out_of_scope"})
            continue

        if in_cooldown(deployment):
            log.info(
                "Skipping alert=%s deployment=%s: inside %sm cool-down",
                alertname, deployment, COOLDOWN_MINUTES,
            )
            results.append({"alertname": alertname, "action": "skipped_cooldown"})
            continue

        log.info("Acting on alert=%s namespace=%s deployment=%s", alertname, namespace, deployment)
        proc = run_remediation(namespace)
        _last_action[deployment] = datetime.datetime.now()
        log.info("Remediation stdout: %s", proc.stdout.strip())
        if proc.returncode != 0:
            log.warning("Remediation script exited %s: %s", proc.returncode, proc.stderr.strip())
        results.append({"alertname": alertname, "action": "remediated", "exit_code": proc.returncode})

    return jsonify({"results": results}), 200


@app.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok"}), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
