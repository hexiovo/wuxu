"""Host the HTML workbench and expose its controls in the Windows tray."""

import ctypes
import hashlib
import os
import sys
from pathlib import Path
from threading import Thread

from PySide6.QtCore import QLockFile, QObject, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from .local import root
from .webdesk import ASSETS, Workbench


class Tray(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.web = Workbench()
        self.worker = Thread(target=self.web.serve_forever, daemon=True)
        self.worker.start()

        self.icon = QSystemTrayIcon(app.windowIcon(), self)
        self.icon.setToolTip("物序 · 购物工作台")
        self.menu = QMenu()
        self.open_action = self.menu.addAction("打开物序")
        self.open_action.triggered.connect(self.open)
        self.menu.addSeparator()
        self.quit_action = self.menu.addAction("退出")
        self.quit_action.triggered.connect(app.quit)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self.activated)
        self.icon.show()
        app.aboutToQuit.connect(self.close)

    def open(self):
        if not QDesktopServices.openUrl(QUrl(self.web.url)):
            QMessageBox.warning(None, "物序", "无法打开默认浏览器，请检查 Windows 的默认浏览器设置。")

    def activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.open()

    def close(self):
        self.icon.hide()
        self.web.shutdown()
        self.web.server_close()
        self.worker.join()


def launch():
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Wuxu.Workbench")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("物序")
    app.setWindowIcon(QIcon(str(ASSETS / "wuxu.ico")))
    app.setQuitOnLastWindowClosed(False)

    instance = "Wuxu-" + hashlib.sha256(str(root().resolve()).casefold().encode()).hexdigest()[:24]
    folder = Path(os.environ["LOCALAPPDATA"]) / "Wuxu"
    folder.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(folder / (instance + ".lock")))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        client = QLocalSocket()
        client.connectToServer(instance)
        if client.waitForConnected(4000):
            client.disconnectFromServer()
            return 0
        QMessageBox.warning(None, "物序", "物序工作台正在启动或退出，请稍后再打开。")
        return 1
    try:
        listener = QLocalServer()
        listener.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not listener.listen(instance):
            QMessageBox.warning(None, "物序", "无法启动物序托盘，请稍后重试。")
            return 1
        if not QSystemTrayIcon.isSystemTrayAvailable():
            QMessageBox.warning(None, "物序", "Windows 系统托盘当前不可用，请登录桌面后重试。")
            return 1
        tray = Tray(app)

        def reopen():
            while listener.hasPendingConnections():
                client = listener.nextPendingConnection()
                client.disconnectFromServer()
                client.deleteLater()
            tray.open()

        listener.newConnection.connect(reopen)
        tray.open()
        return app.exec()
    finally:
        lock.unlock()
