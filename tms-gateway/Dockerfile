FROM rust:1.83-bookworm AS builder

WORKDIR /app

COPY Cargo.toml Cargo.lock* ./
RUN mkdir -p src && printf 'fn main() {}\n' > src/main.rs
RUN cargo build --release && rm -rf src target/release/deps/tms_gateway*

COPY src ./src
RUN cargo build --release --locked || cargo build --release

FROM debian:bookworm-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home appuser

WORKDIR /app

COPY --from=builder /app/target/release/tms-gateway /usr/local/bin/tms-gateway

USER appuser

EXPOSE 8080

ENTRYPOINT ["/usr/local/bin/tms-gateway"]
