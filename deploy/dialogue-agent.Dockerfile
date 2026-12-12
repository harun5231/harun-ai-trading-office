# Restore the proven Mini runtime; retain its CLI, user and volume contract.
FROM ghcr.io/harun5231/harun-neurobro-agent@sha256:83e5d17b04bfe2b577d9e401859a5e1221eeb564f7e5d776391b757909fa4626
ARG REVISION
ARG CONTRACT_SHA=34cb134a5f2785b01e7ce9ba48714c899c5f4547dcf7f96748fa802d3c0deaf9
LABEL org.opencontainers.image.revision="${REVISION}" \
      io.harun.agent.contract.sha256="${CONTRACT_SHA}"
ENV HARUN_SOURCE_COMMIT="${REVISION}"
COPY --chmod=0444 deploy/.mini-dialogue-runtime/agent/ /app/agent/
COPY --chmod=0444 deploy/neurobro-dialogue.contract.json /app/contracts/neurobro-dialogue.contract.json
