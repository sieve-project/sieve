FROM quay.io/prometheus/busybox-linux-amd64@sha256:848b075770d73658e0786d4923e1f247335b3e99837170395da8b2a4141ba5c2

COPY --chmod=0755 operator /bin/operator

USER 65534

LABEL org.opencontainers.image.source="https://github.com/prometheus-operator/prometheus-operator" \
      org.opencontainers.image.version="0.94.2" \
      org.opencontainers.image.licenses="Apache-2.0"

ENTRYPOINT ["/bin/operator"]
