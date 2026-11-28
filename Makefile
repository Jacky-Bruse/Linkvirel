BINARY=target/debug/Linkvirel
.PHONY: all build release fmt lint test check smoke clean
all: release
build:
	cargo build --locked
release:
	bash scripts/build.sh $(TARGET)
fmt:
	cargo fmt --all -- --check
lint:
	cargo clippy --all-targets --all-features -- -D warnings
test:
	cargo test --all-targets --locked
check: fmt lint test
smoke: build
	python3 scripts/smoke.py --binary $(BINARY) --redis-server "$${REDIS_SERVER:-redis-server}"
clean:
	cargo clean
