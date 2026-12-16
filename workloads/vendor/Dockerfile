# Build with the project root as the build context.
FROM docker.io/library/ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
ARG ENGINE=baseline
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake ninja-build ca-certificates curl python3 git pkg-config gfortran libomp-dev util-linux && rm -rf /var/lib/apt/lists/*
WORKDIR /recipe
COPY workloads/inference/fetch.py workloads/inference/profile.json ./
RUN python3 fetch.py source /src
COPY workloads/vendor/build.py ./
RUN python3 build.py "$ENGINE" && /opt/oke/bin/llama-bench --help >/dev/null
