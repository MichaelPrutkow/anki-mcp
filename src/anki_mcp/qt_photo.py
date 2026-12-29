"""Take the picture of a page without Chrome: with the browser engine that is part of every Anki (PyQt6-WebEngine).

    <Anki's python> qt_photo.py cards.html sheet.png 1173
    <Anki's python> qt_photo.py cards.html set.html 1173     the page itself, once its formulas are set

Run it with the Python that comes with Anki 25.07 or newer, no window opens. Tried on Linux with PyQt6 6.12, where it
took 0.3 seconds for twelve cards and the result looked the same as Chrome's. Not tried on macOS yet.
"""

# pyright: reportMissingImports=false
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
flags = ["--proxy-server=127.0.0.1:9"]  # nothing listens there, so no card can load anything from the network
if hasattr(os, "geteuid") and os.geteuid() == 0:
    flags.append("--no-sandbox")  # the engine refuses to run as root with it
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", " ".join(flags))

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QColor
from PyQt6.QtWebEngineCore import QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QApplication

source, target, width = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
app = QApplication(["preview"])
view = QWebEngineView()
view.settings().setAttribute(QWebEngineSettings.WebAttribute.ShowScrollBars, False)
view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)  # see-through where the page has no ground of its own
view.page().setBackgroundColor(QColor(0, 0, 0, 0))
view.resize(width, 1000)


def ask(tries: int = 100) -> None:
    """The page of preview.py leaves its height and what does not fit in data-report once the formulas are set."""

    def answer(report: str) -> None:
        if report and target.endswith(".html"):
            view.page().toHtml(lambda text: app.exit(0 if Path(target).write_text(text, encoding="utf-8") else 1))
        elif report:
            view.resize(width, json.loads(report)["height"])
            print("\n".join(json.loads(report)["found"]) or "fits")
            QTimer.singleShot(400, lambda: app.exit(0 if view.grab().save(target) else 1))
        elif tries:
            QTimer.singleShot(100, lambda: ask(tries - 1))
        else:
            app.exit(1)

    view.page().runJavaScript("document.body.dataset.report || ''", answer)


view.loadFinished.connect(lambda _: ask())
view.load(QUrl.fromLocalFile(str(source.resolve())))
view.show()
sys.exit(app.exec())
