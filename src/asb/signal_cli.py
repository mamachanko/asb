"""Present a Signal QR in a local browser or interactive terminal."""

from contextlib import ExitStack, contextmanager, suppress

import qrcode
import typer

from asb.machine import MachineError
from asb.signal_browser import signal_page
from asb.signal_link import SignalDeviceLimit, link_signal
from asb.terminal_ui import output_size


@contextmanager
def qr_presentation(name: str):
    with ExitStack() as stack:
        refresh = None
        first = True

        def present(device: str, uri: str) -> None:
            nonlocal first, refresh
            if first:
                first = False
                with suppress(OSError):
                    refresh = stack.enter_context(signal_page(name, device, uri))
                if refresh:
                    typer.echo(f"Device: {device}")
                    typer.echo(
                        "Scan the QR in your browser. Waiting for approval. "
                        "Ctrl+C cancels."
                    )
                    return
                stack.close()
                typer.echo("Could not open the browser. Scan the QR below.")
            if refresh:
                refresh(uri)
                typer.echo("QR refreshed in your browser.")
            else:
                show_qr(device, uri)

        yield present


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


def link_interactively(record, session, show_qr):
    while True:
        try:
            return link_signal(record, session, show_qr)
        except SignalDeviceLimit as error:
            if not show_qr:
                raise
            typer.echo(str(error))
            if not typer.confirm("Retry Signal linking?", default=False):
                raise MachineError("Signal was not linked.") from None
