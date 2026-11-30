"""Read versioned sessions or historical JSON exports; never execute file content."""
from dataclasses import fields
import json
from pathlib import Path

from calibration_groups import GROUP_CHANNELS
import group_transfer as gt
from group_optimization import OptimizationInfo, GroupFit, Refinement, LEGACY, DEFAULT_TARGETS, rebase_targets
from runtime_support import FileSnapshot
from session_store import MAX_BYTES, load_document, validate_state


def session_files(folder, exclude=None):
    """Last save time, not instance start time (long-running instances save later)."""
    candidates = []
    for path in Path(folder).glob('*.json'):
        try:
            if path != exclude:
                candidates.append((path.stat().st_mtime_ns, path.name, path))
        except OSError:
            continue
    return [p for _, _, p in sorted(candidates, reverse=True)]


def has_work(state):
    production = state.get('production', {})
    if production.get('templates') or production.get('draft', {}).get('device'):
        return True
    if state['batches'] or state['records'] or state['drafts']:
        return True
    inputs = state['inputs']
    if inputs.get('calibration_paths'):
        return True
    for key, value in inputs.items():
        if value and (key.startswith(('actual_level_vars.', 'transfer_anchor_levels.',
                                      'calibration_mapping_vars.')) or key in (
                'measured_path', 'transfer_anchor_path', 'measured_column_var',
                'target_column_var', 'transfer_anchor_column','transfer_standard_column',
                'calibration_levels_var')):
            return True
    for key, default in (('allow_unit_mismatch_var',False),('transfer_allow_low',False),
                         ('transfer_mode',gt.MATLAB_MODE),
                         ('transfer_alignment_sample','299'),('transfer_minimum_overlap','90'),
                         ('transfer_output_targets',DEFAULT_TARGETS)):
        if key in inputs and inputs[key] != default:
            return True
    # An old empty launch only contained bundled example paths.
    for key, suffix in (('combined_path','/data/base_source/5LED02.csv'),
                        ('target_path','/data/Target/MP400A光源950-4-104930.csv'),
                        ('transfer_standard_path','/data/Target/MP400A光源950-4-104930.csv')):
        value = inputs.get(key, '').replace('\\','/')
        if value and not value.endswith(suffix):
            return True
    return False


def load_record(path, api, default_inputs):
    """Session checksums remain mandatory; archive conversion is a fixed field mapping."""
    try:
        with Path(path).open('rb') as handle:
            raw = handle.read(MAX_BYTES+1)
        if len(raw) > MAX_BYTES:
            raise ValueError('记录超过128MB限制。')
        doc = json.loads(raw, parse_constant=lambda v: (_ for _ in ()).throw(ValueError(v)))
        if not isinstance(doc, dict):
            raise ValueError('记录格式无效。')
        if 'schema' in doc:
            return load_document(doc, api)
        if not isinstance(doc.get('batches'), list) or not doc['batches']:
            raise ValueError('请选择会话备份或十一组导出的“完整记录.json”。')
        return _archive_state(doc, api, default_inputs)
    except (KeyError, TypeError, AttributeError, IndexError, RecursionError) as exc:
        raise ValueError('记录格式无效或内容不完整，原文件未修改。') from exc


def _archive_state(doc, api, defaults):
    def spectrum(value):
        if value is None:
            return None
        source = value.get('source')
        return api.Spectrum(value['wavelengths'], value['intensities'], value.get('name',''),
            value.get('unit',''), tuple(tuple(v) for v in value.get('metadata',())),
            tuple(value.get('warnings',())), FileSnapshot(**source) if source else None)

    def comparison(value):
        if value is None:
            return None
        kwargs = dict(value)
        for key in ('wavelengths','reference','candidate'):
            kwargs[key] = gt.frozen_array(kwargs[key])
        return gt.Comparison(**kwargs)

    def info(value, cls):
        if value is None:
            return None
        kwargs = dict(value)
        for key in ('targets','gains','notes','fixed_orange'):
            if key in kwargs and isinstance(kwargs[key],list):
                kwargs[key] = tuple(kwargs[key])
        if set(kwargs)-{f.name for f in fields(cls)}:
            raise ValueError('优化记录包含未知字段。')
        return cls(**kwargs)

    batches, records, drafts = [], [], {}
    for item in doc['batches']:
        standard, anchor = spectrum(item['standard']), spectrum(item['anchor_measured'])
        curves = []
        for key,_,_,_ in GROUP_CHANNELS:
            c = item['calibration'][key]
            spectra = tuple(spectrum(s) for s in c['spectra'])
            source = next((s.input_file for s in spectra if s.input_file),None)
            curves.append((key,api.CalibrationCurve(
                tuple(tuple(p) for p in c['points']), source, tuple(c['levels']),
                '历史导出记录', spectra[0].unit if spectra else '', spectra=spectra,
                response_error=c.get('response_error',''))))
        groups = tuple(gt.TransferGroup(g['number'],
            tuple(gt.TransferChannel(**c) for c in g['channels']),spectrum(g.get('predicted')),
            g.get('model_note',''),g.get('output_scale',1.),
            comparison(g.get('shape_comparison')),info(g.get('optimization'),GroupFit),
            g.get('custom_identity',''))
            for g in item['groups'])
        refinements = tuple(Refinement(r['identity'],r['group'],r['time'],
            tuple(r['actual_levels']),tuple(r['suggested_levels']),spectrum(r['measured']),
            spectrum(r['predicted']),comparison(r['before']),comparison(r['after']),
            r['fit_error_percent'],r['output_change_percent'],r['improved'],tuple(r['notes']))
            for r in item.get('refinements',()))
        snapshots = tuple(dict.fromkeys(s.input_file for s in
            (standard,anchor,*(s for _,c in curves for s in c.spectra)) if s.input_file))
        batch = gt.TransferBatch(item['identity'],item['created_at'],item['mode'],
            tuple(item['anchor_levels']),standard,anchor,comparison(item['anchor_comparison']),
            tuple(curves),groups,snapshots,info(item.get('optimization'),OptimizationInfo),refinements,
            anchor_group=item.get('anchor_group', gt.ANCHOR_GROUP))
        batches.append(batch)
        drafts[batch.identity] = {}
        for r in item['measurements']:
            measured = spectrum(r['measured'])
            record = gt.TransferMeasurement(batch.identity,r['group'],tuple(r['actual_levels']),
                measured,r['time'],comparison(r.get('comparison')),r.get('note',''),
                r.get('follows_suggestion',False))
            records.append(record)
            drafts[batch.identity][record.group_number] = (
                measured.input_file.path if measured.input_file else '',
                dict(measured.metadata).get('选择的强度列',''),
                tuple(str(v) for v in record.actual_levels))
    if 'drafts' in doc:
        from session_store import decode
        for identity, values in decode(doc['drafts'], api).items():
            drafts[identity].update(values)
    inputs = batch_inputs(batches[-1], defaults)
    state = dict(inputs=inputs,batches=tuple(batches),records=tuple(records),drafts=drafts)
    if 'production' in doc:
        from session_store import decode
        state['production'] = decode(doc['production'], api)
    validate_state(state,api)
    return state


def batch_inputs(batch, defaults):
    """Describe the selected batch, never the unrelated latest restored form."""
    inputs = dict(defaults)
    inputs['calibration_paths'] = {k:c.input_file.path for k,c in batch.curves if c.input_file}
    for k,c in batch.curves:
        inputs[f'calibration_mapping_vars.{k}'] = ','.join(map(str,c.column_levels))
    for (key,_,_,_), level in zip(GROUP_CHANNELS,batch.anchor_levels):
        inputs[f'transfer_anchor_levels.{key}'] = str(level)
    for prefix,s in (('transfer_standard',batch.standard),('transfer_anchor',batch.anchor_measured)):
        inputs[prefix+'_path'] = s.input_file.path if s.input_file else ''
        inputs[prefix+'_column'] = dict(s.metadata).get('选择的强度列','')
    if 'transfer_anchor_group' in defaults:
        inputs['transfer_anchor_group'] = batch.anchor_group
    inputs['transfer_mode'] = batch.mode
    inputs['transfer_alignment_sample'] = str(batch.anchor_comparison.alignment_sample or 299)
    inputs['transfer_method'] = batch.optimization.method if batch.optimization else LEGACY
    inputs['transfer_output_targets'] = (','.join(map(str,batch.optimization.targets))
        if batch.optimization and batch.optimization.targets else rebase_targets(DEFAULT_TARGETS, batch.anchor_group))
    inputs['transfer_allow_low'] = batch.optimization.allow_low if batch.optimization else False
    inputs['transfer_minimum_overlap'] = str(batch.optimization.minimum_overlap if batch.optimization else 90)
    return inputs
