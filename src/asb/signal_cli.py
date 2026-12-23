"""Signal QR presentation for an interactive terminal."""

import qrcode
import typer

from asb.machine import MachineError
from asb.terminal_ui import output_size


def show_qr(device_name: str, uri: str) -> None:
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L)
    code.add_data(uri)
    rows = code.get_matrix()
    if len(rows) > output_size().columns:
        raise MachineError("Widen the terminal to show the Signal QR code.")
    typer.echo(f"Device: {device_name}")
    typer.echo(
        "Use the bot phone. This device can send and receive messages as the bot."
    )
    typer.echo("Signal → Settings → Linked devices → Link a new device.")
    rows.append([False] * len(rows))
    for top, bottom in zip(rows[::2], rows[1::2], strict=True):
        cells = "".join(" ▀▄█"[a + 2 * b] for a, b in zip(top, bottom, strict=True))
        typer.echo(f"\x1b[30;107m{cells}\x1b[0m", color=True)
    typer.echo("Waiting for approval. Ctrl+C cancels.")
