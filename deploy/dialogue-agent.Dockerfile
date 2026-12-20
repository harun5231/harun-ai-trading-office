# Restore the proven Mini runtime; retain its CLI, user and volume contract.
FROM ghcr.io/harun5231/harun-neurobro-agent@sha256:83e5d17b04bfe2b577d9e401859a5e1221eeb564f7e5d776391b757909fa4626
ARG REVISION
ARG CONTRACT_SHA=5b357b14933e0a829058525e620f6cefcc6cde9bbaa0c9a754a976be7c9c8e21
LABEL org.opencontainers.image.revision="${REVISION}" \
      io.harun.agent.contract.sha256="${CONTRACT_SHA}"
ENV HARUN_SOURCE_COMMIT="${REVISION}"
COPY --chmod=0444 deploy/.mini-dialogue-runtime/agent/ /app/agent/
COPY --chmod=0444 deploy/neurobro-dialogue.contract.json /app/contracts/neurobro-dialogue.contract.json
