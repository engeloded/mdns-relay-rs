"""Verify forwarding across two veth links in a disposable network namespace."""

import contextlib
import os
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PORT = 5353
QUERY = bytes.fromhex("000000000001000000000000") + b"\x05relay\x05local\x00\x00\x01\x00\x01"


def run(*command):
    subprocess.run(command, check=True)


@contextlib.contextmanager
def child(*command, **kwargs):
    with subprocess.Popen(command, **kwargs) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def setup_link(number, endpoint):
    relay, peer = f"relay{number}", f"peer{number}"
    deadline = time.monotonic() + 3
    while os.readlink(f"/proc/{endpoint}/ns/net") == os.readlink("/proc/self/ns/net"):
        if time.monotonic() >= deadline:
            raise TimeoutError("endpoint namespace was not created")
        time.sleep(0.01)

    run("ip", "link", "add", relay, "type", "veth", "peer", "name", peer)
    run("ip", "link", "set", peer, "netns", str(endpoint))
    for iface, host, prefix in ((relay, 1, ()), (peer, 2, ("nsenter", "-t", str(endpoint), "-n"))):
        run(*prefix, "ip", "link", "set", iface, "up")
        run(*prefix, "ip", "addr", "add", f"192.0.2.{number * 4 + host}/30", "dev", iface)
        run(*prefix, "ip", "-6", "addr", "add", f"fe80::{number * 4 + host}/64", "dev", iface, "nodad")


def receive(family):
    with socket.socket(family, socket.SOCK_DGRAM) as receiver:
        receiver.bind(("", PORT))
        receiver.settimeout(5)
        if family == socket.AF_INET:
            receiver.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                socket.inet_aton("224.0.0.251") + socket.inet_aton("192.0.2.6"))
        else:
            receiver.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP,
                                socket.inet_pton(family, "ff02::fb")
                                + struct.pack("@I", socket.if_nametoindex("peer1")))
        print("ready", flush=True)
        payload, source = receiver.recvfrom(4096)
        expected_source = "192.0.2.5" if family == socket.AF_INET else "fe80::5"
        if payload != QUERY or source[0] != expected_source:
            raise AssertionError(f"unexpected datagram from {source!r}")
        print(f"{family.name} forwarding verified", flush=True)


def send(family):
    with socket.socket(family, socket.SOCK_DGRAM) as sender:
        if family == socket.AF_INET:
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton("192.0.2.2"))
            sender.sendto(QUERY, ("224.0.0.251", PORT))
        else:
            ingress = socket.if_nametoindex("peer0")
            sender.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, ingress)
            sender.sendto(QUERY, ("ff02::fb", PORT, 0, ingress))


def verify_family(relay, source, destination, family):
    def command(namespace, action):
        return ("nsenter", "-t", str(namespace), "-n", sys.executable, __file__, action, family.name)

    with child(*command(destination, "receive"), stdout=subprocess.PIPE, text=True) as receiver:
        if not select.select([receiver.stdout], [], [], 3)[0] or receiver.stdout.readline().strip() != "ready":
            raise RuntimeError(f"{family.name} receiver failed to start")
        for _ in range(8):
            if relay.poll() is not None:
                raise RuntimeError(f"relay exited with status {relay.returncode}")
            run(*command(source, "send"))
            if select.select([receiver.stdout], [], [], 0.5)[0]:
                result = receiver.stdout.readline().strip()
                if not result or receiver.wait(timeout=2) != 0:
                    raise RuntimeError(f"{family.name} receive failed")
                print(result)
                return
        raise TimeoutError(f"no relayed {family.name} datagram received")


def main(binary):
    if os.readlink("/proc/self/ns/net") == os.readlink("/proc/1/ns/net"):
        raise SystemExit("Run this test with unshare --net")
    with child("unshare", "--net", "sleep", "60") as source, \
         child("unshare", "--net", "sleep", "60") as destination, \
         tempfile.TemporaryDirectory() as directory, tempfile.TemporaryFile() as log:
        setup_link(0, source.pid)
        setup_link(1, destination.pid)
        config = Path(directory) / "relay.toml"
        config.write_text('[[interface]]\nsrc = "relay0"\ndst = "relay1"\nstack = "dual"\n')
        with child(binary, "--config", str(config), stdout=log, stderr=log) as relay:
            try:
                verify_family(relay, source.pid, destination.pid, socket.AF_INET)
                verify_family(relay, source.pid, destination.pid, socket.AF_INET6)
            except Exception:
                log.seek(0)
                sys.stderr.buffer.write(log.read())
                raise


if __name__ == "__main__":
    if len(sys.argv) == 2:
        main(sys.argv[1])
    elif sys.argv[1] == "send":
        send(socket.AddressFamily[sys.argv[2]])
    else:
        receive(socket.AddressFamily[sys.argv[2]])
