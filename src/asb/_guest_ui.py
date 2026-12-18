"""Bridge one Control UI connection between guest loopback and exec stdio."""

import os
import select
import socket
import sys


def relay(port: int) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as gateway:
        gateway.settimeout(None)
        while True:
            readable, _, _ = select.select([sys.stdin, gateway], [], [])
            if sys.stdin in readable:
                try:
                    data = os.read(sys.stdin.fileno(), 65536)
                except ConnectionResetError:
                    return
                if not data:
                    return
                gateway.sendall(data)
            if gateway in readable:
                data = gateway.recv(65536)
                if not data:
                    return
                # A browser can abort an in-flight response when it closes a
                # tab. Avoid a second buffered flush at interpreter shutdown.
                try:
                    while data:
                        data = data[os.write(sys.stdout.fileno(), data) :]
                except (BrokenPipeError, ConnectionResetError):
                    return


if __name__ == "__main__":
    relay(int(sys.argv[1]))
