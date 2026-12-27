# Reproducible multi-arch container image for memd (and optional memlib-client test stage).
# Default target builds `memd`:
#   docker build -f docker/Dockerfile -t memd:local .
# Client test target builds both `memd` and `memlib` (`example.main`):
#   docker build -f docker/Dockerfile --target memlib-client --build-context memlib=../memlib -t memlib-client:local .

FROM scratch AS memlib

FROM ubuntu:24.04 AS blood-sdk
ARG TARGETARCH
ARG BLOOD_VERSION=0.0.22

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates clang curl \
    && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    case "${TARGETARCH}" in \
      arm64|aarch64) \
        archive="blood-${BLOOD_VERSION}-linux-arm64.tar.gz"; \
        sha256="2a40114ff137097ea3910351f8859762712af567d5d4387ccf92ed15071da468"; \
        ;; \
      amd64|x86_64) \
        archive="blood-${BLOOD_VERSION}-linux-x86_64.tar.gz"; \
        sha256="f2189452575967f00d754e8a9c67dc6a915f9d8e8110b65514dcf52547e20b7b"; \
        ;; \
      *) \
        echo "Unsupported TARGETARCH=${TARGETARCH}" >&2; \
        exit 1; \
        ;; \
    esac; \
    curl --fail --location --retry 3 -o "/tmp/${archive}" \
      "https://github.com/anomalyco/blood/releases/download/v${BLOOD_VERSION}/${archive}"; \
    echo "${sha256}  /tmp/${archive}" | sha256sum --check; \
    mkdir -p /opt/blood-sdk; \
    tar -xzf "/tmp/${archive}" -C /opt/blood-sdk; \
    rm -f "/tmp/${archive}"

ENV PATH="/opt/blood-sdk:${PATH}"

FROM blood-sdk AS memd-build
WORKDIR /src/memd
COPY workspace.blood ./
COPY store ./store
COPY daemon ./daemon
RUN mkdir -p /out \
    && blood check \
    && blood test --engine vm \
    && blood build memd.main -o /out/memd

FROM blood-sdk AS memlib-build
WORKDIR /src/memlib
COPY --from=memlib . ./
RUN rm -rf .blood target \
    && mkdir -p /out \
    && blood check \
    && blood build example.main -o /out/memlib-example

FROM ubuntu:24.04 AS memlib-client
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates python3 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10002 memclient \
    && useradd --uid 10002 --gid 10002 --home-dir /home/memclient --create-home --shell /usr/sbin/nologin memclient \
    && chmod 0700 /home/memclient
COPY --from=memd-build /out/memd /usr/local/bin/memd
COPY --from=memlib-build /out/memlib-example /usr/local/bin/memlib-example
USER 10002:10002
WORKDIR /home/memclient
ENV HOME=/home/memclient

FROM ubuntu:24.04 AS memd
RUN groupadd --gid 10001 memd \
    && useradd --uid 10001 --gid 10001 --home-dir /var/lib/memd --create-home --shell /usr/sbin/nologin memd \
    && chmod 0700 /var/lib/memd
COPY --from=memd-build /out/memd /usr/local/bin/memd
USER 10001:10001
WORKDIR /var/lib/memd
ENV HOME=/var/lib/memd \
    MEMD_TEST_HOME=/var/lib/memd \
    XDG_RUNTIME_DIR=/var/lib/memd \
    BOTD_MEM_ACCESS_FILE=/var/lib/memd/access.json
EXPOSE 8787
ENTRYPOINT ["/usr/local/bin/memd"]
CMD ["serve", "--listen", "0.0.0.0:8787"]
