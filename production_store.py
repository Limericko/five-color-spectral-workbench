"""Local transactional production records. No Qt, live sync-folder DB or JSON dual write."""
from contextlib import contextmanager, nullcontext
from collections import OrderedDict
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import threading
import uuid
import zlib

import spectral_core as api
from session_store import encode, decode, record_signature
from custom_groups import group_ids, display_number, get_group
from production_workflow import group_records, group_status, confirm_group, final_selection
from production_paths import default_database

DB_VERSION = 1


def now():
    return datetime.now().isoformat(timespec='microseconds')


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


class ProductionStore:
    """Short-lived connections, one serialized writer; immutable payload blobs."""
    def __init__(self, path=None):
        self.path = Path(path) if path else default_database()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._cache_lock = threading.RLock()
        self._batch_cache = OrderedDict()
        with self._connection() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, DB_VERSION):
                raise ValueError('记录库版本不兼容，请使用保存该记录的程序。')
            self._create_schema(db)
            db.execute(f'PRAGMA user_version={DB_VERSION}')
            # Candidate DBs created before source indexing still contain valid
            # immutable measurements. Populate the index exactly once per event.
            missing = db.execute("""SELECT m.id,m.task_id,m.payload FROM measurements m
                LEFT JOIN acquisition_sources s ON s.measurement_id=m.id
                WHERE s.measurement_id IS NULL""").fetchall()
            for row in missing:
                record = self._get(db, row['payload'])
                self._index_source(db, row['id'], row['task_id'], record)

    @staticmethod
    def _create_schema(db):
        db.executescript("""
                CREATE TABLE IF NOT EXISTS blobs(
                    hash TEXT PRIMARY KEY, data BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS templates(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL,
                    state TEXT NOT NULL, payload TEXT NOT NULL REFERENCES blobs(hash),
                    created_at TEXT NOT NULL, UNIQUE(name,version));
                CREATE TABLE IF NOT EXISTS tasks(
                    id TEXT PRIMARY KEY, device TEXT NOT NULL, product TEXT NOT NULL DEFAULT '',
                    work_order TEXT NOT NULL DEFAULT '', operator TEXT NOT NULL DEFAULT '',
                    template_id TEXT REFERENCES templates(id), template TEXT NOT NULL DEFAULT '',
                    run_number INTEGER NOT NULL, parent_id TEXT REFERENCES tasks(id),
                    status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    completed_at TEXT, revision INTEGER NOT NULL DEFAULT 0,
                    batch_id TEXT UNIQUE, batch_payload TEXT REFERENCES blobs(hash),
                    preparation TEXT NOT NULL DEFAULT '{}', selected_group INTEGER,
                    resume_required INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS tasks_device ON tasks(device,updated_at DESC);
                CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status,updated_at DESC);
                CREATE TABLE IF NOT EXISTS task_chassis(
                    task_id TEXT PRIMARY KEY REFERENCES tasks(id), chassis TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS measurements(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
                    task_id TEXT NOT NULL REFERENCES tasks(id), group_id INTEGER NOT NULL,
                    payload TEXT NOT NULL REFERENCES blobs(hash), signature TEXT NOT NULL,
                    created_at TEXT NOT NULL, overlap REAL, rmse REAL, comparable INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS measurements_group ON measurements(task_id,group_id,seq DESC);
                CREATE TABLE IF NOT EXISTS acquisition_sources(
                    measurement_id TEXT PRIMARY KEY REFERENCES measurements(id),
                    task_id TEXT NOT NULL REFERENCES tasks(id), digest TEXT NOT NULL, column_name TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS acquisition_digest ON acquisition_sources(task_id,digest,column_name);
                CREATE TABLE IF NOT EXISTS drafts(
                    task_id TEXT NOT NULL REFERENCES tasks(id), group_id INTEGER NOT NULL,
                    value TEXT NOT NULL, pending INTEGER NOT NULL,
                    PRIMARY KEY(task_id,group_id));
                CREATE TABLE IF NOT EXISTS confirmations(
                    task_id TEXT NOT NULL REFERENCES tasks(id), group_id INTEGER NOT NULL,
                    token TEXT NOT NULL, confirmed_at TEXT NOT NULL,
                    PRIMARY KEY(task_id,group_id));
                CREATE TABLE IF NOT EXISTS events(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT REFERENCES tasks(id),
                    kind TEXT NOT NULL, created_at TEXT NOT NULL, details TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS imports(
                    digest TEXT PRIMARY KEY, source TEXT NOT NULL, imported_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS reports(
                    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
                    created_at TEXT NOT NULL, snapshot TEXT NOT NULL REFERENCES blobs(hash),
                    state TEXT NOT NULL, path TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS preferences(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            """)

    @contextmanager
    def _connection(self, *, write=False):
        with self._lock if write else nullcontext():
            db = sqlite3.connect(str(self.path), timeout=15)
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA synchronous=FULL')
            try:
                if write:
                    db.execute('BEGIN IMMEDIATE')
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()

    def _put(self, db, value):
        # Deduplicate nested immutable spectra independently of acquisition events.
        def replace_spectra(node, root=False):
            if isinstance(node, dict) and node.get('type') == 'Spectrum' and not root:
                raw = _json(node).encode('utf-8')
                digest = hashlib.sha256(raw).hexdigest()
                db.execute('INSERT OR IGNORE INTO blobs VALUES (?,?)', (digest, zlib.compress(raw)))
                return {'spectrum_blob': digest}
            if isinstance(node, dict):
                return {key: replace_spectra(item) for key, item in node.items()}
            if isinstance(node, list):
                return [replace_spectra(item) for item in node]
            return node
        raw = _json(replace_spectra(encode(value), True)).encode('utf-8')
        digest = hashlib.sha256(raw).hexdigest()
        db.execute('INSERT OR IGNORE INTO blobs VALUES (?,?)', (digest, zlib.compress(raw)))
        return digest

    def _get(self, db, digest):
        with self._cache_lock:
            if digest in self._batch_cache:
                self._batch_cache.move_to_end(digest)
                return self._batch_cache[digest]
        cache = {}
        def raw_value(key):
            if key not in cache:
                row = db.execute('SELECT data FROM blobs WHERE hash=?', (key,)).fetchone()
                if row is None:
                    raise ValueError('记录库缺少光谱数据。')
                raw = zlib.decompress(row[0])
                if hashlib.sha256(raw).hexdigest() != key:
                    raise ValueError('记录库光谱校验失败。')
                cache[key] = json.loads(raw)
            return cache[key]
        def expand(node):
            if isinstance(node, dict):
                if set(node) == {'spectrum_blob'}:
                    return raw_value(node['spectrum_blob'])
                return {key: expand(value) for key, value in node.items()}
            if isinstance(node, list):
                return [expand(value) for value in node]
            return node
        value = decode(expand(raw_value(digest)), api)
        from group_transfer import TransferBatch
        if isinstance(value, TransferBatch):
            with self._cache_lock:
                self._batch_cache[digest] = value
                while len(self._batch_cache) > 3:
                    self._batch_cache.popitem(last=False)
        return value

    def _task(self, db, task_id, *, writable=False, expected=None):
        row = db.execute('SELECT tasks.*, chassis FROM tasks LEFT JOIN task_chassis ON task_id=id WHERE id=?',
                         (task_id,)).fetchone()
        if row is None:
            raise ValueError('设备任务不存在。')
        task = dict(row)
        if writable and task['status'] == '已完成':
            raise ValueError('本轮已完成，请建立返工轮次。')
        if expected is not None and task['revision'] != expected:
            raise ValueError('任务输入已改变，本次结果未保存，请重新操作。')
        task['preparation'] = json.loads(task['preparation'])
        return task

    def _event(self, db, task_id, kind, details=None):
        db.execute('INSERT INTO events(task_id,kind,created_at,details) VALUES(?,?,?,?)',
                   (task_id, kind, now(), _json(details or {})))

    def _touch(self, db, task_id):
        db.execute('UPDATE tasks SET revision=revision+1,updated_at=? WHERE id=?', (now(), task_id))

    def get_task(self, task_id):
        with self._connection() as db:
            return self._task(db, task_id)

    def create_task(self, job, template_id=None, parent_id=None, *, prepared=None):
        device = str(job.get('device', '')).strip()
        if not device or any(len(str(v)) > 120 for v in job.values()):
            raise ValueError('设备编号必填，字段长度最多120字。')
        identity, stamp = uuid.uuid4().hex, now()
        with self._connection(write=True) as db:
            template_name = ''
            chassis = job.get('chassis')
            if template_id:
                template = db.execute('SELECT * FROM templates WHERE id=? AND state=?',
                                      (template_id, '已发布')).fetchone()
                if template is None:
                    raise ValueError('请选择已发布模板。')
                template_name = f'{template["name"]} v{template["version"]}'
            if parent_id:
                parent = self._task(db, parent_id)
                chassis = parent['chassis']
                if parent['device'] != device:
                    raise ValueError('返工必须关联同一设备。')
            run = db.execute('SELECT COALESCE(MAX(run_number),0)+1 FROM tasks WHERE device=?',
                             (device,)).fetchone()[0]
            db.execute("""INSERT INTO tasks(id,device,product,work_order,operator,template_id,template,
                       run_number,parent_id,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (identity, device, job.get('product', ''), job.get('work_order', ''),
                        job.get('operator', ''), template_id, template_name, run, parent_id,
                        '准备中', stamp, stamp))
            if chassis is not None:
                db.execute('INSERT INTO task_chassis VALUES (?,?)', (identity, chassis))
            self._event(db, identity, '开始一台', {'parent': parent_id})
            if prepared is not None:
                values, batch = prepared
                db.execute('UPDATE tasks SET preparation=? WHERE id=?', (_json(values), identity))
                self._attach_batch(db, identity, batch)
        return self.get_task(identity)

    def list_tasks(self, search='', status='', limit=50, offset=0):
        with self._connection() as db:
            conditions, args = [], []
            if search:
                conditions.append('(device LIKE ? OR chassis LIKE ? OR product LIKE ? OR work_order LIKE ? OR created_at LIKE ?)')
                args += [f'%{search}%'] * 5
            if status:
                conditions.append('status=?')
                args.append(status)
            where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
            sql = """SELECT id,device,product,work_order,operator,template,template_id,run_number,status,
                     created_at,updated_at,selected_group,resume_required,chassis FROM tasks
                     LEFT JOIN task_chassis ON task_id=id"""
            return [dict(row) for row in db.execute(sql + where +
                    ' ORDER BY updated_at DESC LIMIT ? OFFSET ?', (*args, min(200, max(1, limit)), offset))]

    def save_preparation(self, task_id, values):
        with self._connection(write=True) as db:
            task = self._task(db, task_id, writable=True)
            if task['batch_id']:
                raise ValueError('已生成的基准不可原地替换，请开始新轮次。')
            if task['preparation'] == values:
                return task
            db.execute('UPDATE tasks SET preparation=? WHERE id=?', (_json(values), task_id))
            self._touch(db, task_id)
        return self.get_task(task_id)

    def attach_batch(self, task_id, batch, expected_revision):
        with self._connection(write=True) as db:
            task = self._task(db, task_id, writable=True, expected=expected_revision)
            if task['batch_id']:
                raise ValueError('本台已存在匹配基准。')
            self._attach_batch(db, task_id, batch)
        return self.get_task(task_id)

    def _attach_batch(self, db, task_id, batch):
        self._validate_batch(batch)
        db.execute("""UPDATE tasks SET batch_id=?,batch_payload=?,selected_group=?,status=? WHERE id=?""",
                   (batch.identity, self._put(db, batch), group_ids(batch)[0], '调测中', task_id))
        self._touch(db, task_id)
        self._event(db, task_id, '建立基准', {'batch': batch.identity})

    @staticmethod
    def _validate_batch(batch):
        from session_store import validate_state
        validate_state(dict(inputs={}, batches=(batch,), records=(), drafts={}), api)

    def get_batch(self, task_id):
        with self._connection() as db:
            task = self._task(db, task_id)
            return self._get(db, task['batch_payload']) if task['batch_payload'] else None

    def replace_batch(self, task_id, batch, expected_revision):
        from custom_groups import merge_groups
        with self._connection(write=True) as db:
            task = self._task(db, task_id, writable=True, expected=expected_revision)
            self._require_resumed(task)
            current = self._get(db, task['batch_payload'])
            if current.identity != batch.identity:
                raise ValueError('组配置不属于本台。')
            merge_groups(current, batch)
            self._validate_batch(batch)
            existing = set(group_ids(current))
            original_part = replace(batch, groups=tuple(g for g in batch.groups if g.number in existing),
                                    refinements=batch.refinements[:len(current.refinements)])
            if record_signature(original_part) != record_signature(current):
                raise ValueError('不能删除或修改已有分组、基准或调优历史。')
            db.execute('UPDATE tasks SET batch_payload=? WHERE id=?', (self._put(db, batch), task_id))
            self._touch(db, task_id)
            self._event(db, task_id, '更新组配置', {'groups': len(batch.groups)})

    def select_group(self, task_id, group):
        with self._connection(write=True) as db:
            task = self._task(db, task_id)
            batch = self._get(db, task['batch_payload'])
            get_group(batch, group)
            if task['status'] == '已完成' or task['selected_group'] == group:
                return
            db.execute('UPDATE tasks SET selected_group=? WHERE id=?', (group, task_id))

    def save_draft(self, task_id, group, value, *, pending=True):
        with self._connection(write=True) as db:
            task = self._task(db, task_id, writable=True)
            batch = self._get(db, task['batch_payload'])
            get_group(batch, group)
            old = db.execute('SELECT value,pending FROM drafts WHERE task_id=? AND group_id=?',
                             (task_id, group)).fetchone()
            if old and json.loads(old[0]) == value and bool(old[1]) == bool(pending):
                return
            db.execute('INSERT OR REPLACE INTO drafts VALUES(?,?,?,?)',
                       (task_id, group, _json(value), int(pending)))
            self._touch(db, task_id)

    def get_draft(self, task_id, group):
        with self._connection() as db:
            row = db.execute('SELECT value,pending FROM drafts WHERE task_id=? AND group_id=?',
                             (task_id, group)).fetchone()
            return (json.loads(row[0]), bool(row[1])) if row else (None, False)

    def _records(self, db, task_id, group=None):
        sql, args = 'SELECT payload FROM measurements WHERE task_id=?', [task_id]
        if group is not None:
            sql += ' AND group_id=?'
            args.append(group)
        return tuple(self._get(db, row[0]) for row in db.execute(sql + ' ORDER BY seq', args))

    def records(self, task_id, group=None):
        with self._connection() as db:
            return self._records(db, task_id, group)

    def latest_record(self, task_id, group):
        return self.latest_acquisition(task_id, group)[0]

    def latest_acquisition(self, task_id, group):
        with self._connection() as db:
            row = db.execute('SELECT payload,id FROM measurements WHERE task_id=? AND group_id=? ORDER BY seq DESC LIMIT 1',
                             (task_id, group)).fetchone()
            if row:
                return self._get(db, row[0]), row[1]
            task = self._task(db, task_id)
            batch = self._get(db, task['batch_payload']) if task['batch_payload'] else None
            return None, 'anchor' if batch and group == batch.anchor_group else ''

    def previous_acquisition(self, task_id, group, event_id):
        with self._connection() as db:
            row = db.execute(
                'SELECT payload FROM measurements WHERE task_id=? AND group_id=? '
                'AND seq < (SELECT seq FROM measurements WHERE id=?) ORDER BY seq DESC LIMIT 1',
                (task_id, group, event_id)).fetchone()
            return self._get(db, row[0]) if row else None

    def _latest_records(self, db, task_id, group=None):
        """Decode only the acquisitions needed for current confirmation/completion."""
        if group is not None:
            rows = db.execute(
                'SELECT payload FROM measurements WHERE task_id=? AND group_id=? ORDER BY seq DESC LIMIT 1',
                (task_id, group))
        else:
            rows = db.execute("""SELECT m.payload FROM measurements m JOIN
                (SELECT MAX(seq) AS seq FROM measurements WHERE task_id=? GROUP BY group_id) latest
                ON m.seq=latest.seq ORDER BY m.seq""", (task_id,))
        return tuple(self._get(db, row[0]) for row in rows)

    def latest_records(self, task_id):
        with self._connection() as db:
            return self._latest_records(db, task_id)

    def _index_source(self, db, event_id, task_id, record):
        source = record.measured.input_file
        if source:
            db.execute('INSERT OR IGNORE INTO acquisition_sources VALUES(?,?,?,?)',
                       (event_id, task_id, source.sha256,
                        dict(record.measured.metadata).get('选择的强度列', '')))
        else:
            # A sentinel avoids decoding no-file synthetic/legacy events again
            # on each startup; it never matches a real SHA256 source.
            db.execute('INSERT OR IGNORE INTO acquisition_sources VALUES(?,?,?,?)',
                       (event_id, task_id, '', ''))

    def duplicate_source(self, task_id, record):
        source = record.measured.input_file
        if not source:
            return False
        with self._connection() as db:
            return db.execute("""SELECT 1 FROM acquisition_sources WHERE
                              task_id=? AND digest=? AND column_name=? LIMIT 1""",
                              (task_id, source.sha256,
                               dict(record.measured.metadata).get('选择的强度列', ''))).fetchone() is not None

    def _job(self, db, task):
        job = {key: task[key] for key in ('device', 'product', 'work_order', 'operator', 'template')}
        if task.get('chassis') is not None:
            job['chassis'] = task['chassis']
        job['run_number'] = task['run_number']
        job['finals'] = {str(row['group_id']): dict(record=row['token'], confirmed_at=row['confirmed_at'])
                         for row in db.execute('SELECT * FROM confirmations WHERE task_id=?', (task['id'],))}
        job['pending'] = [str(row[0]) for row in db.execute(
            'SELECT group_id FROM drafts WHERE task_id=? AND pending=1', (task['id'],))]
        return job

    def job(self, task_id):
        with self._connection() as db:
            return self._job(db, self._task(db, task_id))

    @staticmethod
    def _require_resumed(task):
        if task['resume_required']:
            raise ValueError('请先确认沿用同一台设备及测量条件。')

    def commit_measurement(self, task_id, record, expected_revision, draft):
        with self._connection(write=True) as db:
            task = self._task(db, task_id, writable=True, expected=expected_revision)
            self._require_resumed(task)
            batch = self._get(db, task['batch_payload'])
            from session_store import validate_state
            validate_state(dict(inputs={}, batches=(batch,), records=(record,), drafts={}), api)
            event_id = self._insert_measurement(db, task_id, record, draft)
            self._touch(db, task_id)
            self._event(db, task_id, '保存实测', {'event': event_id, 'group': record.group_number})
        return event_id

    def _insert_measurement(self, db, task_id, record, draft):
        event_id = uuid.uuid4().hex
        comparison = record.comparison
        db.execute("""INSERT INTO measurements(id,task_id,group_id,payload,signature,created_at,
            overlap,rmse,comparable) VALUES(?,?,?,?,?,?,?,?,?)""",
                   (event_id, task_id, record.group_number, self._put(db, record),
                    record_signature(record), record.created_at,
                    comparison.overlap if comparison else None,
                    comparison.relative_rmse if comparison else None, int(comparison is not None)))
        self._index_source(db, event_id, task_id, record)
        db.execute('INSERT OR REPLACE INTO drafts VALUES(?,?,?,0)',
                   (task_id, record.group_number, _json(draft)))
        # A legitimate repeated measurement is a new event, even if values/time
        # happen to be equal. Prior acknowledgement cannot confirm this event.
        db.execute('DELETE FROM confirmations WHERE task_id=? AND group_id=?',
                   (task_id, record.group_number))
        return event_id

    def import_groups(self, task_id, expected_revision, prepared):
        from session_store import validate_state
        with self._connection(write=True) as db:
            task = self._task(db, task_id, writable=True, expected=expected_revision)
            self._require_resumed(task)
            batch = self._get(db, task['batch_payload'])
            occupied = {r[0] for r in db.execute(
                'SELECT group_id FROM measurements WHERE task_id=? UNION '
                'SELECT group_id FROM drafts WHERE task_id=? AND pending=1 UNION '
                'SELECT group_id FROM confirmations WHERE task_id=?', (task_id,) * 3)}
            groups = sorted(prepared.drafts.keys() - occupied)
            records = tuple(prepared.records[g] for g in groups if g in prepared.records)
            validate_state(dict(inputs={}, batches=(batch,), records=records, drafts={}), api)
            for group in groups:
                get_group(batch, group)
                draft = prepared.drafts[group]
                if group in prepared.records:
                    self._insert_measurement(db, task_id, prepared.records[group], draft)
                else:
                    db.execute('INSERT OR REPLACE INTO drafts VALUES(?,?,?,1)',
                               (task_id, group, _json(draft)))
            if groups:
                self._touch(db, task_id)
                self._event(db, task_id, '导入分组实测', dict(source=str(prepared.source), groups=groups))
            return groups

    def confirm(self, task_id, group, expected_revision, *, expected_token=None):
        with self._connection(write=True) as db:
            task = self._task(db, task_id, writable=True, expected=expected_revision)
            self._require_resumed(task)
            batch = self._get(db, task['batch_payload'])
            if expected_token is not None:
                latest = db.execute('SELECT id FROM measurements WHERE task_id=? AND group_id=? ORDER BY seq DESC LIMIT 1',
                                    (task_id, group)).fetchone()
                actual_token = latest[0] if latest else 'anchor' if group == batch.anchor_group else ''
                if actual_token != expected_token:
                    raise ValueError('本组实测已更新，请重新查看结果后确认。')
            grouped = group_records(batch, self._latest_records(db, task_id, group))
            job = confirm_group(batch, group, grouped, self._job(db, task))
            final = job['finals'][str(group)]
            db.execute('INSERT OR REPLACE INTO confirmations VALUES(?,?,?,?)',
                       (task_id, group, final['record'], final['confirmed_at']))
            self._touch(db, task_id)
            self._event(db, task_id, '人工确认', {'group': group, **final})

    def acknowledge_resume(self, task_id, device=None):
        with self._connection(write=True) as db:
            task = self._task(db, task_id, writable=True)
            actual_device = (task['device'] if device is None else device).strip()
            if not actual_device or actual_device == '未绑定设备' or len(actual_device) > 120:
                raise ValueError('请填写实际设备编号。')
            if task['device'] not in ('未绑定设备', actual_device):
                raise ValueError('续测必须使用同一设备编号。')
            run = task['run_number']
            if actual_device != task['device']:
                run = db.execute('SELECT COALESCE(MAX(run_number),0)+1 FROM tasks WHERE device=? AND id<>?',
                                 (actual_device, task_id)).fetchone()[0]
            db.execute('UPDATE tasks SET resume_required=0,device=?,run_number=? WHERE id=?',
                       (actual_device, run, task_id))
            self._touch(db, task_id)
            self._event(db, task_id, '确认续测条件')

    def summaries(self, task_id, batch=None):
        # No spectrum decoding for each row: scores/signatures are indexed columns.
        with self._connection() as db:
            task = self._task(db, task_id)
            batch = batch or self._get(db, task['batch_payload'])
            job = self._job(db, task)
            latest = {r['group_id']: r for r in db.execute(
                """SELECT m.* FROM measurements m JOIN
                   (SELECT group_id,MAX(seq) AS n FROM measurements WHERE task_id=? GROUP BY group_id) x
                   ON m.seq=x.n""", (task_id,))}
            rows = []
            for group in batch.groups:
                row = latest.get(group.number)
                measured = row is not None or group.number == batch.anchor_group
                comparable = bool(row['comparable']) if row else group.number == batch.anchor_group
                token = row['signature'] if row else 'anchor'
                overlap = row['overlap'] if row else (batch.anchor_comparison.overlap if group.number == batch.anchor_group else None)
                final = job['finals'].get(str(group.number))
                pending = str(group.number) in job['pending']
                state = ('未测' if not measured else '无法比较' if not comparable else
                         '已确认' if final and final['record'] == token and not pending else
                         '待复核' if final else '待确认')
                if pending:
                    state = '输入未保存'
                rows.append(dict(id=group.number, number=display_number(batch, group.number),
                                 confirmed_event=(row['id'] if row else 'anchor') if state == '已确认' else '',
                                 overlap=None if overlap is None else f'{overlap:.2f}%',
                                 status=state, quality='未设置'))
            return rows

    def complete(self, task_id, expected_revision):
        with self._connection(write=True) as db:
            task = self._task(db, task_id, writable=True, expected=expected_revision)
            self._require_resumed(task)
            batch = self._get(db, task['batch_payload'])
            final_selection(batch, self._latest_records(db, task_id), self._job(db, task))
            db.execute('UPDATE tasks SET status=?,completed_at=? WHERE id=?', ('已完成', now(), task_id))
            self._touch(db, task_id)
            self._event(db, task_id, '完成本轮')

    def templates(self, *, published_only=True):
        with self._connection() as db:
            where = " WHERE state='已发布'" if published_only else ''
            return [dict(row) for row in db.execute(
                'SELECT id,name,version,state,created_at FROM templates' + where + ' ORDER BY name,version DESC')]

    def template(self, template_id):
        with self._connection() as db:
            row = db.execute('SELECT * FROM templates WHERE id=?', (template_id,)).fetchone()
            if row is None:
                raise ValueError('模板不存在。')
            return self._get(db, row['payload'])

    def save_template_draft(self, name, value):
        name = name.strip()
        if not name or len(name) > 120:
            raise ValueError('模板名称须为1–120字。')
        from custom_groups import validate_layout
        if not isinstance(value.get('standard'), api.Spectrum):
            raise ValueError('模板必须包含标准光谱。')
        validate_layout(value['layout'])
        if set(value) != {'standard', 'settings', 'layout'}:
            raise ValueError('模板不能包含本台标定或实际档位。')
        with self._connection(write=True) as db:
            version = db.execute('SELECT COALESCE(MAX(version),0)+1 FROM templates WHERE name=?',
                                 (name,)).fetchone()[0]
            identity = uuid.uuid4().hex
            db.execute('INSERT INTO templates VALUES(?,?,?,?,?,?)',
                       (identity, name, version, '草稿', self._put(db, value), now()))
        return identity

    def publish_template(self, template_id):
        with self._connection(write=True) as db:
            changed = db.execute("UPDATE templates SET state='已发布' WHERE id=? AND state='草稿'",
                                 (template_id,)).rowcount
            if not changed:
                raise ValueError('模板已发布或不存在。')

    def report_selection(self, task_id, *, include_drafts=False):
        """Freeze immutable payload IDs at click time, without decoding spectra."""
        with self._connection() as db:
            db.execute('BEGIN')
            task = self._task(db, task_id)
            if not task['batch_payload']:
                raise ValueError('请先建立本台匹配基准。')
            payloads = tuple(row[0] for row in db.execute(
                'SELECT payload FROM measurements WHERE task_id=? ORDER BY seq', (task_id,)))
            selection = dict(task=task, batch=task['batch_payload'], records=payloads, job=self._job(db, task))
            if include_drafts:
                drafts = {}
                for number, raw in db.execute('SELECT group_id,value FROM drafts WHERE task_id=?', (task_id,)):
                    form = json.loads(raw)
                    actual = form.get('actual', [''] * 5)
                    if not isinstance(actual, list) or len(actual) != 5:
                        raise ValueError('草稿需要五路实际档位。')
                    drafts[number] = (str(form.get('path') or ''), str(form.get('column') or ''),
                                      tuple('' if v is None else str(v) for v in actual))
                selection['drafts'] = drafts
            return selection

    def _decode_report_snapshot(self, db, task_id, selection):
        task = selection['task']
        if task['id'] != task_id:
            raise ValueError('报告选择不属于本台。')
        return dict(batch=self._get(db, selection['batch']),
                    records=tuple(self._get(db, key) for key in selection['records']), job=deepcopy(selection['job']),
                    final_only=task['status'] == '已完成', task=deepcopy(task))

    def read_report_snapshot(self, task_id, selection):
        """Decode a report_selection without registering a report or taking a writer lock."""
        with self._connection() as db:
            return self._decode_report_snapshot(db, task_id, selection)

    def prepare_report(self, task_id, selection=None):
        selection = selection or self.report_selection(task_id)
        with self._connection(write=True) as db:
            snapshot = self._decode_report_snapshot(db, task_id, selection)
            identity = uuid.uuid4().hex
            db.execute('INSERT INTO reports VALUES(?,?,?,?,?,?,?)',
                       (identity, task_id, now(), self._put(db, snapshot), '生成中', '', ''))
            return identity, snapshot

    def finish_report(self, identity, path='', error=''):
        with self._connection(write=True) as db:
            db.execute('UPDATE reports SET state=?,path=?,error=? WHERE id=?',
                       ('失败' if error else '已生成', str(path), str(error), identity))

    def reports(self, task_id):
        with self._connection() as db:
            return [dict(row) for row in db.execute(
                'SELECT id,created_at,state,path,error FROM reports WHERE task_id=? ORDER BY created_at DESC',
                (task_id,))]

    def set_preference(self, key, value):
        with self._connection(write=True) as db:
            db.execute('INSERT OR REPLACE INTO preferences VALUES(?,?)', (key, _json(value)))

    def preference(self, key, default=None):
        with self._connection() as db:
            row = db.execute('SELECT value FROM preferences WHERE key=?', (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def backup(self, destination):
        from production_backup import publish_copy, validate_copy
        destination = Path(destination)
        if destination.resolve() == self.path.resolve() or destination.exists():
            raise ValueError('备份请选择新的文件名，不能覆盖正在使用的记录库。')
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name('.' + destination.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            with self._connection() as source:
                target = sqlite3.connect(str(temporary))
                try:
                    source.backup(target)
                    validate_copy(target)
                finally:
                    target.close()
            publish_copy(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination
