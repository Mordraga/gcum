from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from .core.engine import GcumEngine
from .core.lovense_client import LovenseConfig
from .core.mapping import MappingConfig
from .ui.main_window import MainWindow

# --- fallback defaults; the UI's connection panel lets users override and
# persists their choice, so these only matter on first-ever launch ---
MOONRAKER_HOST = "192.168.1.50"   # your Klipper host's IP
MOONRAKER_PORT = 7125
DRY_RUN = True                     # flip to False once you trust it
# --------------------------------------------------------------------


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    app = QApplication(sys.argv)

    settings = QSettings("gcum", "gcum")
    moonraker_host = settings.value("moonraker_host") or MOONRAKER_HOST
    moonraker_port = int(settings.value("moonraker_port") or MOONRAKER_PORT)

    engine = GcumEngine(
        moonraker_host=moonraker_host,
        moonraker_port=moonraker_port,
        mapping_config=MappingConfig(),
        lovense_config=LovenseConfig(),
        dry_run=DRY_RUN,
    )
    engine.start()

    window = MainWindow(engine)
    window.show()

    exit_code = app.exec()
    engine.stop()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
