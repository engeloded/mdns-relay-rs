FROM docker.io/library/alpine:3.25

ARG VERSION
ARG REVISION
ARG BIN_NAME

LABEL org.opencontainers.image.title="mDNS Relay" \
      org.opencontainers.image.description="Relay mDNS multicast between Linux network interfaces" \
      org.opencontainers.image.source="https://github.com/engeloded/mdns-relay-rs" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.licenses="MIT"

COPY dist/${BIN_NAME} /usr/local/bin/mdns-relay
ENTRYPOINT ["/usr/local/bin/mdns-relay"]
