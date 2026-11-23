"""Exercise visible controls under the shipped Fusion style using temporary records."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from PySide6.QtCore import Qt, QPoint
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea, QGroupBox
from PySide6.QtTest import QTest
from qt_components import STYLE, ComboBox, fit_window
from qt_workbench import ProductionWindow
from qt_preparation import NewTaskDialog, AddGroupsDialog
from qt_engineering import CalibrationDialog
from production_store import ProductionStore
from production_self_check import synthetic_batch


def settle(app):
    for _ in range(6):
        app.processEvents()
        time.sleep(.01)


def verify_button(button, root):
    if not button.isVisible():
        return
    parent = button.parentWidget()
    while parent is not None and parent is not root:
        if isinstance(parent, QScrollArea):
            parent.ensureWidgetVisible(button)
        parent = parent.parentWidget()
    QApplication.processEvents()
    # Rounded border corners are not clickable surface; sample inside the 2px border.
    interior = button.rect().adjusted(3, 3, -3, -3)
    for point in (interior.topLeft(), interior.bottomRight(), interior.center()):
        mapped = button.mapToGlobal(point)
        assert button.screen().availableGeometry().contains(mapped), (button.text(), 'screen')
        hit = QApplication.widgetAt(mapped)
        if hit is None:
            root.grab().save(str(Path(__file__).parent/'hit_failure.png'))
        assert hit is button or (hit is not None and button.isAncestorOf(hit)), (
            button.text(), 'occluded', type(hit).__name__, button.geometry().getRect(),
            mapped, root.frameGeometry(), root.screen().availableGeometry(),
            root.isActiveWindow(), root.childAt(button.mapTo(root, point)))
    assert button.width() >= button.minimumSizeHint().width(), (button.text(), 'compressed')


def verify_popup(combo, app, path):
    combo.window().raise_()
    combo.window().activateWindow()
    assert QTest.qWaitForWindowActive(combo.window(), 2000)
    point = QPoint(combo.width()-12, combo.height()//2)
    hit = QApplication.widgetAt(combo.mapToGlobal(point))
    assert hit is combo, (str(path), combo.geometry().getRect(),
                          combo.mapToGlobal(point), type(hit).__name__,
                          hit.objectName() if hit else '')
    QTest.mouseMove(combo, point)
    settle(app)
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton, pos=point)
    view = combo.view()
    deadline = time.monotonic()+2
    while not view.isVisible() and time.monotonic() < deadline:
        settle(app)
    settle(app)
    if not view.isVisible():
        raise AssertionError(('popup did not open', str(path), combo.currentText(),
                              combo.isVisible(), combo.isEnabled(), combo.count()))
    selected = combo.currentIndex()
    rows = []
    for index in (0, combo.count()-1):
        item = combo.model().index(index, 0)
        view.scrollTo(item)
        settle(app)
        rect = view.visualRect(item)
        assert view.viewport().rect().contains(rect), (combo.currentText(), index, rect, view.viewport().rect())
        rows.append(dict(index=index, rect=rect.getRect()))
    view.window().grab().save(str(path))
    last = combo.model().index(combo.count()-1, 0)
    point = view.visualRect(last).center()
    QTest.mouseMove(view.viewport(), point)
    settle(app)
    assert QApplication.widgetAt(view.viewport().mapToGlobal(point)) is view.viewport()
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
    settle(app)
    assert combo.currentIndex() == combo.count()-1, (str(path), combo.currentIndex(), combo.count())
    assert not view.isVisible()
    combo.setCurrentIndex(selected)
    return rows


def main():
    evidence = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).parent
    evidence.mkdir(parents=True, exist_ok=True)
    scale = os.environ.get('QT_SCALE_FACTOR', '1')
    app = QApplication([])
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    report = dict(scale=scale, scope='simulated DPI / local host / temporary synthetic database',
                  buttons_checked=0, popups=[])
    with tempfile.TemporaryDirectory() as folder:
        store = ProductionStore(Path(folder) / 'records.sqlite3')
        task = store.create_task(dict(device='UI-CHECK'))
        batch = synthetic_batch()
        store.attach_batch(task['id'], batch, task['revision'])
        w = ProductionWindow(store)
        w.show()
        settle(app)
        assert w.screen().availableGeometry().contains(w.frameGeometry())
        w.open_task(task['id'])
        deadline = time.monotonic()+20
        while w.runner.workers and time.monotonic() < deadline:
            settle(app)
        assert not w.runner.workers
        w.load_group(3)
        w.levels.edits[0].setText('725')
        # Include long status, a dirty draft, and resume action: wider than the happy path.
        with store._connection(write=True) as db:
            db.execute('UPDATE tasks SET resume_required=1 WHERE id=?', (task['id'],))
        w.task['resume_required'] = 1
        w.refresh_actions()
        for width, height in ((1300, 820), (1000, 640), (760, 550), (680, 400)):
            fit_window(w, width, height)
            w.raise_()
            w.activateWindow()
            assert QTest.qWaitForWindowActive(w, 2000)
            for page in range(3):
                w.tabs.setCurrentIndex(page)
                settle(app)
                w.plot.canvas.draw()
                for control in w.findChildren(QPushButton):
                    if control.isVisible():
                        verify_button(control, w)
                        report['buttons_checked'] += 1
                # Screenshot of the page after scrolling to the top.
                for scroll in w.findChildren(QScrollArea):
                    if scroll.isVisible():
                        scroll.verticalScrollBar().setValue(0)
                settle(app)
                w.grab().save(str(evidence/f'page{page}_{width}x{height}_scale{scale}.png'))
        fit_window(w, 1000, 720)
        w.tabs.setCurrentIndex(0)
        settle(app)
        for name, combo in (('groups', w.group_combo), ('history_status', w.history.status)):
            w.tabs.setCurrentIndex(0 if name == 'groups' else 1)
            settle(app)
            report['popups'].append(dict(name=name, rows=verify_popup(
                combo, app, evidence/f'popup_{name}_scale{scale}.png')))
        dialogs = [
            ('new', NewTaskDialog([dict(id='test', name='长模板名称_'*12, version=1)], parent=w)),
            ('add', AddGroupsDialog(11, w)),
            ('calibration', CalibrationDialog(batch, w)),
        ]
        for name, dialog in dialogs:
            dialog.show()
            settle(app)
            for index, combo in enumerate(dialog.findChildren(ComboBox)):
                report['popups'].append(dict(name=f'{name}_{index}', rows=verify_popup(
                    combo, app, evidence/f'popup_{name}_{index}_scale{scale}.png')))
            for control in dialog.findChildren(QPushButton):
                if control.isVisible():
                    verify_button(control, dialog)
                    report['buttons_checked'] += 1
            dialog.close()
        task2 = store.create_task(dict(device='PREPARATION-CHECK'))
        w.open_task(task2['id'])
        while w.runner.workers:
            settle(app)
        fit_window(w, 760, 550)
        for group in w.preparation.findChildren(QGroupBox):
            if group.isCheckable():
                group.setChecked(True)
        settle(app)
        for combo in (w.preparation.method, w.preparation.mode):
            if combo is w.preparation.mode:
                import group_optimization
                w.preparation.method.setCurrentText(group_optimization.LEGACY)
            for scroll in w.preparation.findChildren(QScrollArea):
                scroll.ensureWidgetVisible(combo)
            settle(app)
            w.grab().save(str(evidence/f'preparation_before_popup_{len(report["popups"])}_scale{scale}.png'))
            report['popups'].append(dict(name='preparation', rows=verify_popup(
                combo, app, evidence/f'popup_prep_{len(report["popups"])}_scale{scale}.png')))
        w.close()
        settle(app)
    (evidence/f'controls_scale{scale}.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(scale=scale, buttons=report['buttons_checked'],
                         popups=len(report['popups']), status='passed')))


if __name__ == '__main__':
    main()
