.DEFAULT_GOAL := help

CARGO ?= cargo
BUILDAH ?= buildah --storage-driver vfs
IMAGE ?= docker.io/engeloded/mdns-relay
TARGET ?= x86_64-unknown-linux-musl
TARGETS := x86_64-unknown-linux-musl aarch64-unknown-linux-musl armv7-unknown-linux-musleabihf i686-unknown-linux-musl
VERSION := $(shell sed -n 's/^version = "\([^"]*\)"/\1/p' Cargo.toml)
BINARY := mdns-relay-$(VERSION)-$(TARGET)

platform_x86_64-unknown-linux-musl := linux/amd64
platform_aarch64-unknown-linux-musl := linux/arm64
platform_armv7-unknown-linux-musleabihf := linux/arm/v7
platform_i686-unknown-linux-musl := linux/386
PLATFORM := $(platform_$(TARGET))

.PHONY: help build test lint verify dist dist-all install docker docker-all push-all push-manifest release show-targets

help: ## List available targets
	@awk 'BEGIN { FS = ":.*## " } /^[a-z-]+:.*## / { printf "%-15s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

show-targets: ## List supported release targets
	@printf '%s\n' $(TARGETS)

build: ## Build a static Linux binary with cargo-zigbuild
	@test -n "$(PLATFORM)" || { echo "Unsupported target: $(TARGET)" >&2; exit 1; }
	$(CARGO) zigbuild --locked --release --target $(TARGET)

test: ## Run host tests
	$(CARGO) test --locked

lint: ## Run Clippy on all targets in the host crate
	$(CARGO) clippy --locked --all-targets -- -D warnings

verify: test lint ## Run tests and lint before packaging

dist: build ## Stage one release binary
	install -D -m 0755 target/$(TARGET)/release/mdns-relay dist/$(BINARY)

dist-all: ## Stage all release binaries and their checksums
	@set -e; for target in $(TARGETS); do $(MAKE) dist TARGET=$$target; done
	cd dist && sha256sum $(foreach target,$(TARGETS),mdns-relay-$(VERSION)-$(target)) > SHA256SUMS

install: build ## Install the binary and systemd unit without overwriting config
	install -D -m 0755 target/$(TARGET)/release/mdns-relay "$(DESTDIR)/usr/local/bin/mdns-relay"
	install -D -m 0644 systemd/mdns-relay.service "$(DESTDIR)/etc/systemd/system/mdns-relay.service"
	test -e "$(DESTDIR)/etc/mdns-relay.toml" || install -D -m 0644 etc/mdns-relay.toml "$(DESTDIR)/etc/mdns-relay.toml"

docker: ## Package a staged binary as a local container image
	@test -n "$(PLATFORM)" || { echo "Unsupported target: $(TARGET)" >&2; exit 1; }
	$(BUILDAH) bud --pull=always --platform $(PLATFORM) \
		--build-arg VERSION=$(VERSION) --build-arg BIN_NAME=$(BINARY) \
		--build-arg REVISION="$$(git rev-parse HEAD)" \
		--tag "$(IMAGE):$(VERSION)-$(TARGET)" .

docker-all: ## Package all four staged binaries as local images
	@set -e; for target in $(TARGETS); do $(MAKE) docker TARGET=$$target; done

push-all: ## Push versioned and latest per-architecture tags
	@set -e; for target in $(TARGETS); do \
		image="$(IMAGE):$(VERSION)-$$target"; \
		$(BUILDAH) push "$$image" "docker://$$image"; \
		$(BUILDAH) push "$$image" "docker://$(IMAGE):latest-$$target"; \
	done

push-manifest: ## Push versioned and latest multi-architecture tags
	@set -e; \
	manifest="localhost/mdns-relay-release:$(VERSION)"; \
	if $(BUILDAH) manifest exists "$$manifest"; then $(BUILDAH) manifest rm "$$manifest"; fi; \
	$(BUILDAH) manifest create "$$manifest"; \
	for target in $(TARGETS); do \
		case "$$target" in \
			x86_64*) arch=amd64; set -- ;; \
			aarch64*) arch=arm64; set -- ;; \
			armv7*) arch=arm; set -- --variant v7 ;; \
			i686*) arch=386; set -- ;; \
		esac; \
		$(BUILDAH) manifest add --arch "$$arch" "$$@" "$$manifest" "$(IMAGE):$(VERSION)-$$target"; \
	done; \
	$(BUILDAH) manifest push --all "$$manifest" "docker://$(IMAGE):$(VERSION)"; \
	$(BUILDAH) manifest push --all "$$manifest" "docker://$(IMAGE):latest"

release: verify ## Build release artifacts and local images
	$(MAKE) dist-all
	$(MAKE) docker-all
