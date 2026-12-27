# syntax=docker/dockerfile:1
#
# Runtime image for the prebuilt Nuitka onefile executable.
# Build the binary first (compiles on all CPU cores):
#   task build          # -> dist/garmin-mcp
# Then build this image:
#   docker compose build   # or: docker build -t garmin-mcp .
#
# The binary is compiled on Ubuntu 20.04; Debian 13 has a newer glibc and can
# run it. Nuitka bundles Python and the Python dependencies, but the onefile
# executable is not fully static, so a compatible Linux runtime is still needed.

FROM debian:13-slim

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LANGUAGE=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TZ=UTC \
    HOME=/home/garmin \
    GARMIN_MCP_DATA_DIR=/data

# curl is used by the Compose healthcheck; ca-certificates for HTTPS; tzdata for
# GARMIN_TZ; libsqlite3-0 for Python's sqlite3 extension if loaded at runtime.
RUN apt-get update --quiet --quiet && \
    apt-get install --quiet --quiet --yes \
    --no-install-recommends --no-install-suggests \
    ca-certificates curl libsqlite3-0 tzdata && \
    apt-get --quiet --quiet clean && \
    rm --recursive --force /var/lib/apt/lists/* /tmp/* /var/tmp/*

# The prebuilt Nuitka binary (task build -> dist/garmin-mcp).
COPY dist/garmin-mcp /usr/local/bin/garmin-mcp
RUN chmod 0755 /usr/local/bin/garmin-mcp

# Run as an unprivileged user. GARMINTOKENS (legacy single-user mode) defaults
# to ~/.garminconnect; multi-user mode uses GARMIN_MCP_DATA_DIR (/data).
# Mount volumes at these paths to persist credentials across container runs.
RUN useradd --uid 1000 --user-group --create-home --home-dir /home/garmin \
        --shell /usr/sbin/nologin garmin && \
    install --directory --owner=garmin --group=garmin --mode=0700 \
        /home/garmin/.garminconnect /data

USER garmin

# The binary defaults to stdio; set GARMIN_MCP_TRANSPORT=streamable-http to
# serve MCP over HTTP (docker-compose.yaml does this by default).
EXPOSE 8000

ENTRYPOINT ["/usr/local/bin/garmin-mcp"]
CMD ["serve"]
