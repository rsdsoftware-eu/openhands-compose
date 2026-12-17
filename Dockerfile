# Pin the current base image and Canvas release for reproducible builds.
FROM sbx/openhands-canvas:latest@sha256:7fecfdd09b3e5729553b19411c5aaa16765d9d5231f803a64797b86692bef191
USER root
RUN npm install --global --omit=dev --no-audit --no-fund --loglevel=info @openhands/agent-canvas@1.54.0
USER agent
