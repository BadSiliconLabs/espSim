"""CI: the desktop app opens a project, runs it until the firmware prints, and saves a screenshot of the window.
    python tools/ci_gui_check.py PROJECT OUT.png        (QT_QPA_PLATFORM=offscreen where there is no desktop)"""
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication(["espsim"])
app.setApplicationName("espSim")
app.setOrganizationName("espsim")
QSettings("espsim", "espsim").setValue("start_page", False)
from espsim.gui.app import apply_palette  # noqa: E402
from espsim.gui.mainwindow import MainWindow  # noqa: E402

apply_palette(app)
w = MainWindow(serve_agents=False)
w.resize(1600, 1000)
w.show()


def pump(secs):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


pump(0.5)
w.open_project(sys.argv[1])
w.ws.set_sim_config(hostfwd=[])
pump(0.5)
w.run()
ok = False
end = time.time() + 600
while time.time() < end:
    pump(0.3)
    try:
        if re.search(r"tick 3", w.ws.serial_read(0)["text"]):
            ok = True
            break
    except Exception:
        pass
pump(2.0)
w.grab().save(sys.argv[2])
try:
    w.ws.stop_sim()
except Exception:
    pass
print("the app ran the project:", "yes" if ok else "NO", "| screenshot:", sys.argv[2], flush=True)
os._exit(0 if ok else 1)
