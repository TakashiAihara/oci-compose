FROM debian:bookworm-slim

# The binary is built with bun --compile against glibc, so the base is Debian rather than Alpine.
# KANEO_VERSION=latest takes the newest release when this layer is built; a redeploy that
# reuses the build cache keeps the binary it had, so take a new release with a no-cache
# rebuild or by setting KANEO_VERSION to its tag.
ARG KANEO_VERSION=latest

RUN set -eu \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && if [ "$KANEO_VERSION" = latest ]; then base=https://github.com/TakashiAihara/kaneo-cli/releases/latest/download; \
       else base=https://github.com/TakashiAihara/kaneo-cli/releases/download/$KANEO_VERSION; fi \
    && asset="kaneo_linux_$(dpkg --print-architecture).tar.gz" \
    && cd /tmp \
    && curl -fsSLO "$base/$asset" \
    && curl -fsSLO "$base/checksums.txt" \
    && grep " $asset\$" checksums.txt | sha256sum -c - \
    && tar -xzf "$asset" kaneo \
    && install -m 0755 kaneo /usr/local/bin/kaneo \
    && rm -f kaneo \
    && rm -f "$asset" checksums.txt \
    && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

USER nobody
EXPOSE 8080
CMD ["kaneo", "mcp", "serve", "--host", "0.0.0.0", "--port", "8080"]
