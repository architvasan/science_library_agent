#!/usr/bin/env python3
"""Menu-bar app for science_library_agent (macOS).

A 🔬 icon in the menu bar that lets you ask for papers without opening a terminal:

    🎲  Random — all categories        (fresh pull from arXiv + Europe PMC)
    🗂   Random — pick categories…      (checkable submenu of your subjects)
    🔎  By topic…                       (free-text live search)
    📄  Find by title…                  (typo-tolerant Crossref + arXiv lookup)
    ⭐  Recommend one to read            (jumps to the on-demand recommender)
    🖥   Open full dashboard

Every action just deep-links the local dashboard (serve_dashboard.py), which it
starts automatically if it isn't already running. Results render in the dashboard
page as a shelf. The dashboard itself stays pure-stdlib; THIS launcher is the only
piece that needs a UI dependency:

    pip3 install rumps        # (or: pip install -r requirements-ui.txt)
    python3 src/menubar_app.py        # 🔬 appears in the menu bar

Most users want the native desktop window instead (src/desktop_app.py, built into
PaperAgent.app via scripts/build_mac_app.py); this menu-bar app is an optional extra.

Nothing here binds to the network: the dashboard is 127.0.0.1-only and this app
only talks to it over localhost.
"""
import os
import socket
import subprocess
import sys
import time
import urllib.parse
import webbrowser

try:
    import rumps
except ImportError:  # pragma: no cover - friendly message instead of a traceback
    sys.stderr.write(
        "menubar_app needs the 'rumps' package (UI only; the daily job stays stdlib).\n"
        "Install it with:  pip3 install rumps\n")
    sys.exit(1)

PORT = 8787
SELF_DIR = os.path.dirname(os.path.abspath(__file__))
SERVE = os.path.join(SELF_DIR, "serve_dashboard.py")
BASE = f"http://127.0.0.1:{PORT}"
LOG = os.path.join(SELF_DIR, "menubar_dashboard.log")


def _port_open(host="127.0.0.1", port=PORT, timeout=0.4):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _subject_names():
    """Subject list for the category submenu, straight from the config (stdlib)."""
    try:
        sys.path.insert(0, SELF_DIR)
        import paperlib as P
        return sorted(P.load_subjects().keys())
    except Exception:  # noqa - don't let a config hiccup kill the menu
        return []


class PaperAgentApp(rumps.App):
    def __init__(self):
        super().__init__("Paper Agent", title="PaperAgent", quit_button="Quit")
        self._selected = set()        # categories ticked in the submenu
        self._server_proc = None

        cat_menu = rumps.MenuItem("🗂  Random — pick categories…")
        for name in _subject_names():
            cat_menu.add(rumps.MenuItem(name, callback=self._toggle_cat))
        cat_menu.add(rumps.separator)
        cat_menu.add(rumps.MenuItem("▶ Open random for ticked", callback=self._random_selected))
        cat_menu.add(rumps.MenuItem("✕ Clear ticks", callback=self._clear_cats))

        self.menu = [
            rumps.MenuItem("🎲  Random — all categories", callback=self._random_all),
            cat_menu,
            rumps.MenuItem("🔎  By topic…", callback=self._by_topic),
            rumps.MenuItem("📄  Find by title…", callback=self._by_title),
            None,
            rumps.MenuItem("⭐  Recommend one to read", callback=self._recommend),
            rumps.MenuItem("🖥  Open full dashboard", callback=self._dashboard),
            None,
        ]

    # -------------------------------------------------- server lifecycle
    def _ensure_server(self):
        if _port_open():
            return True
        try:
            logf = open(LOG, "a")
            self._server_proc = subprocess.Popen(
                [sys.executable, SERVE, "--no-open", "--port", str(PORT)],
                cwd=SELF_DIR, stdout=logf, stderr=logf,
                start_new_session=True)      # survives even if the menu app quits
        except Exception as e:               # noqa
            rumps.alert("Paper Agent", f"Couldn't start the dashboard:\n{e}")
            return False
        for _ in range(40):                  # wait up to ~8s for it to bind
            if _port_open():
                return True
            time.sleep(0.2)
        rumps.alert("Paper Agent", "The dashboard didn't come up.\nSee " + LOG)
        return False

    def _open(self, path):
        try:                                     # breadcrumb so we can confirm clicks fire
            with open(os.path.join(SELF_DIR, "menubar_clicks.log"), "a") as fh:
                fh.write(f"{time.strftime('%H:%M:%S')} click -> {path}\n")
        except Exception:  # noqa
            pass
        if self._ensure_server():
            webbrowser.open(BASE + path)

    # -------------------------------------------------- menu actions
    def _random_all(self, _):
        self._open("/?mode=random")

    def _toggle_cat(self, sender):
        sender.state = 0 if sender.state else 1
        (self._selected.discard if not sender.state else self._selected.add)(sender.title)

    def _random_selected(self, _):
        if not self._selected:
            rumps.alert("Paper Agent", "Tick one or more categories first.")
            return
        cats = ",".join(sorted(self._selected))
        self._open("/?mode=random&cats=" + urllib.parse.quote(cats))

    def _clear_cats(self, _):
        self._selected.clear()
        parent = self.menu.get("🗂  Random — pick categories…")
        if parent is not None:                   # untick every child of the submenu
            for child in parent.values():
                try:
                    child.state = 0
                except Exception:  # noqa (separators / action items have no state)
                    pass

    def _prompt(self, message, placeholder):
        resp = rumps.Window(
            message=message, title="Paper Agent", default_text="",
            ok="Go", cancel="Cancel", dimensions=(340, 24)).run()
        return resp.text.strip() if resp.clicked else ""

    def _by_topic(self, _):
        q = self._prompt("Search new papers on a topic:", "")
        if q:
            self._open("/?mode=topic&q=" + urllib.parse.quote(q))

    def _by_title(self, _):
        q = self._prompt("Find a paper by title (typos are fine):", "")
        if q:
            self._open("/?mode=title&q=" + urllib.parse.quote(q))

    def _recommend(self, _):
        self._open("/?mode=recommend")

    def _dashboard(self, _):
        self._open("/")


if __name__ == "__main__":
    PaperAgentApp().run()
