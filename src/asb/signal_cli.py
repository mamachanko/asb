"""Present a Signal QR in a local browser or interactive terminal."""

import select
from contextlib import ExitStack, contextmanager, suppress
from threading import Event

import qrcode
import typer
from rich.console import Console
from rich.text import Text

from asb.machine import MachineError
from asb.signal_browser import signal_page
from asb.signal_link import SignalDeviceLimit, link_signal
from asb.terminal_ui import draw_frame, interactive_screen, output_size, read_event
from asb.waiting import waiting


@contextmanager
def qr_presentation(name: str, stop):
    with ExitStack() as stack:
        refresh = None
        first = True
        pending = None
        requested = Event()

        def undisplayed():
            # A failed opener may still have fetched the page before exiting.
            return pending is not None and not requested.is_set()

        def on_idle():
            nonlocal pending
            if pending is None:
                return
            fd, device, rows = pending
            if select.select([fd], [], [], 0)[0] and read_event(fd) == "cancel":
                raise KeyboardInterrupt
            if len(rows) <= output_size().columns:
                stack.close()
                pending = None
                show_qr(device, rows)

        def present(device: str, uri: str) -> None:
            nonlocal first, refresh, pending
            if first:
                if stop:
                    stop()
                first = False
                with suppress(OSError):
                    refresh = stack.enter_context(
                        signal_page(name, device, uri, requested)
                    )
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
                stack.close()
                pending = None
                code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L)
                code.add_data(uri)
                rows = code.get_matrix()
                size = output_size()
                if len(rows) <= size.columns:
                    show_qr(device, rows)
                    return
                fd = stack.enter_context(interactive_screen())
                pending = fd, device, rows
                draw_frame(
                    Console(),
                    [
                        Text(f"Resize to {len(rows)} columns for QR"),
                        Text("[Esc] Cancel"),
                    ],
                    size,
                )

        yield present, on_idle, undisplayed


def show_qr(device_name: str, rows: list[list[bool]]) -> None:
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


def link_interactively(record, session, interactive):
    while True:
        try:
            with (
                waiting("Checking the Signal device…") as stop,
                qr_presentation(record.name, stop) as (show_qr, on_idle, undisplayed),
            ):
                return link_signal(
                    record,
                    session,
                    show_qr if interactive else None,
                    on_idle,
                    undisplayed,
                )
        except SignalDeviceLimit as error:
            if not interactive:
                raise
            typer.echo(str(error))
            if not typer.confirm("Retry Signal linking?", default=False):
                raise MachineError("Signal was not linked.") from None
