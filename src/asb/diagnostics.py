import platform
from dataclasses import dataclass
from importlib.metadata import version


@dataclass(frozen=True, slots=True)
class RuntimeInfo:
    """The stable fields reported by asb doctor."""

    asb: str
    python: str
    os: str
    arch: str


def probe_runtime() -> RuntimeInfo:
    """Collect runtime facts without changing the host."""
    return RuntimeInfo(
        asb=version("asb"),
        python=platform.python_version(),
        os=platform.system(),
        arch=platform.machine(),
    )
