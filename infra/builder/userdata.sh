#!/bin/bash
# Temporary image builder (runs once as EC2 user data, then the instance terminates itself).
# Builds every HabitLoop image from the source zip in S3 and pushes it to ECR with the instance role.
# Progress is mirrored to s3://$BUCKET/build/ so it can be followed without any inbound access.
set -uo pipefail
exec > /var/log/habitloop-build.log 2>&1
BUCKET="${bucket}"; REGION="${region}"; REGISTRY="${registry}"; TAG="${image_tag}"; PROJECT="${project}"
sync_log() { aws s3 cp /var/log/habitloop-build.log "s3://$BUCKET/build/build.log" --region "$REGION" --only-show-errors || true; }
finish() { echo "$1" > /tmp/status; aws s3 cp /tmp/status "s3://$BUCKET/build/status.txt" --region "$REGION" --only-show-errors || true; sync_log; shutdown -h now; }
trap 'finish "FAILED at line $LINENO"' ERR
set -e
dnf install -y docker unzip >/dev/null
systemctl start docker
# a small instance: add swap so the larger builds cannot be killed
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
aws s3 cp "s3://$BUCKET/source/habitloop-source.zip" /tmp/src.zip --region "$REGION" --only-show-errors
mkdir -p /src && cd /src && unzip -q /tmp/src.zip
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$REGISTRY"
( while true; do sleep 60; sync_log; done ) &
for pair in ${images}; do
  name="$${pair%%=*}"; dockerfile="$${pair#*=}"
  echo "=== building $name ($dockerfile) at $(date -u +%T)"
  docker build -f "$dockerfile" -t "$REGISTRY/$PROJECT/$name:$TAG" .
  docker push "$REGISTRY/$PROJECT/$name:$TAG"
  docker image rm "$REGISTRY/$PROJECT/$name:$TAG" >/dev/null 2>&1 || true
  docker builder prune -f >/dev/null 2>&1 || true
done
finish "DONE"
