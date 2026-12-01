#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLUSTER="${CLUSTER:-gx-adx-eks-ue1}"
REGION="${REGION:-us-east-1}"
CONFIG="${CONFIG:-$ROOT/config.env}"

if [[ ! -f "$CONFIG" ]]; then
  echo "missing $CONFIG; run: cp $ROOT/config.env.example $CONFIG" >&2
  exit 1
fi

python3 "$ROOT/render.py" "$CONFIG"

NAMESPACE="$(python3 - "$CONFIG" <<'PY'
import sys
from pathlib import Path
for line in Path(sys.argv[1]).read_text().splitlines():
    if line.startswith("NAMESPACE="):
        print(line.split("=", 1)[1].strip())
        break
else:
    print("test")
PY
)"
IMAGE_PULL_SECRET="$(python3 - "$CONFIG" <<'PY'
import sys
from pathlib import Path
for line in Path(sys.argv[1]).read_text().splitlines():
    if line.startswith("IMAGE_PULL_SECRET="):
        print(line.split("=", 1)[1].strip())
        break
PY
)"

echo "cluster context: $(kubectl config current-context)"
echo "namespace: $NAMESPACE"

if [[ -n "${IMAGE_PULL_SECRET:-}" ]]; then
  kubectl -n "$NAMESPACE" get secret "$IMAGE_PULL_SECRET" >/dev/null 2>&1 || {
    echo "missing image pull secret $IMAGE_PULL_SECRET in namespace $NAMESPACE" >&2
    exit 1
  }
fi

echo "current context: $(kubectl config current-context)"
CURRENT_CONTEXT="$(kubectl config current-context)"
if [[ "$CURRENT_CONTEXT" != "$CLUSTER" && "$CURRENT_CONTEXT" != *"/$CLUSTER" ]]; then
  echo "refusing to deploy: expected context $CLUSTER, got $CURRENT_CONTEXT" >&2
  exit 1
fi

kubectl apply -k "$ROOT"
kubectl -n "$NAMESPACE" rollout status deployment/searxng --timeout=180s
kubectl -n "$NAMESPACE" rollout status deployment/crawl4ai --timeout=300s
kubectl -n "$NAMESPACE" rollout status deployment/gpt-researcher --timeout=300s
kubectl -n "$NAMESPACE" rollout status deployment/bridge --timeout=180s

echo
kubectl -n "$NAMESPACE" get pods,svc,ingress
