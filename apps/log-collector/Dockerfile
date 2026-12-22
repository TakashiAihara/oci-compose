FROM timberio/vector:0.64.0-alpine AS vector
COPY vector.yaml row.schema /etc/vector/
CMD ["--config", "/etc/vector/vector.yaml", "--dangerously-allow-env-var-interpolation"]

FROM oven/bun:1.5.0-slim AS compact
ARG TARGETARCH
ADD https://github.com/duckdb/duckdb/releases/download/v2.0.1/duckdb-cli-linux-${TARGETARCH}.tar.gz /tmp/duckdb.tar.gz
RUN tar -xzf /tmp/duckdb.tar.gz -C /usr/local/bin \
    && rm /tmp/duckdb.tar.gz \
    && duckdb -c "INSTALL httpfs"
COPY compact.ts /app/compact.ts
CMD ["bun", "/app/compact.ts"]
