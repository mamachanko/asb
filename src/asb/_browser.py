"""Launch a private handoff file in an isolated browser helper process."""

import subprocess
import sys
import webbrowser


def open_handoff(uri: str) -> bool:
    browser = webbrowser.get()
    if not isinstance(browser, webbrowser.BackgroundBrowser):
        return browser.open(uri)

    # BackgroundBrowser polls immediately after spawning, before even a failed
    # launcher usually exits. Give it a moment without waiting for a tab to close.
    args = [arg.replace("%s", uri) for arg in browser.args]
    process = subprocess.Popen([browser.name, *args], start_new_session=True)
    try:
        return process.wait(timeout=0.25) == 0
    except subprocess.TimeoutExpired:
        return True


if __name__ == "__main__":
    sys.exit(not open_handoff(sys.argv[1]))
