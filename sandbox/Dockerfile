# Use the backend base image's CA bundle for HTTPS mirrors on minimal Ubuntu.
FROM python:3.11-slim AS mirror-certs
FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive
COPY --from=mirror-certs /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
ARG APT_MIRROR=

RUN set -eu; \
    if [ -n "$APT_MIRROR" ]; then \
        awk -v mirror="${APT_MIRROR%/}" '$1 == "deb" { $2 = mirror } { print }' \
            /etc/apt/sources.list > /tmp/ubuntu.list; \
        mv /tmp/ubuntu.list /etc/apt/sources.list; \
    fi; \
    apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libc6-dev \
    binutils \
    valgrind \
    strace \
    coreutils \
    && rm -rf /var/lib/apt/lists/*

# 创建非 root 评测用户，降低沙箱逃逸风险
RUN useradd -m -u 1000 -s /bin/bash runner && \
    mkdir -p /work && \
    chown -R runner:runner /work

USER runner
WORKDIR /work

CMD ["sleep", "infinity"]
