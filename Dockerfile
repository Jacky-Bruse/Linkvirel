# Fully static musl build: the image contains no glibc, so it also runs on older Docker
# (e.g. Synology's 20.10.3) whose seccomp profile rejects glibc's clone3 thread creation.
FROM rust:1-alpine AS build
RUN apk add --no-cache musl-dev
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
# Compile dependencies against stub sources: this layer stays cached until Cargo.toml/Cargo.lock change.
RUN mkdir src && echo 'fn main() {}' > src/main.rs && touch src/lib.rs \
    && cargo build --release --locked && rm -rf src
COPY src ./src
COPY public ./public
# COPY keeps the original mtimes; touch so cargo rebuilds the real crate over the stubs.
# The release profile already strips symbols.
RUN touch src/main.rs src/lib.rs && cargo build --release --locked

# Only the binary: TLS roots are compiled in, and Docker injects /etc/resolv.conf and /etc/hosts.
FROM scratch
COPY --from=build /build/target/release/Linkvirel /usr/local/bin/Linkvirel
USER 10001:10001
EXPOSE 28765
# Configuration comes from LINKVIREL_* environment variables (Compose, Portainer or a NAS UI).
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["/usr/local/bin/Linkvirel", "--env", "--healthcheck"]
ENTRYPOINT ["/usr/local/bin/Linkvirel", "--env"]
