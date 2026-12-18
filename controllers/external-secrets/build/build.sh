#!/bin/sh
set -eu
# The pinned release already includes generated code and CRDs.
# Keep a parent go.work (such as Sieve's own) out of the build.
export GOWORK=off
make build-amd64 --assume-old=generate
docker build --platform "${SIEVE_BUILD_PLATFORM:-linux/amd64}" \
  --build-arg TARGETOS=linux --build-arg TARGETARCH=amd64 \
  -t sieve-external-secrets:latest -f Dockerfile .
