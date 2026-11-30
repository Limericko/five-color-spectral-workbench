"""Read measured spectra and their paired green PWM from workbench exports."""
import csv
from dataclasses import dataclass
from pathlib import Path
import re

import spectral_core as api
from custom_groups import display_number, group_ids
from production_service import _require_acquisition, legacy_defaults, load_spectrum


@dataclass
class Reading:
    name: str
    spectrum: object
    source: str
    current: str = ''
    error: str = ''
    previous: tuple | None = None
    peaks: object = None
    suggestion: int | None = None
    note: str = ''
    original_source: str = ''
    history_key: tuple = ()
    missing_file: tuple = ()
    levels: tuple = ()
    device: str = ''

    def __post_init__(self):
        self.original_source = self.source


def _backup(path):
    from session_import import load_record
    state = load_record(path, api, legacy_defaults())
    latest = {(r.batch_id, r.group_number): r for r in state['records']}
    rows = []
    for index, batch in enumerate(state['batches'], 1):
        job = (state.get('production') or {}).get('jobs', {}).get(batch.identity, {})
        for group in group_ids(batch):
            record = latest.get((batch.identity, group))
            if record is not None:
                spectrum, actual = record.measured, record.actual_levels
            elif group == batch.anchor_group:
                spectrum, actual = batch.anchor_measured, batch.anchor_levels
            else:
                continue
            number = display_number(batch, group)
            name = f'第{number}组'
            if len(state['batches']) > 1:
                name = f'批次{index} / {name}'
            rows.append(Reading(name, spectrum, f'{path.name} · {name}', str(actual[2]),
                                history_key=(str(path), batch.identity, group), levels=tuple(actual),
                                device=job.get('device', '')))
    return rows


def task_readings(store, task_id):
    batch = store.get_batch(task_id)
    if not batch:
        return []
    task = store.get_task(task_id)
    rows = []
    for group in group_ids(batch):
        record, token = store.latest_acquisition(task_id, group)
        if record is not None:
            spectrum, actual = record.measured, record.actual_levels
        elif token == 'anchor' and group == batch.anchor_group:
            spectrum, actual = batch.anchor_measured, batch.anchor_levels
        else:
            continue
        name = f'{task["device"]} · 第{task["run_number"]}轮 / 第{display_number(batch, group)}组'
        source = spectrum.input_file.path if spectrum.input_file else spectrum.name
        rows.append(Reading(name, spectrum, source, str(actual[2]) if actual[2] is not None else '',
                            history_key=(task_id, group, token), levels=tuple(actual), device=task['device']))
    return rows


def resolve_source(raw, report, directory=None):
    if not raw:
        raise ValueError('记录缺少实测源文件名')
    source = Path(raw)
    if directory:
        candidates = [Path(directory) / source.name]
    elif source.is_absolute() and source.is_file():
        return source
    else:
        local = source.name if source.is_absolute() else source
        candidates = [report.parent / local, report.parent.parent / local]
    found = {p.resolve() for p in candidates if p.is_file()}
    if len(found) > 1:
        raise ValueError(f'多处存在 {source.name}，请选择原始光谱目录')
    if not found:
        raise ValueError(f'找不到 {source.name}，请选择原始光谱目录')
    return found.pop()


def _load_row(row, directory=None):
    raw, col, report = row.missing_file
    try:
        path = resolve_source(raw, report, directory)
        spectrum = load_spectrum((path, col))
        _require_acquisition(spectrum, '历史组')
    except (ValueError, OSError) as exc:
        row.error = str(exc)
    else:
        row.spectrum = spectrum
        row.source = f'{path} [列{col or 1}]'
        row.error = ''
        row.missing_file = ()
    return row


def relink(rows, directory):
    from dataclasses import replace
    return [_load_row(replace(row), directory) for row in rows if row.missing_file]


def link_selected(row, selection):
    from dataclasses import replace
    raw, col = selection
    return _load_row(replace(row, missing_file=(raw, col, row.missing_file[2])))


def read_history_table(path):
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            with path.open(encoding=encoding, newline='') as handle:
                reader = csv.DictReader(handle)
                headers = set(reader.fieldnames or ())
                records = list(reader)
            return headers, records
        except UnicodeDecodeError:
            if encoding == 'gb18030':
                raise ValueError('无法识别旧表的文本编码')


def import_history(path):
    path = Path(path).resolve()
    if path.suffix.lower() == '.json':
        return _backup(path)
    headers, records = read_history_table(path)
    report = {'组', 'G实际', '实测源文件'} <= headers
    if not report and not {'组 / 文件', '实际 G', '实测来源'} <= headers:
        raise ValueError('请选择“十一组实测档位.csv”、逐组调绿峰结果表或完整记录 JSON')
    rows = []
    for i, record in enumerate(records, 1):
        col = (record.get('强度列号') or '').strip()
        if report:
            if record.get('记录来源') == '未实测':
                continue
            group = (record.get('组') or '').strip()
            name = f'第{group}组'
            actual = (record.get('G实际') or '').strip()
            raw = (record.get('实测源文件') or '').strip()
        else:
            name = (record.get('组 / 文件') or '').strip()
            actual = (record.get('实际 G') or '').strip()
            raw = (record.get('实测原文件') or record.get('实测来源') or '').strip()
            match = re.fullmatch(r'(.+) \[列(\d+)\]', raw)
            if match:
                raw, col = match.groups()
            elif not record.get('实测原文件'):
                raw = re.sub(r'^第\d+组 · ', '', raw)
        if actual and (not actual.isascii() or not actual.isdecimal() or int(actual) > 4095):
            raise ValueError(f'{name} 的实际 G 无效，请核对记录')
        levels = tuple(record.get(alias + '实际', '') for alias in ('A', 'R', 'G', 'B', 'UV'))
        row = Reading(name, None, raw, actual, history_key=(str(path), i), levels=levels,
                      device=record.get('光源编号') or record.get('设备编号', ''),
                      missing_file=(raw, col, path))
        rows.append(_load_row(row))
    return rows
