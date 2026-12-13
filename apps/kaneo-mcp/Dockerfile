FROM debian:bookworm-slim

# The binary is built with bun --compile against glibc, so the base is Debian rather than Alpine.
# The latest release is fetched at build time so a redeploy picks up the current kaneo-cli;
# KANEO_VERSION pins a tag when a release has to be held back.
ARG KANEO_VERSION=latest
ARG TARGETARCH

RUN set -eu \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && if [ "$KANEO_VERSION" = latest ]; then base=https://github.com/TakashiAihara/kaneo-cli/releases/latest/download; \
       else base=https://github.com/TakashiAihara/kaneo-cli/releases/download/$KANEO_VERSION; fi \
    && asset="kaneo_linux_${TARGETARCH:-arm64}.tar.gz" \
    && cd /tmp \
    && curl -fsSLO "$base/$asset" \
    && curl -fsSLO "$base/checksums.txt" \
    && grep " $asset\$" checksums.txt | sha256sum -c - \
    && tar -xzf "$asset" -C /usr/local/bin kaneo \
    && rm -f "$asset" checksums.txt \
    && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

USER nobody
EXPOSE 8080
CMD ["kaneo", "mcp", "serve", "--host", "0.0.0.0", "--port", "8080"]
