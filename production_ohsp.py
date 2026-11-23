"""Read committed OHSP-350UVM measurements without opening its serial port."""
from contextlib import closing
import csv
import hashlib
from datetime import datetime
import math
import os
import re
from pathlib import Path
import sqlite3
import struct
import tempfile
import uuid

DEFAULT_DB = Path(r'G:\Personal documents\RUANJIAN\OHSP\profiles\HPCS_tmp.db')
COLUMNS = ('ID', 'TestDate', 'TestTime', 'WaveStart', 'WaveEnd', 'Spect1nmData',
           'Flux', 'CCT', 'Ra', 'Ri', 'IntegTime')


def archive_component(value):
    value = str(value).strip()
    if not value:
        raise ValueError('请填写设备编号和光源 SN。')
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', value).rstrip(' .')[:80]
    if safe and not os.path.isreserved(safe) and safe == value:
        return safe
    suffix = hashlib.sha256(value.encode()).hexdigest()[:12]
    return f'_{safe or "编号"}_{suffix}'


def acquisition_metadata(sn, device, levels=()):
    from calibration_groups import GROUP_CHANNELS
    return [('光源SN', sn), ('设备编号', device),
            *((alias + '实际档位', value) for (_, alias, *_), value in zip(GROUP_CHANNELS, levels))]


def latest(path):
    with closing(sqlite3.connect(Path(path).absolute().as_uri() + '?mode=ro', uri=True,
                                 timeout=.2)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(f'SELECT {", ".join(COLUMNS)} FROM hpcs_test_data '
                         'ORDER BY ID DESC LIMIT 1').fetchone()
        return dict(row) if row else None


def fresh(row, baseline, started):
    if row is None:
        return False
    if baseline and all(row.get(k) == baseline.get(k) for k in ('ID', 'TestDate', 'TestTime', 'Spect1nmData')):
        return False
    # OHSP timestamps have one-second resolution; restoring an old DB must
    # never attach its last acquisition to the active group.
    when = datetime.fromisoformat(f'{row["TestDate"]} {row["TestTime"]}')
    return started.replace(microsecond=0) <= when <= datetime.now()


class PendingTests:
    """Keep vendor requests alive across UI cancellation until their result is seen."""
    def __init__(self):
        self.requests = {}

    def started(self, database, baseline, timestamp):
        self.requests[Path(database).resolve()] = baseline, timestamp

    def settled(self, database, row):
        key = Path(database).resolve()
        previous = self.requests.get(key)
        if previous is None:
            return True
        if not fresh(row, *previous):
            return False
        del self.requests[key]
        return True


def spectrum_values(row, *, allow_dark=False):
    start, end = row['WaveStart'], row['WaveEnd']
    blob = row['Spect1nmData']
    if (start, end) != (300, 950) or not isinstance(blob, bytes) or len(blob) != 3604:
        raise ValueError('当前 OHSP 数据布局与已验证的 300–950 nm 型号不同，请从 OHSP 导出 CSV。')
    values = struct.unpack_from('<651f', blob)
    if not all(math.isfinite(v) and v >= 0 for v in values) or (not allow_dark and not any(values)):
        raise ValueError('OHSP 光谱含无效值或全为零，请复测。')
    return values


def export_csv(row, folder, number=None, *, title='', metadata=()):
    start = row['WaveStart']
    values = spectrum_values(row)
    stamp = datetime.fromisoformat(f'{row["TestDate"]} {row["TestTime"]}')
    folder = Path(folder)
    folder.mkdir(exist_ok=True, parents=True)
    name = archive_component(title) if title else '本台匹配基准' if number is None else f'第{int(number)}组'
    path = folder / f'{name}_OHSP_{stamp:%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:12]}.csv'
    metrics = [('光通量(lm)', row['Flux']), ('相关色温(K)', row['CCT']),
               ('显色指数Ra', row['Ra']), ('积分时间(ms)', row['IntegTime'])]
    ri = row['Ri']
    if isinstance(ri, bytes) and len(ri) == 60:
        metrics.append(('R9', struct.unpack_from('<f', ri, 32)[0]))
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, mode='w', encoding='utf-8-sig', newline='',
                                         delete=False) as out:
            temp = Path(out.name)
            writer = csv.writer(out)
            writer.writerows([('来源', 'OHSP 实测'), ('测试日期', row['TestDate']),
                              ('测试时间', row['TestTime'])])
            writer.writerows(metadata)
            writer.writerows((key, format(value, '.10g')) for key, value in metrics
                             if isinstance(value, (float, int)) and math.isfinite(value))
            writer.writerow(('波长(nm)', '光谱值（数据库原值）'))
            writer.writerows((start + i, format(value, '.10g')) for i, value in enumerate(values))
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return path
