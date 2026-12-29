FROM python:3.12-slim

WORKDIR /app

# Build context must be the REPO ROOT (one level above webhook/), not
# the webhook/ folder itself, so this can also pull in scripts/. Example:
#   docker build -f webhook/Dockerfile -t remediator:lab .
# (run that command from sre-academy-automation/, the parent of webhook/)

COPY webhook/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY webhook/remediator.py .
COPY scripts/restart_unhealthy_pods.py ./scripts/restart_unhealthy_pods.py

ENV RESTART_SCRIPT=/app/scripts/restart_unhealthy_pods.py

EXPOSE 8080
CMD ["python", "remediator.py"]
