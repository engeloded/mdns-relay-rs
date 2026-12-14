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
NAME = b"\x05relay\x05local\x00"
QUESTION = NAME + b"\x00\x01\x00\x01"
QUERY = bytes.fromhex("000000000001000000000000") + QUESTION
LEGACY_ID = b"\xab\xcd"
ADDRESS = socket.inet_aton("192.0.2.6")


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
        run(*prefix, "ip", "link", "set", iface, "addrgenmode", "none")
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
        sender.bind(("", PORT))
        if family == socket.AF_INET:
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton("192.0.2.2"))
            sender.sendto(QUERY, ("224.0.0.251", PORT))
        else:
            ingress = socket.if_nametoindex("peer0")
            sender.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, ingress)
            sender.sendto(QUERY, ("ff02::fb", PORT, 0, ingress))


def discovery_socket(family, iface, address, port):
    sock = socket.socket(family, socket.SOCK_DGRAM)
    sock.bind(("", port))
    sock.settimeout(3)
    if family == socket.AF_INET:
        group = "224.0.0.251"
        address = socket.inet_aton(address)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, address)
        if port == PORT:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(group) + address)
        return sock, (group, PORT)
    group = "ff02::fb"
    index = socket.if_nametoindex(iface)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, index)
    if port == PORT:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP,
                        socket.inet_pton(family, group) + struct.pack("@I", index))
    return sock, (group, PORT, 0, index)


def answer(query, legacy):
    question = query[12:] if legacy else b""
    header = struct.pack("!HHHHH", 0x8400, int(legacy), 1, 0, 0)
    record = NAME + struct.pack("!HHIH", 1, 1 if legacy else 0x8001, 10, 4) + ADDRESS
    return query[:2] + header + question + record


def respond(family):
    responder, group = discovery_socket(family, "peer1", "192.0.2.6", PORT)
    with responder:
        print("ready", flush=True)
        for _ in range(3):
            query, source = responder.recvfrom(4096)
            legacy = source[1] != PORT
            unicast_requested = bool(query[-2] & 0x80)
            response = answer(query, legacy)
            if legacy or unicast_requested:
                responder.sendto(response, source)
            else:
                responder.sendto(response, group)
            print("unicast reply sent" if legacy or unicast_requested else "multicast reply sent", flush=True)


def check_client(sock, expected, relay_address):
    while True:
        packet, remote = sock.recvfrom(4096)
        if not (packet[2] & 0x80):
            continue
        if packet != expected or remote[:2] != (relay_address, PORT):
            raise AssertionError(f"unexpected DNS answer from {remote!r}")
        return


def discover(family):
    # Two simultaneous one-shot queries deliberately use identical DNS IDs.
    legacy_query = LEGACY_ID + QUERY[2:]
    first, group = discovery_socket(family, "peer0", "192.0.2.2", 0)
    second, _ = discovery_socket(family, "peer0", "192.0.2.2", 0)
    relay_address = "192.0.2.1" if family == socket.AF_INET else "fe80::1"
    with first, second:
        for client in (first, second):
            client.sendto(legacy_query, group)
        for client in (first, second):
            check_client(client, answer(legacy_query, legacy=True), relay_address)

    ongoing, group = discovery_socket(family, "peer0", "192.0.2.2", PORT)
    with ongoing:
        qu_query = QUERY[:-2] + b"\x80\x01"
        ongoing.sendto(qu_query, group)
        check_client(ongoing, answer(QUERY, legacy=False), relay_address)
    print(f"{family.name} query/reply round trips verified")


def verify_discovery(source, destination, family):
    def command(namespace, action):
        return ("nsenter", "-t", str(namespace), "-n", sys.executable, __file__, action, family.name)

    with child(*command(destination, "respond"), stdout=subprocess.PIPE, text=True) as responder:
        if not select.select([responder.stdout], [], [], 3)[0] or responder.stdout.readline().strip() != "ready":
            raise RuntimeError(f"{family.name} responder failed to start")
        client = subprocess.run(command(source, "discover"))
        if client.returncode:
            responder.terminate()
        log = responder.communicate(timeout=4)[0].strip()
        if client.returncode or responder.returncode:
            raise RuntimeError(f"{family.name} discovery failed. Responder output: {log}")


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
        config.write_text(
            '[[interface]]\nsrc = "relay0"\ndst = "relay1"\nstack = "dual"\n'
            '[[interface]]\nsrc = "relay1"\ndst = "relay0"\nstack = "dual"\n'
        )
        with child(binary, "--config", str(config), stdout=log, stderr=log) as relay:
            try:
                verify_family(relay, source.pid, destination.pid, socket.AF_INET)
                verify_family(relay, source.pid, destination.pid, socket.AF_INET6)
                verify_discovery(source.pid, destination.pid, socket.AF_INET)
                verify_discovery(source.pid, destination.pid, socket.AF_INET6)
            except Exception:
                log.seek(0)
                sys.stderr.buffer.write(log.read())
                raise


if __name__ == "__main__":
    if len(sys.argv) == 2:
        main(sys.argv[1])
    else:
        actions = {"send": send, "receive": receive, "respond": respond, "discover": discover}
        actions[sys.argv[1]](socket.AddressFamily[sys.argv[2]])
