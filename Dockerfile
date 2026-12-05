FROM rust:1-bookworm AS build
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
# Compile dependencies against stub sources: this layer stays cached until Cargo.toml/Cargo.lock change.
RUN mkdir src && echo 'fn main() {}' > src/main.rs && touch src/lib.rs \
    && cargo build --release --locked && rm -rf src
COPY src ./src
COPY public ./public
# COPY keeps the original mtimes; touch so cargo rebuilds the real crate over the stubs.
RUN touch src/main.rs src/lib.rs && cargo build --release --locked && strip target/release/Linkvirel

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
# Configuration comes from LINKVIREL_* environment variables (Compose, Portainer or a NAS UI).
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["/usr/local/bin/Linkvirel", "--env", "--healthcheck"]
ENTRYPOINT ["/usr/local/bin/Linkvirel", "--env"]
