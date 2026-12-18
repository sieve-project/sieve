FROM quay.io/prometheus/busybox-linux-amd64@sha256:7bc71bbd00807c58e28ad12ba1e34af525aa366aaa7711fc6e3bfe7a5053de68

COPY --chmod=0755 operator /bin/operator

USER 65534

LABEL org.opencontainers.image.source="https://github.com/prometheus-operator/prometheus-operator" \
      org.opencontainers.image.version="0.94.2" \
      org.opencontainers.image.licenses="Apache-2.0"

ENTRYPOINT ["/bin/operator"]
