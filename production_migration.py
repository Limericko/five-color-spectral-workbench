"""Read-only legacy previews and atomic, append-only production imports.

Pass preview_record's dictionary unchanged to import_preview. ``state`` is for
display; commit decodes the captured immutable bytes again, verifies the source
still has that digest, and checks conflicts against the current database.

Summary counts describe the source; added_tasks/added_measurements are estimates.
``skipped`` counts measurements already present (including repeated occurrences).
Different local drafts/confirmations and navigation positions are retained.
Recovery entries in preference IMPORT_RECOVERY_KEY retain original inputs plus
service-format preparation, job and template_id, including sessions without a
batch. Entries are appended, never substituted for a newer local preparation.
Neither entry point reads the original CSVs or imports a GUI module.
"""
from collections import defaultdict
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path
import uuid

import spectral_core as api
import group_transfer as gt
import group_optimization as opt
from calibration_groups import GROUP_CHANNELS
from custom_groups import BASE_IDS, group_ids, merge_groups, validate_layout
from production_service import legacy_defaults
from production_store import now
from production_workflow import empty_production
from session_import import _archive_state, batch_inputs
from session_store import (
    MAX_BYTES, additional_records, decode, load_document, record_signature,
    validate_state,
)

IMPORT_RECOVERY_KEY = 'import_recovery_drafts'


class ImportCancelled(RuntimeError):
    """Cancellation is an unsuccessful import, with no committed writes."""


def _check_cancel(cancel):
    if cancel is not None and cancel():
        raise ImportCancelled('导入已取消，未保存任何更改。')


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _read(path, cancel):
    _check_cancel(cancel)
    with Path(path).open('rb') as handle:
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('记录超过128MB限制。')
    _check_cancel(cancel)
    return raw


def _settings(inputs, *, strict=False):
    values = {**legacy_defaults(), **inputs}
    try:
        point = gt.parse_alignment_sample(values['transfer_alignment_sample'])
        threshold = float(values['transfer_minimum_overlap'])
        if not math.isfinite(threshold) or not 0 < threshold <= 100:
            raise ValueError('预测参考线无效。')
    except (TypeError, ValueError, OverflowError):
        if strict:
            raise ValueError('模板对齐点或预测参考线无效。') from None
        # A preparation draft may contain unfinished text; exact text is kept
        # separately in recovery.inputs, not discarded or interpreted as actuals.
        point, threshold = 299, 90.
    anchor_group = gt.validate_anchor_group(values.get('transfer_anchor_group', gt.ANCHOR_GROUP))
    if strict:
        if values['transfer_mode'] not in gt.MATCH_MODES or values['transfer_method'] not in opt.METHODS:
            raise ValueError('模板算法或比较口径无效。')
        if values['transfer_method'] == opt.OPTIMIZED:
            opt.parse_targets(values['transfer_output_targets'], anchor_group)
    return dict(anchor_group=anchor_group, mode=values['transfer_mode'], method=values['transfer_method'],
                alignment_sample=point, minimum_overlap=threshold,
                targets=values['transfer_output_targets'], allow_low=values['transfer_allow_low'])


def _preparation(inputs):
    values = {**legacy_defaults(), **inputs}
    return dict(
        standard=[values['transfer_standard_path'], values['transfer_standard_column']],
        anchor=[values['transfer_anchor_path'], values['transfer_anchor_column']],
        calibration={key: [values['calibration_paths'].get(key, ''),
                           values['calibration_mapping_vars.' + key]]
                     for key, *_ in GROUP_CHANNELS},
        actual=[values['transfer_anchor_levels.' + key] for key, *_ in GROUP_CHANNELS],
        confirmed=False, settings=_settings(values))


def _template(value):
    layout = value.get('layout', tuple({'base': n} for n in BASE_IDS))
    validate_layout(layout)
    return dict(standard=replace(value['standard'], input_file=None),
                settings=_settings(value['settings'], strict=True), layout=layout)


def _validate_extra(state, cancel):
    """The old file loader leaves GUI input/draft validation to its caller."""
    defaults = legacy_defaults()
    for key, value in state['inputs'].items():
        if key not in defaults:
            raise ValueError('会话输入字段不兼容。')
        if key == 'calibration_paths':
            if not isinstance(value, dict) or any(
                    k not in {c[0] for c in GROUP_CHANNELS} or not isinstance(v, str)
                    for k, v in value.items()):
                raise ValueError('会话标定路径无效。')
        elif type(value) is not type(defaults[key]):
            raise ValueError('会话输入须为文本或有效比较设置。')
    groups = {b.identity: set(group_ids(b)) for b in state['batches']}
    for identity, drafts in state['drafts'].items():
        _check_cancel(cancel)
        if identity not in groups or not isinstance(drafts, dict):
            raise ValueError('会话草稿引用了不存在的批次。')
        for number, draft in drafts.items():
            if (type(number) is not int or number not in groups[identity]
                    or not isinstance(draft, (tuple, list)) or len(draft) != 3
                    or not isinstance(draft[0], str) or not isinstance(draft[1], str)
                    or not isinstance(draft[2], (tuple, list)) or len(draft[2]) != 5
                    or any(not isinstance(v, str) for v in draft[2])):
                raise ValueError('会话草稿无效。')
    for batch in state['batches']:
        _check_cancel(cancel)
        if not isinstance(batch.identity, str) or not batch.identity or not isinstance(batch.created_at, str):
            raise ValueError('会话批次身份或时间无效。')
        seen = set()
        for refinement in batch.refinements:
            if not isinstance(refinement.identity, str) or not refinement.identity or refinement.identity in seen:
                raise ValueError('调优历史身份无效或重复。')
            seen.add(refinement.identity)
    for record in state['records']:
        if not isinstance(record.created_at, str):
            raise ValueError('实测记录时间无效。')
        comparison = record.comparison
        if comparison is not None:
            if not isinstance(comparison, gt.Comparison) or comparison.mode not in gt.MATCH_MODES:
                raise ValueError('实测比较数据无效。')
            api.quadrature_weights(comparison.wavelengths)
            if (comparison.reference.shape != comparison.wavelengths.shape
                    or comparison.candidate.shape != comparison.wavelengths.shape
                    or not all(math.isfinite(v) for v in (comparison.overlap, comparison.relative_rmse))):
                raise ValueError('实测比较数据无效。')
    for value in state.get('production', {}).get('templates', {}).values():
        _check_cancel(cancel)
        _template(value)


def _load(raw, cancel):
    """Same fixed conversion as load_record, using one immutable byte snapshot."""
    def invalid_constant(value):
        raise ValueError('记录包含无效数值：' + value)
    try:
        doc = json.loads(raw, parse_constant=invalid_constant)
        if not isinstance(doc, dict):
            raise ValueError('记录格式无效。')
        _check_cancel(cancel)
        if 'schema' in doc:
            state = load_document(doc, api)
        elif isinstance(doc.get('batches'), list):
            if doc['batches']:
                state = _archive_state(doc, api, legacy_defaults())
            else:
                # export_transfer_session also produces legitimate empty exports.
                state = dict(inputs={}, batches=(), records=(), drafts={})
                if 'production' in doc:
                    state['production'] = decode(doc['production'], api)
                validate_state(state, api)
        else:
            raise ValueError('请选择会话备份或完整记录.json。')
        _validate_extra(state, cancel)
        return state
    except (KeyError, TypeError, AttributeError, IndexError, RecursionError, UnicodeError) as exc:
        raise ValueError('记录格式无效或内容不完整，原文件未修改。') from exc


def _same(left, right):
    return record_signature(left) == record_signature(right)


def _group_history(records):
    history = defaultdict(list)
    for record in records:
        history[record.group_number].append(record_signature(record))
    return history


def _merge_batch(current, incoming):
    # Full exports omit descriptive CalibrationCurve fields (mapping_source,
    # warnings, measurements). Compare all exported scientific/provenance data.
    def baseline(batch):
        curves = tuple((key, c.points, c.input_file, c.column_levels, c.unit,
                        c.spectra, c.response_error) for key, c in batch.curves)
        return (batch.created_at, batch.mode, batch.anchor_levels, batch.standard,
                batch.anchor_measured, batch.anchor_comparison, curves, batch.optimization)
    if not _same(baseline(current), baseline(incoming)):
        raise ValueError('同一批次基准冲突（标准、实测基准、标定、口径或优化参数不同）。')
    left = {g.number: g for g in current.groups}
    for group in incoming.groups:
        if group.number in left and not _same(left[group.number], group):
            raise ValueError('同一批次分组内容冲突，未合并覆盖。')
    groups = merge_groups(current, incoming)
    refinements = {r.identity: r for r in current.refinements}
    for result in incoming.refinements:
        if result.identity in refinements and not _same(refinements[result.identity], result):
            raise ValueError('同一批次调优历史冲突。')
        refinements.setdefault(result.identity, result)
    return replace(current, groups=groups, refinements=tuple(refinements.values()))


def _measurement_draft(record):
    return dict(path=record.measured.input_file.path if record.measured.input_file else '',
                column=dict(record.measured.metadata).get('选择的强度列', ''),
                actual=[str(v) for v in record.actual_levels])


def _drafts(state, batch, records, job):
    latest = {r.group_number: r for r in records}
    pending = job.get('pending')
    result = {}
    for number, (path, column, actual) in state['drafts'].get(batch.identity, {}).items():
        value = dict(path=path, column=column, actual=list(actual))
        dirty = (str(number) in pending if pending is not None else
                 number not in latest or value != _measurement_draft(latest[number]))
        result[number] = (value, dirty)
    for text in pending or ():
        number = int(text)
        # Preserve a pending marker even in an export without unsaved form text.
        result.setdefault(number, (dict(path='', column='', actual=[''] * 5), True))
    return result


def _plans(db, store, state, cancel):
    production = state.get('production', empty_production())
    records = defaultdict(list)
    for record in state['records']:
        records[record.batch_id].append(record)
    plans, conflicts = [], []
    preserved_drafts = 0
    for batch in state['batches']:
        _check_cancel(cancel)
        job = production['jobs'].get(batch.identity, {})
        incoming_records = tuple(records[batch.identity])
        drafts = _drafts(state, batch, incoming_records, job)
        row = db.execute('SELECT id FROM tasks WHERE batch_id=?', (batch.identity,)).fetchone()
        task = store._task(db, row[0]) if row else None
        existing = store._records(db, task['id']) if task else ()
        added = additional_records(existing, incoming_records)
        added_by_group = {record.group_number: record for record in added}
        merged = batch
        try:
            if task:
                current = store._get(db, task['batch_payload'])
                merged = _merge_batch(current, batch)
                device = job.get('device', '').strip()
                if device and task['device'] not in ('未绑定设备', device):
                    raise ValueError('同一批次设备编号冲突。')
                if 'chassis' in job and task['chassis'] != job['chassis']:
                    raise ValueError('同一批次机箱编号冲突。')
                if task['status'] == '已完成':
                    if added or not _same(current, merged):
                        raise ValueError('本地任务已完成，不能追加或修改；请建立返工轮次。')
                    # No navigation, draft, confirmation, revision or resume write.
                    plans.append(dict(task=task, completed=True, added=()))
                    continue
                source_history = _group_history(incoming_records)
                combined_history = _group_history((*existing, *added))
                for number in added_by_group:
                    # Appending must preserve the source order, including repeats.
                    remaining = iter(combined_history[number])
                    if any(key not in remaining for key in source_history[number]):
                        raise ValueError('同组实测顺序冲突，不能将较早的实测追加为最新记录。')
                for number in set(drafts) | set(added_by_group):
                    local = db.execute('SELECT value,pending FROM drafts WHERE task_id=? AND group_id=?',
                                       (task['id'], number)).fetchone()
                    if local and bool(local['pending']):
                        if number in drafts and (json.loads(local['value']), True) != drafts[number]:
                            preserved_drafts += 1
                        drafts.pop(number, None)
                    elif number in added_by_group:
                        # A clean form is a view of the submitted measurement,
                        # not a newer local edit. Advance it to the new acquisition.
                        incoming = drafts.get(number)
                        if incoming is None or not incoming[1]:
                            drafts[number] = (_measurement_draft(added_by_group[number]), False)
                    elif (local and not drafts[number][1]) or source_history[number] != combined_history[number]:
                        drafts.pop(number, None)
            appended_groups = {r.group_number for r in added}
            finals = {}
            for text, final in job.get('finals', {}).items():
                number = int(text)
                local = db.execute('SELECT 1 FROM confirmations WHERE task_id=? AND group_id=?',
                                   (task['id'], number)).fetchone() if task else None
                if local and number not in appended_groups:
                    continue
                # An equal signature is not an equal acquisition occurrence.
                # A source cannot acknowledge additional local repeats it never saw.
                if not task or source_history[number] == combined_history[number]:
                    finals[number] = final
            changed = (not task or bool(added or drafts or finals)
                       or not _same(current, merged))
            plans.append(dict(task=task, completed=False, batch=merged, job=job, added=added,
                              drafts=drafts, finals=finals, clear_finals=appended_groups,
                              selected=production['positions'].get(batch.identity, group_ids(batch)[0]),
                              changed=changed))
        except ValueError as exc:
            conflicts.append(f'{batch.identity}: {exc}')
    return plans, conflicts, preserved_drafts


def preview_record(path, store, cancel=None):
    """Return {path,digest,state,summary,conflicts}; no database or source writes.

    The additional private _source_bytes key must travel with the preview.
    Conflicts are human-readable blocking messages; cancellation raises
    ImportCancelled. Malformed files raise ValueError.
    """
    path = str(Path(path).resolve())
    raw = _read(path, cancel)
    digest = hashlib.sha256(raw).hexdigest()
    state = _load(raw, cancel)
    with store._connection() as db:
        imported = db.execute('SELECT 1 FROM imports WHERE digest=?', (digest,)).fetchone() is not None
        plans, conflicts, retained = ([], [], 0) if imported else _plans(db, store, state, cancel)
    added = sum(len(p['added']) for p in plans)
    summary = dict(tasks=len(state['batches']), groups=sum(len(b.groups) for b in state['batches']),
                   measurements=len(state['records']),
                   drafts=sum(len(v) for v in state['drafts'].values()),
                   templates=len(state.get('production', {}).get('templates', {})),
                   added_tasks=sum(p['task'] is None for p in plans), added_measurements=added,
                   skipped=len(state['records']) - added, preserved_drafts=retained,
                   already_imported=imported)
    _check_cancel(cancel)
    return dict(path=path, digest=digest, state=state, summary=summary, conflicts=conflicts,
                _source_bytes=raw)


def _import_templates(db, store, production, cancel):
    result = {}
    for name, original in production['templates'].items():
        _check_cancel(cancel)
        value = _template(original)
        rows = db.execute('SELECT * FROM templates WHERE name=? ORDER BY version DESC', (name,)).fetchall()
        for row in rows:
            known = store._get(db, row['payload'])
            known_settings = {'anchor_group': gt.ANCHOR_GROUP, **known['settings']}
            if (row['state'] == '已发布' and known_settings == value['settings']
                    and known['layout'] == value['layout']
                    and _same(replace(known['standard'], input_file=None), value['standard'])):
                result[name] = (row['id'], f'{name} v{row["version"]}')
                break
        else:
            version = max((row['version'] for row in rows), default=0) + 1
            identity = uuid.uuid4().hex
            db.execute('INSERT INTO templates VALUES(?,?,?,?,?,?)',
                       (identity, name, version, '已发布', store._put(db, value), now()))
            result[name] = (identity, f'{name} v{version}')
    return result


def import_preview(store, preview, cancel=None):
    """Commit one verified preview in one transaction, or roll back everything."""
    _check_cancel(cancel)
    try:
        raw = preview['_source_bytes']
        path, digest = preview['path'], preview['digest']
        if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('导入预览无效，请重新预览。')
    except (KeyError, TypeError) as exc:
        raise ValueError('请传入 preview_record 返回的完整预览。') from exc
    if hashlib.sha256(_read(path, cancel)).hexdigest() != digest:
        raise ValueError('源文件已改变，请重新预览；未导入任何记录。')
    state = _load(raw, cancel)
    _check_cancel(cancel)
    result = dict(added_tasks=0, added_measurements=0, skipped=len(state['records']))
    with store._connection(write=True) as db:
        _check_cancel(cancel)
        if db.execute('SELECT 1 FROM imports WHERE digest=?', (digest,)).fetchone():
            return result
        plans, conflicts, _ = _plans(db, store, state, cancel)
        if conflicts:
            raise ValueError('\n'.join(conflicts))
        production = state.get('production', empty_production())
        templates = _import_templates(db, store, production, cancel)
        task_ids = {}
        for plan in plans:
            _check_cancel(cancel)
            task = plan['task']
            if plan['completed']:
                task_ids[task['batch_id']] = task['id']
                continue
            batch, job = plan['batch'], plan['job']
            identity = task['id'] if task else uuid.uuid4().hex
            task_ids[batch.identity] = identity
            if not task:
                stamp = now()
                template_id, template_name = templates.get(job.get('template'), (None, job.get('template', '')))
                device = job.get('device', '').strip() or '未绑定设备'
                run = db.execute('SELECT COALESCE(MAX(run_number),0)+1 FROM tasks WHERE device=?',
                                 (device,)).fetchone()[0]
                db.execute("""INSERT INTO tasks(
                    id,device,product,work_order,operator,template_id,template,run_number,
                    status,created_at,updated_at,batch_id,batch_payload,preparation,selected_group,resume_required)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)""",
                           (identity, device, job.get('product', ''), job.get('work_order', ''),
                            job.get('operator', ''), template_id, template_name, run, '调测中',
                            batch.created_at, stamp, batch.identity, store._put(db, batch),
                            _json(_preparation(batch_inputs(batch, legacy_defaults()))), plan['selected']))
                if 'chassis' in job:
                    db.execute('INSERT INTO task_chassis VALUES (?,?)', (identity, job['chassis']))
                result['added_tasks'] += 1
            elif plan['changed']:
                db.execute('UPDATE tasks SET batch_payload=?,resume_required=1 WHERE id=?',
                           (store._put(db, batch), identity))
            for record in plan['added']:
                _check_cancel(cancel)
                comparison = record.comparison
                event_id = uuid.uuid4().hex
                db.execute("""INSERT INTO measurements(
                    id,task_id,group_id,payload,signature,created_at,overlap,rmse,comparable)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                           (event_id, identity, record.group_number, store._put(db, record),
                            record_signature(record), record.created_at,
                            comparison.overlap if comparison else None,
                            comparison.relative_rmse if comparison else None, int(comparison is not None)))
                store._index_source(db, event_id, identity, record)
                result['added_measurements'] += 1
            for number in plan['clear_finals']:
                db.execute('DELETE FROM confirmations WHERE task_id=? AND group_id=?', (identity, number))
            for number, final in plan['finals'].items():
                db.execute('INSERT INTO confirmations VALUES(?,?,?,?)',
                           (identity, number, final['record'], final['confirmed_at']))
            for number, (value, pending) in plan['drafts'].items():
                db.execute('INSERT OR REPLACE INTO drafts VALUES(?,?,?,?)', (identity, number, _json(value), int(pending)))
            if plan['changed']:
                store._touch(db, identity)
                store._event(db, identity, '导入历史记录', {'digest': digest, 'source': str(path)})
        _check_cancel(cancel)
        # Also retain no-batch/next-device inputs. Never replace an earlier draft
        # or copy it automatically into an unrelated running device task.
        row = db.execute('SELECT value FROM preferences WHERE key=?', (IMPORT_RECOVERY_KEY,)).fetchone()
        recovery = json.loads(row[0]) if row else []
        template_id = templates.get(production['draft'].get('template'), (None, ''))[0]
        recovery.append(dict(path=str(path), digest=digest, inputs=state['inputs'],
                             preparation=_preparation(state['inputs']), job=production['draft'],
                             template_id=template_id, selected_batch=production['selected'],
                             task_ids=task_ids))
        db.execute('INSERT OR REPLACE INTO preferences VALUES(?,?)', (IMPORT_RECOVERY_KEY, _json(recovery)))
        db.execute('INSERT INTO imports VALUES(?,?,?)', (digest, str(path), now()))
        result['skipped'] -= result['added_measurements']
        # Cover changes while validation/import was running as well as changes
        # since preview. Even these late failures roll back blobs and recovery.
        if hashlib.sha256(_read(path, cancel)).hexdigest() != digest:
            raise ValueError('源文件已改变，请重新预览；未导入任何记录。')
        _check_cancel(cancel)
    return result


preview = preview_record
commit_preview = import_preview
