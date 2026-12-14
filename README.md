# mDNS Relay

mDNS Relay forwards multicast DNS traffic between selected interfaces on a Linux host. Use it to make services discoverable across VLANs, bridges, or other separate network segments. The relay forwards IPv4 and IPv6 mDNS traffic. Clients still need network access to the services they discover.

## Configuration

Copy [the sample configuration](etc/mdns-relay.toml) to `/etc/mdns-relay.toml` and replace the interface names. Run `ip -br addr` on the relay host to find them. Each entry forwards multicast in one direction. For discovery in both directions, add the reverse entry. One-shot queries can receive a unicast reply back through their original entry.

```toml
[[interface]]
src = "br-lan"
dst = "br-iot"
stack = "dual"

[[interface]]
src = "br-iot"
dst = "br-lan"
stack = "dual"
```

Set `stack` to `ipv4`, `ipv6`, or `dual` (the default). For IPv4, give each interface an IPv4 address. For IPv6, enable IPv6 and give each interface a link-local address. Only relay between segments where you intend to share service advertisements.

Place optional settings before the first `[[interface]]` entry. Common settings are `cache_size = 1000` for the duplicate cache, `loop_detection_ms = 200` for the duplicate window, `log_level = "debug"` for packet logs, and `log_format = "json"` for structured logs. Restart after changing interface pairs, socket settings, or logging.

## Run with Docker

The image contains the static relay binary. The container uses the Linux host's network namespace to reach its interfaces. Keep the configuration readable by UID 65534.

```sh
docker run -d --name mdns-relay --restart unless-stopped \
  --network host --user 65534:65534 --cap-drop ALL --cap-add NET_RAW \
  --security-opt no-new-privileges --read-only \
  --mount type=bind,src=/etc/mdns-relay.toml,dst=/etc/mdns-relay.toml,readonly \
  engeloded/mdns-relay:1.0.1
```

The image also works with [Docker Compose](docker-compose.yml). For [Swarm](docker-compose-swarm.yml), put the config on the node with the relay interfaces and label that node `mdns-relay=true` before deploying the stack.

## Run with systemd

Download the binary for your system and `SHA256SUMS` from [GitHub Releases](https://github.com/engeloded/mdns-relay-rs/releases). Verify the downloaded binary before installing. This example uses x86-64.

```sh
grep ' mdns-relay-1.0.1-x86_64-unknown-linux-musl$' SHA256SUMS | sha256sum --check
sudo install -m 0755 mdns-relay-1.0.1-x86_64-unknown-linux-musl /usr/local/bin/mdns-relay
```

Install the [systemd unit](systemd/mdns-relay.service) and start it after editing the config.

```sh
sudo install -m 0644 mdns-relay.service /etc/systemd/system/mdns-relay.service
sudo systemctl daemon-reload
sudo systemctl enable --now mdns-relay
journalctl -u mdns-relay -f
```

For a different configuration path, use `mdns-relay --config FILE`.

## Supported platforms

| Linux architecture | Binary suffix | Container platform |
| --- | --- | --- |
| x86-64 | `x86_64-unknown-linux-musl` | `linux/amd64` |
| ARM64 | `aarch64-unknown-linux-musl` | `linux/arm64` |
| ARMv7 hard-float | `armv7-unknown-linux-musleabihf` | `linux/arm/v7` |
| 32-bit x86 | `i686-unknown-linux-musl` | `linux/386` |

The versioned and `latest` Docker tags select the platform automatically. Architecture-specific tags use the format `<version>-<binary suffix>` or `latest-<binary suffix>`.

## Development

Run `cargo test --locked` for the Rust test suite. To verify packet forwarding and discovery round trips on Linux, build the binary and run the integration test in a disposable network namespace.

```sh
cargo build --locked
sudo unshare --net python3 tests/forwarding.py target/debug/mdns-relay
```

Release builds use Rust, Zig, `cargo-zigbuild`, and Buildah. Add the four Rust targets listed above, then run `make release` to test and stage the binaries, checksums, and local container images. Maintainers can publish the staged images with `make push-all` followed by `make push-manifest` after logging in to Docker Hub.

## License

[MIT](LICENSE)
