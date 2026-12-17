FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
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
