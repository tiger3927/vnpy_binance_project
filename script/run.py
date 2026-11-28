import json
import os
import sys

# 确保项目根目录在 sys.path 中，优先于 site-packages
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from vnpy.event import EventEngine
from vnpy.trader.engine import MainEngine
from vnpy.trader.setting import SETTINGS
from vnpy.trader.ui import MainWindow, create_qapp
from vnpy.trader.ui.qt import QtCore

from vnpy_binance import (
    BinanceLinearGateway,
    BinanceInverseGateway,
    BinanceSpotGateway
)
from vnpy_datamanager import DataManagerApp


SETTINGS["datafeed.name"] = "coinapi"
SETTINGS["datafeed.username"] = ""
SETTINGS["datafeed.password"] = ""


def load_json(filepath: str) -> dict:
    """Load JSON config file from project root."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, filepath), encoding="utf-8") as f:
        return json.load(f)


def main() -> None:
    """main entry"""
    qapp = create_qapp()

    event_engine = EventEngine()
    main_engine = MainEngine(event_engine)
    main_engine.add_gateway(BinanceLinearGateway)
    main_engine.add_gateway(BinanceInverseGateway)
    main_engine.add_gateway(BinanceSpotGateway)

    main_engine.add_app(DataManagerApp)

    main_window = MainWindow(main_engine, event_engine)
    main_window.showMaximized()

    QtCore.QTimer.singleShot(
        1000,
        lambda: main_engine.connect(load_json(".vntrader/connect_binance_linear.json"), "BINANCE_LINEAR")
    )

    qapp.exec()


if __name__ == "__main__":
    main()
