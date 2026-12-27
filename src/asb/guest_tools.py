import shlex
from importlib.resources import files

ReleaseAsset = tuple[str, str, str, tuple[str, str], tuple[str, str]]
CODING_TOOLS: dict[str, ReleaseAsset] = {
    "claude": (
        "2.1.352",
        "https://downloads.claude.ai/claude-code-releases/2.1.352/linux-{arch}/claude",
        "claude",
        ("x64", "arm64"),
        (
            "8bc94a846d365351c589c3e249b3c15de0f4fa7b17e32b903ad137d9cfdfa2fa",
            "c8cb45c2b0d99c8ff8c8d5c82bee3164a367da500de74635afb656278edf8588",
        ),
    ),
    "t3": (
        "0.1.18",
        "pingdotgg/t3code/releases/download/v0.1.18/t3-0.1.18-linux-{arch}.tar.gz",
        "t3",
        ("x64", "arm64"),
        (
            "f0e117ca1fd9319a6161db432f99db7f51ef26d59e1efdb5dd3001eab97f75b2",
            "2ca70437fa3e5ab01db0c9f97a8d4a8e9cd5f774815522816536f1ba6ed09bb5",
        ),
    ),
}


def furnishing_resource(name: str) -> str:
    return files("asb").joinpath("furnishing", name).read_text(encoding="utf-8")


def tool_install_script(assets: dict[str, ReleaseAsset]) -> str:
    lines = [furnishing_resource("install-tools.sh"), 'case "$(uname -m)" in']
    for index, machine in enumerate(("x86_64", "aarch64")):
        lines.append(f"{machine})")
        for tool, (version, template, entrypoint, arches, digests) in assets.items():
            url = template.format(arch=arches[index])
            if not url.startswith("https://"):
                url = "https://github.com/" + url
            lines.append(
                shlex.join(
                    ["install_tool", tool, version, url, digests[index], entrypoint]
                )
            )
        lines.append(";;")
    lines.extend(['*) echo "Unsupported guest architecture." >&2; exit 1 ;;', "esac"])
    return "\n".join(lines)


def coding_tool_checks() -> tuple[tuple[str, str], ...]:
    claude = CODING_TOOLS["claude"][0]
    t3 = CODING_TOOLS["t3"][0]
    return (
        (
            "Claude Code",
            'version=$(claude --version) && test "$version" = '
            f"'{claude} (Claude Code)'",
        ),
        (
            "T3 Code",
            f"version=$(NO_COLOR=1 t3 --version) && test \"$version\" = 't3 v{t3}'",
        ),
    )
