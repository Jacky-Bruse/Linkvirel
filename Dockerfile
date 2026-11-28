FROM rust:1-bookworm AS build
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY src ./src
COPY public ./public
RUN cargo build --release --locked && strip target/release/Linkvirel

FROM debian:bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 linkvirel \
    && useradd --uid 10001 --gid linkvirel --no-create-home --shell /usr/sbin/nologin linkvirel
WORKDIR /app
COPY --from=build /build/target/release/Linkvirel /usr/local/bin/Linkvirel
USER 10001:10001
EXPOSE 28765
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["/usr/local/bin/Linkvirel", "--env-file", "/app/.env", "--healthcheck"]
ENTRYPOINT ["/usr/local/bin/Linkvirel", "--env-file", "/app/.env"]
