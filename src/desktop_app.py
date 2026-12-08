#!/usr/bin/env python3
"""Native desktop window for the Paper Agent dashboard (macOS).

Shows the Netflix-style dashboard in its OWN window using Apple's WebKit (WKWebView
via pywebview) — no Chrome, no browser tab. Starts the local stdlib dashboard server
automatically if it isn't already running. Packaged as PaperAgent.app so it is
double-clickable and lives in the Dock / Launchpad / Spotlight.

The dashboard server itself stays pure stdlib; only this window shell uses pywebview
(installed in the dedicated .venv-ui). Everything is localhost-only.
"""
import os
import socket
import subprocess
import sys
import time
import webbrowser

import webview

PORT = 8787
SELF_DIR = os.path.dirname(os.path.abspath(__file__))
SERVE = os.path.join(SELF_DIR, "serve_dashboard.py")
URL = f"http://127.0.0.1:{PORT}"
LOG = os.path.join(SELF_DIR, "menubar_dashboard.log")

# Optionally open paper links in a SPECIFIC browser (by macOS bundle id), leaving the
# system default untouched — e.g. set PAPER_BROWSER_BUNDLE=com.brave.Browser to send
# papers to Brave while everything else stays on your default browser. Empty = system
# default. (Chrome = com.google.Chrome, Firefox = org.mozilla.firefox.) macOS only.
PAPER_BROWSER_BUNDLE = os.environ.get("PAPER_BROWSER_BUNDLE", "")


def _port_open(timeout=0.4):
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=timeout):
            return True
    except OSError:
        return False


def _ensure_server():
    """Start serve_dashboard.py (stdlib) if nothing is listening yet."""
    if _port_open():
        return True
    try:
        logf = open(LOG, "a")
        subprocess.Popen(
            [sys.executable, SERVE, "--no-open", "--port", str(PORT)],
            cwd=SELF_DIR, stdout=logf, stderr=logf, start_new_session=True)
    except Exception:  # noqa - the window will show a connection error if this fails
        return False
    for _ in range(50):                       # wait up to ~10s for it to bind
        if _port_open():
            return True
        time.sleep(0.2)
    return False


def _open_url(url, bundle=None):
    """Open http(s) paper links in a chosen browser via macOS `open -b <bundle>`, and hand
    obsidian:// — and anything else — to the system default handler so a note opens in Obsidian.

    `bundle` is the per-call choice from the dashboard's settings (gear menu): a bundle id uses
    that browser; the literal "system" forces the OS default (no -b); None/"" falls back to the
    PAPER_BROWSER_BUNDLE env default. Falls back to the default browser if the chosen browser or
    `open` isn't available (e.g. non-macOS)."""
    if not url:
        return
    b = bundle if (bundle not in (None, "")) else PAPER_BROWSER_BUNDLE
    if sys.platform == "darwin":
        try:
            if url.startswith(("http://", "https://")) and b and b != "system":
                subprocess.run(["open", "-b", b, url], check=True)
            else:
                subprocess.run(["open", url], check=True)   # obsidian:// + system default
            return
        except Exception:  # noqa - fall through to the cross-platform default
            pass
    webbrowser.open(url)


class Api:
    """JS bridge: the page calls window.pywebview.api.open_external(url) so paper links
    and review notes open from the user's shell (WKWebView blocks window.open)."""

    def open_external(self, url, bundle=None):
        if url and url.startswith(("http://", "https://", "obsidian://", "file://")):
            _open_url(url, bundle)
        return True


def main():
    _ensure_server()
    webview.create_window(
        "Paper Agent", URL, js_api=Api(),
        width=1320, height=920, min_size=(900, 640))
    webview.start()                           # blocks on the main thread until closed


if __name__ == "__main__":
    main()
