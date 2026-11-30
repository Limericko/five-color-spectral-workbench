"""Versioned, atomic local sessions. No executable serialization or dynamic imports."""
from dataclasses import fields, is_dataclass
from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile

import numpy as np

SCHEMA = 5
MAX_BYTES = 128 * 1024 * 1024


def _types(api):
    from runtime_support import FileSnapshot
    from group_transfer import (Comparison, TransferChannel, TransferGroup,
                                TransferBatch, TransferMeasurement)
    from group_optimization import OptimizationInfo,GroupFit,Refinement
    return {cls.__name__: cls for cls in (
        FileSnapshot, api.Spectrum, api.CalibrationCurve, Comparison, TransferChannel,
        TransferGroup, TransferBatch, TransferMeasurement,OptimizationInfo,GroupFit,Refinement)}


def encode(value):
    if is_dataclass(value):
        return {'type': type(value).__name__,
                'fields': {f.name: encode(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, np.ndarray):
        return {'array': value.tolist()}
    if isinstance(value, tuple):
        return {'tuple': [encode(v) for v in value]}
    if isinstance(value, list):
        return [encode(v) for v in value]
    if isinstance(value, dict):
        return {'map': [[encode(k), encode(v)] for k, v in value.items()]}
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise ValueError(f'不支持的会话数据：{type(value).__name__}')


def decode(value, api, schema=SCHEMA):
    from group_transfer import ANCHOR_GROUP
    types = _types(api)
    field_names = {name: {f.name for f in fields(cls)} for name, cls in types.items()}

    def visit(item):
        if isinstance(item, list):
            return [visit(v) for v in item]
        if not isinstance(item, dict):
            return item
        if set(item) == {'type', 'fields'} and item['type'] in types:
            cls = types[item['type']]
            values = dict(item['fields'])
            if item['type'] == 'TransferBatch':
                values.setdefault('anchor_group', ANCHOR_GROUP)
            if schema < 5 and item['type'] == 'TransferGroup':
                values.setdefault('custom_identity', '')
            if schema == 1:
                if item['type'] == 'TransferGroup':
                    values.setdefault('optimization',None)
                if item['type'] == 'TransferBatch':
                    values.setdefault('optimization',None)
                    values.setdefault('refinements',{'tuple':[]})
            if schema in (1, 2):
                if item['type'] == 'OptimizationInfo':
                    values.setdefault('fixed_orange', {'tuple': []})
                if item['type'] == 'GroupFit':
                    values.setdefault('fixed_orange', None)
            if set(values) != field_names[item['type']]:
                raise ValueError('会话字段不完整或版本不兼容。')
            return cls(**{k: visit(v) for k, v in values.items()})
        if set(item) == {'array'}:
            array = np.array(item['array'], dtype=float)
            if array.ndim != 1 or not np.all(np.isfinite(array)):
                raise ValueError('会话光谱数据无效。')
            array.setflags(write=False)
            return array
        if set(item) == {'tuple'}:
            values = item['tuple']
            # Old archives sometimes encode wavelength vectors as numeric tuples.
            if all(type(v) in (float, int, str, bool, type(None)) for v in values):
                return tuple(values)
            return tuple(visit(v) for v in values)
        if set(item) == {'map'}:
            return {visit(k): visit(v) for k, v in item['map']}
        raise ValueError('会话包含未知数据类型。')

    return visit(value)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def save_session(path, state):
    """An unsuccessful write leaves the last complete file intact."""
    path = Path(path)
    payload = encode(state)
    payload_json = _json(payload)
    digest = hashlib.sha256(payload_json.encode('utf-8')).hexdigest()
    header = _json(dict(schema=SCHEMA, saved_at=datetime.now().isoformat(timespec='seconds'),
                       sha256=digest))
    document = header[:-1] + ',"payload":' + payload_json + '}'
    if len(document.encode('utf-8')) > MAX_BYTES:
        raise ValueError('会话超过128MB，请先导出记录并开始新的工作会话。')
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.saving_', suffix='.tmp', delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(document)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_session(path, api):
    try:
        with Path(path).open('rb') as handle:
            raw = handle.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('会话超过128MB限制。')
        doc = json.loads(raw, parse_constant=lambda v: (_ for _ in ()).throw(ValueError(v)))
        return load_document(doc, api)
    except (KeyError, TypeError, AttributeError, RecursionError, UnicodeError) as exc:
        raise ValueError('会话格式无效或不完整；原文件已保留。') from exc


def load_document(doc, api):
    """Validate an already parsed document; import must not read/decode JSON twice."""
    try:
        if doc['schema'] not in (1,2,3,4,SCHEMA):
            raise ValueError('会话版本不兼容，请使用保存该会话的程序版本。')
        digest = hashlib.sha256(_json(doc['payload']).encode('utf-8')).hexdigest()
        if digest != doc['sha256']:
            raise ValueError('会话校验失败，文件可能损坏；原文件已保留。')
        state = decode(doc['payload'], api,doc['schema'])
        if doc['schema'] == 1 and state.get('inputs'):
            from group_optimization import LEGACY,DEFAULT_TARGETS
            state['inputs'].update(transfer_method=LEGACY,transfer_output_targets=DEFAULT_TARGETS,
                                   transfer_allow_low=False,transfer_minimum_overlap='90')
        validate_state(state, api)
        return state
    except (KeyError, TypeError, AttributeError, RecursionError, UnicodeError) as exc:
        raise ValueError('会话格式无效或不完整；原文件已保留。') from exc


def additional_records(existing, incoming):
    """Merge repeated recovery snapshots, retaining distinct repeated measurements."""
    if not existing:
        return tuple(incoming)
    counts = Counter(record_signature(r) for r in existing)
    added = []
    for record in incoming:
        key = record_signature(record)
        if counts[key]:
            counts[key] -= 1
        else:
            added.append(record)
    return tuple(added)


def record_signature(record):
    """Stable record identity without converting full spectra into JSON strings."""
    digest = hashlib.sha256()
    def visit(value):
        if is_dataclass(value):
            digest.update(type(value).__name__.encode('ascii'))
            for field in fields(value):
                digest.update(field.name.encode('ascii'))
                visit(getattr(value, field.name))
        elif isinstance(value, np.ndarray):
            digest.update(b'[')
            if value.size:
                array = np.asarray(value, dtype='<f8').copy()
                array[array == 0] = 0
                digest.update(b'n' + len(array).to_bytes(8, 'little') + array.tobytes())
            digest.update(b']')
        elif isinstance(value, (tuple, list)):
            digest.update(b'[')
            if value and all(type(v) in (int, float) for v in value):
                array = np.asarray(value, dtype='<f8').copy()
                array[array == 0] = 0  # normalize -0
                digest.update(b'n' + len(value).to_bytes(8, 'little') + array.tobytes())
            else:
                for item in value:
                    visit(item)
            digest.update(b']')
        else:
            raw = _json(value).encode('utf-8')
            digest.update(len(raw).to_bytes(8, 'little') + raw)
    visit(record)
    return digest.hexdigest()


def validate_state(state, api):
    from group_transfer import TransferBatch, TransferMeasurement, Comparison, MATCH_MODES, parse_levels
    from group_optimization import (OptimizationInfo,GroupFit,Refinement,parse_targets,
                                    FIXED_A,OPTIMIZED,orange_ladder)
    if not isinstance(state, dict) or set(state) not in (
            {'inputs', 'batches', 'records', 'drafts'},
            {'inputs', 'batches', 'records', 'drafts', 'production'}):
        raise ValueError('会话结构无效。')
    if not isinstance(state['inputs'], dict) or not isinstance(state['drafts'], dict):
        raise ValueError('会话输入无效。')
    batches = state['batches']
    if not isinstance(batches, tuple) or not isinstance(state['records'], tuple):
        raise ValueError('会话记录结构无效。')
    ids = set()
    from custom_groups import group_ids, validate_order, BASE_IDS
    groups_by_batch = {}
    for batch in batches:
        if not isinstance(batch, TransferBatch) or batch.identity in ids or batch.mode not in MATCH_MODES:
            raise ValueError('会话批次无效或重复。')
        ids.add(batch.identity)
        validate_order(batch.groups)
        groups_by_batch[batch.identity] = group_ids(batch)
        if not isinstance(batch.standard, api.Spectrum) or not isinstance(batch.anchor_measured, api.Spectrum):
            raise ValueError('会话缺少基准光谱。')
        if not isinstance(batch.anchor_comparison, Comparison):
            raise ValueError('会话缺少基准比较。')
        parse_levels(batch.anchor_levels)
        if batch.optimization is not None:
            if not isinstance(batch.optimization,OptimizationInfo):
                raise ValueError('会话优化信息无效。')
            if batch.optimization.method == FIXED_A:
                if (batch.optimization.targets or
                        batch.optimization.fixed_orange != orange_ladder(batch.anchor_levels, batch.anchor_group)):
                    raise ValueError('会话固定橙光档位表无效。')
            elif batch.optimization.method == OPTIMIZED and not batch.optimization.fixed_orange:
                parse_targets(','.join(map(str,batch.optimization.targets)), batch.anchor_group)
            else:
                raise ValueError('会话优化方法无效。')
            if (len(batch.optimization.gains)!=5 or not all(
                    isinstance(v,(int,float)) and np.isfinite(v) and v>0 for v in batch.optimization.gains)):
                raise ValueError('会话模型修正系数无效。')
        if not isinstance(batch.refinements,tuple):
            raise ValueError('会话调优历史无效。')
        for result in batch.refinements:
            if not isinstance(result,Refinement) or result.group_number not in groups_by_batch[batch.identity]:
                raise ValueError('会话调优组号无效。')
            parse_levels(result.actual_levels)
            parse_levels(result.suggested_levels)
            if not isinstance(result.measured,api.Spectrum) or not isinstance(result.predicted,api.Spectrum):
                raise ValueError('会话调优光谱缺失。')
        from calibration_groups import GROUP_CHANNELS
        keys = tuple(c[0] for c in GROUP_CHANNELS)
        if tuple(k for k, _ in batch.curves) != keys:
            raise ValueError('会话标定通道不完整。')
        for group in batch.groups:
            if group.optimization is not None:
                f = group.optimization
                if (not isinstance(f,GroupFit) or type(f.acceptable) is not bool or
                        not np.isfinite(f.predicted_output) or f.predicted_output<0):
                    raise ValueError('会话组输出约束无效。')
                if group.number not in BASE_IDS:
                    if (f.target_output is not None or type(f.fixed_orange) is not int or
                            not 0 <= f.fixed_orange <= 4095 or group.channels[0].suggested != f.fixed_orange):
                        raise ValueError('自定义组固定橙光无效。')
                elif batch.optimization is None:
                    raise ValueError('会话缺少优化方法。')
                elif batch.optimization.method == FIXED_A:
                    if (f.target_output is not None or type(f.fixed_orange) is not int or
                            f.fixed_orange != batch.optimization.fixed_orange[group.number-1] or
                            group.channels[0].suggested != f.fixed_orange):
                        raise ValueError('会话固定橙光与建议档位不一致。')
                elif (f.fixed_orange is not None or f.target_output is None or
                      not np.isfinite(f.target_output) or f.target_output <= 0):
                    raise ValueError('会话相对输出目标无效。')
            if tuple(c.key for c in group.channels) != keys:
                raise ValueError('会话通道顺序无效。')
            for c in group.channels:
                if c.suggested is not None and (type(c.suggested) is not int or not 0 <= c.suggested <= 4095):
                    raise ValueError('会话建议档位无效。')
            if group.predicted is not None and not isinstance(group.predicted, api.Spectrum):
                raise ValueError('会话预测光谱无效。')
            for comparison in (group.shape_comparison, batch.anchor_comparison):
                if comparison is None:
                    continue
                if not isinstance(comparison, Comparison) or comparison.mode not in MATCH_MODES:
                    raise ValueError('会话比较数据无效。')
                api.quadrature_weights(comparison.wavelengths)
                if (comparison.reference.shape != comparison.wavelengths.shape
                        or comparison.candidate.shape != comparison.wavelengths.shape
                        or np.any(comparison.reference < 0) or np.any(comparison.candidate < 0)):
                    raise ValueError('会话比较光谱无效。')
        for _, curve in batch.curves:
            if not isinstance(curve, api.CalibrationCurve):
                raise ValueError('会话标定无效。')
            api.validate_calibration_levels(curve.column_levels)
            if len(curve.spectra) != len(curve.column_levels):
                raise ValueError('会话标定光谱缺失。')
    for record in state['records']:
        if (not isinstance(record, TransferMeasurement) or record.batch_id not in ids
                or record.group_number not in groups_by_batch[record.batch_id]):
            raise ValueError('实测记录引用了不存在的批次或组号。')
        parse_levels(record.actual_levels)
        if not isinstance(record.measured, api.Spectrum):
            raise ValueError('会话实测光谱无效。')
    if 'production' in state:
        from production_workflow import validate_production
        validate_production(state['production'], ids, api, groups_by_batch)
