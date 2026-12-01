#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_ROOT="$(cd "$ROOT/.." && pwd)"
CONFIG="${CONFIG:-$ROOT/config.env}"

if [[ ! -f "$CONFIG" ]]; then
  echo "missing $CONFIG" >&2
  exit 1
fi

IMAGE_PREFIX="$(sed -n 's/^IMAGE_PREFIX=//p' "$CONFIG" | head -n1)"
IMAGE_TAG="$(sed -n 's/^IMAGE_TAG=//p' "$CONFIG" | head -n1)"
REGION="${REGION:-us-east-1}"
ECR_REGISTRY="${ECR_REGISTRY:-836283271654.dkr.ecr.${REGION}.amazonaws.com}"

if [[ -z "$IMAGE_PREFIX" || -z "$IMAGE_TAG" ]]; then
  echo "IMAGE_PREFIX and IMAGE_TAG are required in $CONFIG" >&2
  exit 1
fi

if [[ "$IMAGE_PREFIX" == *".dkr.ecr."* ]]; then
  aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$ECR_REGISTRY"
fi

docker build -t "$IMAGE_PREFIX:$IMAGE_TAG" "$DEPLOY_ROOT/bridge"
docker push "$IMAGE_PREFIX:$IMAGE_TAG"
echo "pushed $IMAGE_PREFIX:$IMAGE_TAG"
