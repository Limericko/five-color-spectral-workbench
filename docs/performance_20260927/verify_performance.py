"""Repeatable same-host measurements; synthetic records never touch the live database."""
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from PySide6.QtWidgets import QApplication
from production_self_check import synthetic_batch
from production_store import ProductionStore
from qt_components import STYLE
from qt_workbench import ProductionWindow


def settle(app, predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert predicate()


def main():
    app = QApplication([])
    app.setStyleSheet(STYLE)
    with tempfile.TemporaryDirectory(prefix='fivecolor_perf_') as temporary:
        store = ProductionStore(Path(temporary) / 'records.sqlite3')
        task = store.create_task(dict(device='PERFORMANCE-TEST'))
        batch = synthetic_batch()
        store.attach_batch(task['id'], batch, task['revision'])
        window = ProductionWindow(store)
        window.resize(1300, 820)
        window.show()
        window.open_task(task['id'])
        settle(app, lambda: not window.runner.workers)
        canvas = window.plot.canvas
        canvas.draw()
        timings = []
        for _ in range(4):
            for group in batch.groups:
                started = time.perf_counter()
                window.load_group(group.number)
                # Include an actual rendered frame, not merely a timer submission.
                canvas.draw()
                timings.append((time.perf_counter() - started) * 1000)
        app.processEvents()
        draws = []
        canvas.mpl_connect('draw_event', lambda _: draws.append(time.perf_counter()))
        started = time.perf_counter()
        for i in range(120):
            canvas._scroll(SimpleNamespace(
                inaxes=canvas.axis, xdata=550., ydata=.5, key=None,
                step=1 if i % 2 == 0 else -1, button='up' if i % 2 == 0 else 'down'))
            app.processEvents()
            time.sleep(.001)
        settle(app, lambda: time.perf_counter() - started > .5)
        result = dict(scope='same Windows host, synthetic 11-group data; not production cycle time',
                      group_switch_including_render_p50_ms=sorted(timings)[len(timings)//2],
                      group_switch_including_render_p95_ms=sorted(timings)[int(len(timings)*.95)],
                      wheel_events=120, wheel_draws=len(draws),
                      wheel_elapsed_seconds=time.perf_counter()-started)
        window.load_group(3)
        next(a for a in window.plot.visibility.menu().actions() if a.text() == '预测谱形').setChecked(True)
        app.processEvents()
        canvas.draw()
        window.grab().save(str(Path(__file__).parent / (sys.argv[1] + '.png')))
        for width, height in ((760, 550), (680, 400)):
            window.resize(width, height)
            app.processEvents()
            canvas.draw()
            window.grab().save(str(Path(__file__).parent / f'{sys.argv[1]}_{width}x{height}.png'))
        window.resize(1300, 820)
        window.plot.focus.setChecked(True)
        app.processEvents()
        canvas.draw()
        window.grab().save(str(Path(__file__).parent / f'{sys.argv[1]}_focused.png'))
        window.close()
        app.processEvents()
    (Path(__file__).parent / (sys.argv[1] + '.json')).write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
