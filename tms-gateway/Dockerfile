FROM rust:1.88-bookworm AS builder

WORKDIR /app

COPY Cargo.toml Cargo.lock ./
RUN mkdir -p src && printf 'fn main() {}\n' > src/main.rs
RUN cargo build --release --locked && rm -rf src target/release/deps/tms_gateway*

COPY src ./src
RUN cargo build --release --locked

FROM debian:bookworm-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home appuser \
    && mkdir -p /var/lib/tms-gateway \
    && chown -R appuser:appuser /var/lib/tms-gateway

WORKDIR /app

COPY --from=builder /app/target/release/tms-gateway /usr/local/bin/tms-gateway

USER appuser

EXPOSE 8080

ENTRYPOINT ["/usr/local/bin/tms-gateway"]
