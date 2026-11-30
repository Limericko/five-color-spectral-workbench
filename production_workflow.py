"""Device identity, operator approvals and templates; never infer product acceptance."""
from datetime import datetime
import re
from copy import deepcopy

from session_store import record_signature
from custom_groups import group_ids, display_number


JOB_FIELDS = ('device', 'product', 'work_order', 'operator', 'template')
TEMPLATE_FIELDS = ('transfer_mode', 'transfer_alignment_sample', 'transfer_method',
                   'transfer_output_targets', 'transfer_allow_low', 'transfer_minimum_overlap',
                   'transfer_standard_path', 'transfer_standard_column')


def empty_production():
    return dict(jobs={}, templates={}, draft={key: '' for key in JOB_FIELDS},
                positions={}, selected='')


def job_label(job):
    value = job.get('device') or '未绑定设备'
    return value if len(value) <= 28 else value[:25] + '…'


def group_records(batch, records):
    result = {n: [] for n in group_ids(batch)}
    for record in records:
        if record.batch_id == batch.identity:
            result[record.group_number].append(record)
    return result


def current_measurement(batch, number, records, *, with_token=False):
    rows = records.get(number, ())
    if rows:
        record = rows[-1]
        return (record.measured, record.actual_levels, record.comparison,
                record_signature(record) if with_token else '')
    if number == batch.anchor_group:
        return batch.anchor_measured, batch.anchor_levels, batch.anchor_comparison, 'anchor'
    return None, (), None, ''


def group_status(batch, number, records, job):
    final = job.get('finals', {}).get(str(number))
    measured, actual, comparison, token = current_measurement(batch, number, records, with_token=bool(final))
    if measured is None:
        return '未测'
    if comparison is None:
        return '需复测'
    if final and final['record'] == token and str(number) not in job.get('pending', ()):
        return '已确认'
    return '待复核' if final else '待确认'


def confirm_group(batch, number, records, job):
    if not job.get('device', '').strip():
        raise ValueError('请先填写设备编号。')
    measured, actual, comparison, token = current_measurement(batch, number, records, with_token=True)
    if measured is None or comparison is None:
        raise ValueError('请先保存本组可比较的实测。')
    if str(number) in job.get('pending', ()):
        raise ValueError('本组输入已修改，请先保存并比较。')
    updated = deepcopy(job)
    updated.setdefault('finals', {})[str(number)] = dict(
        record=token, confirmed_at=datetime.now().isoformat(timespec='seconds'))
    return updated


def final_selection(batch, records, job):
    grouped = group_records(batch, records)
    unfinished = [n for n in grouped if group_status(batch, n, grouped, job) != '已确认']
    if not job.get('device') or unfinished:
        raise ValueError('尚未确认：' + '、'.join(str(display_number(batch,n)) for n in unfinished)
                         if unfinished else '请填写设备编号。')
    return tuple(rows[-1] for rows in grouped.values() if rows)


def parse_level_paste(text):
    """Read labelled levels or an R/A/G/B/UV row; return canonical A/R/G/B/UV."""
    from calibration_groups import DISPLAY_ALIASES, GROUP_CHANNELS
    cleaned = text.strip()
    if not cleaned:
        raise ValueError('剪贴板没有档位。')
    if re.fullmatch(r'\d+(?:[\s,，;；/、]+\d+){4}', cleaned):
        mapping = dict(zip(DISPLAY_ALIASES, re.split(r'[\s,，;；/、]+', cleaned)))
    else:
        aliases = {'A': 'A', '橙': 'A', '橙光': 'A', 'R': 'R', '红': 'R', '红光': 'R',
                   'G': 'G', '绿': 'G', '绿光': 'G', 'B': 'B', '蓝': 'B', '蓝光': 'B',
                   'UV': 'UV', '紫': 'UV', '紫光': 'UV'}
        pairs = re.findall(r'(UV|A|R|G|B|橙光?|红光?|绿光?|蓝光?|紫光?)\s*[:：=\t ]+\s*(\d+)',
                           cleaned.upper())
        rest = re.sub(r'(UV|A|R|G|B|橙光?|红光?|绿光?|蓝光?|紫光?)\s*[:：=\t ]+\s*\d+',
                      '', cleaned.upper()).strip(' \t\r\n,，;；/、')
        if rest or len(pairs) != 5:
            raise ValueError('请粘贴五路带通道名的档位，或按 R/A/G/B/UV 顺序粘贴五个数值。')
        mapping = {}
        for alias, value in pairs:
            key = aliases[alias]
            if key in mapping:
                raise ValueError(f'{key}重复，请核对五路档位。')
            mapping[key] = value
    from group_transfer import parse_levels
    return parse_levels([mapping[alias] for _, alias, _, _ in GROUP_CHANNELS])


def validate_production(state, batch_ids, api, groups_by_batch=None):
    if not isinstance(state, dict) or set(state) != set(empty_production()):
        raise ValueError('生产任务记录格式无效。')
    if not all(isinstance(state[k], dict) for k in ('jobs', 'templates', 'draft', 'positions')):
        raise ValueError('生产任务内容无效。')
    if not isinstance(state['selected'], str) or (state['selected'] and state['selected'] not in batch_ids):
        raise ValueError('当前设备任务不存在。')
    if set(state['draft']) != set(JOB_FIELDS) or any(
            not isinstance(v, str) or len(v) > 120 for v in state['draft'].values()):
        raise ValueError('设备任务草稿无效。')
    for identity, job in state['jobs'].items():
        if identity not in batch_ids or not isinstance(job, dict):
            raise ValueError('设备任务引用了不存在的批次。')
        if any(not isinstance(job.get(k, ''), str) or len(job.get(k, '')) > 120 for k in (*JOB_FIELDS, 'chassis')):
            raise ValueError('设备任务字段过长或格式无效。')
        if not isinstance(job.get('finals', {}), dict):
            raise ValueError('最终确认记录无效。')
        valid_groups = set((groups_by_batch or {}).get(identity, range(1,12)))
        for number, final in job.get('finals', {}).items():
            if number not in {str(i) for i in valid_groups} or not isinstance(final, dict):
                raise ValueError('最终确认组号无效。')
            token = final.get('record')
            if not isinstance(token, str) or not (token == 'anchor' or re.fullmatch('[0-9a-f]{64}', token)):
                raise ValueError('最终确认记录无效。')
            if not isinstance(final.get('confirmed_at'), str):
                raise ValueError('最终确认时间无效。')
        if not isinstance(job.get('pending', []), list) or any(
                n not in {str(i) for i in valid_groups} for n in job.get('pending', [])):
            raise ValueError('待保存组号无效。')
    if any(k not in batch_ids or type(v) is not int or v not in (
            groups_by_batch or {}).get(k, range(1,12)) for k, v in state['positions'].items()):
        raise ValueError('任务断点无效。')
    for name, template in state['templates'].items():
        if not isinstance(name, str) or not name.strip() or len(name) > 120 or not isinstance(template, dict) or not isinstance(
                template.get('standard'), api.Spectrum) or not isinstance(template.get('settings'), dict):
            raise ValueError('产品模板无效。')
        settings = template['settings']
        if 'layout' in template:
            from custom_groups import validate_layout
            validate_layout(template['layout'])
        if set(settings) != set(TEMPLATE_FIELDS) or any(
                type(v) is not (bool if k == 'transfer_allow_low' else str) for k, v in settings.items()):
            raise ValueError('产品模板参数无效。')
        spectrum = template['standard']
        import numpy as np
        x, y = np.asarray(spectrum.wavelengths), np.asarray(spectrum.intensities)
        if (x.ndim != 1 or y.shape != x.shape or x.size < 2 or
                not np.all(np.isfinite(x)) or not np.all(np.isfinite(y)) or
                not np.all(np.diff(x) > 0)):
            raise ValueError('产品模板标准光谱无效。')
