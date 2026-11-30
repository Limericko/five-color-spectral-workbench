"""Qt-only production entry. Source and package use the same launch path."""
import os
import sys
from pathlib import Path


def _application():
    if sys.platform == 'win32':
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('XianAo.FiveColor.Production')
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv)
    app.setApplicationName('FiveColorProduction')
    app.setOrganizationName('XianAo')
    app.setWindowIcon(QIcon(str(Path(__file__).resolve().parent / 'data' / 'production.ico')))
    app.setStyle('Fusion')
    from qt_components import STYLE
    app.setStyleSheet(STYLE)
    return app


def _self_check():
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        isolated = dict(LOCALAPPDATA=folder, FIVECOLOR_PRODUCTION_DB=str(root / 'selfcheck.sqlite3'),
                        MPLCONFIGDIR=str(root / 'mpl'))
        previous = {key: os.environ.get(key) for key in isolated}
        os.environ.update(isolated)
        try:
            from production_self_check import run
            run(_application(), root)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    if getattr(sys, 'frozen', False):
        filename = 'production_self_check_result.txt'
        try:
            (Path(sys.executable).parent / filename).write_text('PRODUCTION_SELF_CHECK_OK\n', encoding='utf-8')
        except PermissionError:
            from production_paths import default_database
            folder = default_database().parent
            folder.mkdir(parents=True, exist_ok=True)
            (folder / filename).write_text('PRODUCTION_SELF_CHECK_OK\n', encoding='utf-8')
    print('PRODUCTION_SELF_CHECK_OK')
    return 0


def main():
    from multiprocessing import freeze_support
    freeze_support()
    if '--self-check' in sys.argv:
        return _self_check()
    from production_paths import default_database, configured_database
    os.environ.setdefault('FIVECOLOR_DIAGNOSTIC_DIR', str(default_database().parent / 'logs'))
    from runtime_diagnostics import configure_plot_cache, start_session
    configure_plot_cache()
    session = start_session()
    from PySide6.QtCore import QLockFile, Qt
    from PySide6.QtWidgets import QLabel, QMessageBox
    app = _application()
    path = configured_database()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(path) + '.lock')
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        if lock.error() != QLockFile.LockError.LockFailedError:
            raise OSError(f'无法在 {path.parent} 创建启动锁，请检查当前用户的写入权限和可用磁盘空间。')
        QMessageBox.information(None, '生产工作台已运行', '本机记录库已被打开，请使用已运行的窗口。')
        session.finish('already_running')
        return 0
    splash = QLabel('五色光源 · 生产工作台\n正在准备界面…')
    splash.setWindowFlags(Qt.WindowType.SplashScreen)
    splash.setAlignment(Qt.AlignmentFlag.AlignCenter)
    splash.resize(430, 170)
    splash.show()
    app.processEvents()
    window = None
    def exception(kind, value, trace):
        session.exception('生产工作台异常', (kind, value, trace))
        if window:
            window.notify(f'操作失败：{value}')
        else:
            QMessageBox.critical(None, '启动失败', str(value))
    sys.excepthook = exception
    try:
        from qt_workbench import ProductionWindow
        from production_store import ProductionStore
        store = ProductionStore(path)
        window = ProductionWindow(store)
        size = store.preference('window_size')
        if size and len(size) == 2:
            from qt_components import fit_window
            fit_window(window, int(size[0]), int(size[1]))
        window.show()
        splash.close()
        session.event('qt_window_ready', database=str(path))
        result = app.exec()
        session.finish('normal_exit')
        return result
    except BaseException:
        session.exception('Qt启动失败', sys.exc_info())
        session.finish('startup_failed')
        raise
    finally:
        lock.unlock()


if __name__ == '__main__':
    try:
        exit_code = main()
    except Exception as exc:
        from runtime_support import log_exception
        if '--self-check' in sys.argv:
            if os.environ.get('FIVECOLOR_DIAGNOSTIC_DIR'):
                log_exception('生产工作台自检失败')
            if sys.stderr is not None:
                import traceback
                traceback.print_exc()
        else:
            path = log_exception('生产工作台启动失败')
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, f'程序启动失败。\n{exc}\n错误日志：{path or "无法写入"}', '五色光源生产工作台', 0x10)
        exit_code = 1
    raise SystemExit(exit_code)
