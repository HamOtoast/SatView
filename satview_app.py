#!/usr/bin/env python3
"""
SatView desktop app: the SatView map viewer in its own window (no browser).

Run it from source:
    pip install pywebview
    python satview_app.py

Or download a ready-made app for Windows / macOS / Linux from the GitHub Releases page.
The window uses the system's own web engine (Edge WebView2 on Windows, WebKit on macOS,
GTK WebKit or Qt WebEngine on Linux), so the app itself stays small.
"""

from __future__ import annotations

import os
import sys

import webview

APP_NAME = "SatView"


def resource_dir() -> str:
    """Folder holding docs/ both when run from source and inside a PyInstaller bundle."""
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def main() -> None:
    index = os.path.join(resource_dir(), "docs", "index.html")
    if not os.path.exists(index):
        sys.exit(f"Can't find the viewer files ({index}). Run this from the SatView folder.")

    # Optional: start at a place, e.g.  python satview_app.py 48.8584,2.2945
    start = ""
    if len(sys.argv) > 1 and "," in sys.argv[1]:
        start = "#" + sys.argv[1].replace(" ", "")

    # Links to catalogs / STAC Browser / Worldview open in the normal browser.
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    webview.create_window(
        APP_NAME,
        url=index + start,
        width=1400,
        height=900,
        min_size=(380, 560),
        background_color="#0b1622",
        text_select=True,
    )
    # http_server=True serves docs/ from 127.0.0.1, so the page talks to the satellite
    # catalogs exactly as it would from a website. private_mode=False keeps the
    # web engine's cache between runs (faster map tiles).
    webview.start(http_server=True, private_mode=False, storage_path=storage_dir())


def storage_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
    path = os.path.join(base, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


if __name__ == "__main__":
    main()
