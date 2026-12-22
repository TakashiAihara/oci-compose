FROM timberio/vector:0.64.0-alpine AS vector
COPY vector.yaml row.schema /etc/vector/
CMD ["--config", "/etc/vector/vector.yaml", "--dangerously-allow-env-var-interpolation"]

FROM alpine:3.22 AS duckdb
ARG TARGETARCH
RUN case "$TARGETARCH" in \
      amd64) sum=b676268be4d39e4e41a904442c9796c9914e645cc085c7505f048f2c992b5eca ;; \
      arm64) sum=84e37891fcc45c887e30220f51a4914995cd8174139e87f8efd311ac83c956a7 ;; \
    esac \
    && wget -q -O /tmp/duckdb.tar.gz "https://github.com/duckdb/duckdb/releases/download/v2.0.1/duckdb-cli-linux-$TARGETARCH.tar.gz" \
    && echo "$sum  /tmp/duckdb.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/duckdb.tar.gz -C /usr/local/bin

FROM oven/bun:1.5.0-slim AS compact
COPY --from=duckdb /usr/local/bin/duckdb /usr/local/bin/duckdb
USER bun
RUN duckdb -c "INSTALL httpfs"
COPY compact.ts /app/compact.ts
CMD ["bun", "/app/compact.ts"]
