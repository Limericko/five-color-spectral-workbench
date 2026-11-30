"""Acquire one preparation input using the active LJX and running OHSP."""
import csv
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from time import monotonic
from uuid import uuid4

from calibration_groups import GROUP_CHANNELS
from group_transfer import parse_levels
import production_ohsp as ohsp
from production_light import level_frame, write_frame
from production_ohsp_menu import start_single_test
from spectral_core import load_calibration_csv, validate_calibration_levels


def calibration_steps(key, levels):
    if key in ('anchor', 'basis'):
        levels = parse_levels(levels)
        if key == 'anchor':
            return (levels,)
        if 0 in levels:
            raise ValueError('五色基底每路都需要非零档位。')
        return tuple(tuple(v if i == j else 0 for j, v in enumerate(levels)) for i in range(5))
    if key not in {channel for channel, *_ in GROUP_CHANNELS}:
        raise ValueError('未知的标定通道。')
    levels = validate_calibration_levels(levels)
    return tuple(tuple(level if channel == key else 0 for channel, *_ in GROUP_CHANNELS)
                 for level in levels)


def acquire(port, table, database, folder, key, levels, stop, progress, *, title='', metadata=(), pending=None, usb_port=None):
    from contextlib import nullcontext
    from production_usb import open_instrument
    connection = nullcontext(None) if usb_port is None else open_instrument(usb_port, stop)
    with connection as instrument:
        return _acquire(port, table, database, folder, key, levels, stop, progress,
                        title, metadata, pending, instrument)


def _acquire(port, table, database, folder, key, levels, stop, progress, title, metadata, pending, instrument):
    steps = calibration_steps(key, levels)
    frames = [level_frame(table, step) for step in steps]
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    spectra = []

    def check():
        if stop.is_set():
            raise ValueError('采集已停止。')

    def read_latest(deadline):
        while True:
            check()
            try:
                return ohsp.latest(database)
            except sqlite3.OperationalError as exc:
                if getattr(exc, 'sqlite_errorcode', None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                if monotonic() >= deadline:
                    raise ValueError('OHSP 临时库持续被占用，请稍后复测。') from exc
                stop.wait(.35)

    # Confirm that the input exists before changing any physical output.
    if instrument is None:
        pending = pending or ohsp.PendingTests()
        deadline = monotonic() + 120
        row = read_latest(deadline)
        if not pending.settled(database, row):
            progress(f'正在排除上次单测 · {database}。若已中止，请在 OHSP 手动单测一次。')
            while monotonic() < deadline:
                check()
                if pending.settled(database, read_latest(deadline)):
                    break
                stop.wait(.35)
            else:
                raise ValueError(ohsp.readback_timeout(database))
    for i, frame in enumerate(frames):
        check()
        progress(f'{i + 1}/{len(frames)} · {steps[i] if key == "anchor" else levels[i]} · 下发档位')
        write_frame(port, frame)
        stop.wait(.5)
        check()
        if instrument is not None:
            progress(f'{i + 1}/{len(frames)} · USB 光谱仪单测')
            row = instrument.measure()
        else:
            baseline = read_latest(monotonic() + 5)
            check()
            started = datetime.now()
            start_single_test(database)
            pending.started(database, baseline, started)
            progress(f'{i + 1}/{len(frames)} · 等候 OHSP 单测')
            deadline = monotonic() + 120
            while monotonic() < deadline:
                stop.wait(.35)
                check()
                row = read_latest(deadline)
                if pending.settled(database, row):
                    break
            else:
                raise ValueError(ohsp.readback_timeout(database))
        check()
        if key == 'anchor':
            return ohsp.export_csv(row, folder, title=title, metadata=metadata)
        spectra.append(ohsp.spectrum_values(row, allow_dark=key != 'basis' and levels[i] == 0))

    alias = '五色基底' if key == 'basis' else next(alias for channel, alias, *_ in GROUP_CHANNELS if channel == key)
    path = folder / f'{alias}_标定_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:12]}.csv'
    temp = None
    try:
        with NamedTemporaryFile(dir=folder, suffix='.csv', mode='w', encoding='utf-8-sig',
                                newline='', delete=False) as out:
            temp = Path(out.name)
            writer = csv.writer(out)
            writer.writerow(['来源', row.get('Source', 'OHSP 实测')])
            for name, value in row.get('Instrument', ()):
                if name != '仪器时间':
                    writer.writerow([name, value])
            writer.writerow(['采集类型', *(['五色基底' if key == 'basis' else '单路标定'] * len(steps))])
            for name, value in metadata:
                if not name.endswith('实际档位'):
                    writer.writerow([name, *([value] * len(steps))])
            for index, (_, channel_alias, _, _) in enumerate(GROUP_CHANNELS):
                writer.writerow([channel_alias + '实际档位', *(step[index] for step in steps)])
            headers = [color for _, _, color, _ in GROUP_CHANNELS] if key == 'basis' else [f'PWM={n}' for n in levels]
            writer.writerow(['强度单位', *([row.get('Unit', ohsp.RAW_SPECTRUM_UNIT)] * len(steps))])
            writer.writerow(['波长(nm)', *headers])
            for wave, values in enumerate(zip(*spectra), start=row['WaveStart']):
                writer.writerow([wave, *(format(value, '.10g') for value in values)])
        check()
        temp.replace(path)
        try:
            if key == 'basis':
                from spectral_core import load_combined_sources
                load_combined_sources(path)
            else:
                load_calibration_csv(path, expected_color=key)
        except ValueError as exc:
            raise ValueError(f'{exc}　本次原始实测已保存：{path}') from exc
        return path
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
