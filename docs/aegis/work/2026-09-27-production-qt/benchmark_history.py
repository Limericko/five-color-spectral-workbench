"""Synthetic scale test only. Seeded in one transaction, never a production DB."""
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))
from production_self_check import synthetic_batch
from production_store import ProductionStore, now
from session_store import record_signature
import group_transfer as gt
import spectral_core as api


def main():
    with tempfile.TemporaryDirectory() as folder:
        store = ProductionStore(Path(folder) / 'scale.sqlite3')
        base = synthetic_batch()
        sample = gt.record_measurement(api, base, 1, base.anchor_measured, base.anchor_levels,
                                       use_saved_reference=True)
        start = time.perf_counter()
        with store._connection(write=True) as db:
            for index in range(1000):
                identity = uuid.uuid4().hex
                batch = replace(base, identity=uuid.uuid4().hex)
                stamp = now()
                db.execute("""INSERT INTO tasks(id,device,run_number,status,created_at,updated_at,
                           batch_id,batch_payload) VALUES(?,?,?,?,?,?,?,?)""",
                           (identity, f'SYNTHETIC-{index:04}', 1, '调测中', stamp, stamp,
                            batch.identity, store._put(db, batch)))
                for group in range(1, 11):
                    record = replace(sample, batch_id=batch.identity, group_number=group, created_at=stamp)
                    db.execute("""INSERT INTO measurements(id,task_id,group_id,payload,signature,
                               created_at,overlap,rmse,comparable) VALUES(?,?,?,?,?,?,?,?,?)""",
                               (uuid.uuid4().hex, identity, group, store._put(db, record),
                                record_signature(record), stamp, record.comparison.overlap,
                                record.comparison.relative_rmse, 1))
        seed_seconds = time.perf_counter() - start
        # Start with a fresh repository to avoid its in-memory batch cache.
        store = ProductionStore(store.path)
        timings = {}
        for name, function in (
                ('first_page', lambda: store.list_tasks()),
                ('device_filter', lambda: store.list_tasks('SYNTHETIC-099')),
                ('status_filter', lambda: store.list_tasks(status='调测中')),
                ('page_20', lambda: store.list_tasks(offset=950))):
            start = time.perf_counter()
            rows = function()
            timings[name] = dict(milliseconds=(time.perf_counter() - start)*1000, rows=len(rows))
        with store._connection() as db:
            assert db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0] == 1000
            assert db.execute('SELECT COUNT(*) FROM measurements').fetchone()[0] == 10000
        result = dict(tasks=1000, measurements=10000, synthetic=True,
                      seeding='single transaction fixture construction, not measured user save speed',
                      seed_seconds=seed_seconds, bytes=store.path.stat().st_size, timings=timings)
    destination = Path(__file__).parent / 'evidence/history_scale.json'
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
