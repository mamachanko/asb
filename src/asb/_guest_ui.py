"""Bridge one Control UI connection between guest loopback and exec stdio."""

import select
import socket
import sys


def relay(port: int) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as gateway:
        gateway.settimeout(None)
        while True:
            readable, _, _ = select.select([sys.stdin, gateway], [], [])
            if sys.stdin in readable:
                data = sys.stdin.buffer.read1(65536)
                if not data:
                    return
                gateway.sendall(data)
            if gateway in readable:
                data = gateway.recv(65536)
                if not data:
                    return
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    relay(int(sys.argv[1]))
