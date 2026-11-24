"""Prepare per-group acquisitions or file drafts for the open production run."""
from dataclasses import dataclass, field, replace
from pathlib import Path
import re

from custom_groups import BASE_IDS, group_ids
from green_tuning_history import read_history_table, resolve_source
import group_transfer as gt
from production_service import compare_measurement, load_spectrum, _require_acquisition


@dataclass
class GroupImport:
    source: Path
    device: str = ''
    records: dict = field(default_factory=dict)
    drafts: dict = field(default_factory=dict)


def _numbered_files(directory):
    chinese = '一 二 三 四 五 六 七 八 九 十 十一'.split()
    for path in directory.glob('*.csv'):
        match = re.fullmatch(r'第?(\d+|[一二三四五六七八九十]+)组', path.stem.strip())
        if match:
            token = match[1]
            if token.isdecimal() or token in chinese:
                yield int(token) if token.isdecimal() else chinese.index(token) + 1, path


def prepare_groups(path, batch):
    path = Path(path).resolve()
    result = GroupImport(path)
    if path.is_dir():
        reports = sorted((*path.glob('*组实测档位.csv'), *path.glob('*/*组实测档位.csv')))
        if len(reports) > 1:
            raise ValueError('目录内有多份档位表，请直接选择本轮的档位表。')
        if reports:
            return prepare_groups(reports[0], batch)
        for group, source in _numbered_files(path):
            if group not in BASE_IDS or group in result.drafts:
                raise ValueError(f'第{group}组重复或超出原十一组，请核对文件名。')
            spectrum = load_spectrum((source, ''))
            _require_acquisition(spectrum, f'第{group}组')
            result.drafts[group] = dict(path=str(source), column='1', actual=[''] * 5)
        if not result.drafts:
            raise ValueError('请选择包含“第一组.csv”至“第十一组.csv”或实测档位表的目录。')
        return result

    headers, rows = read_history_table(path)
    aliases = ('A', 'R', 'G', 'B', 'UV')
    if not {'组', '实测源文件', *(a + '实际' for a in aliases)} <= headers:
        raise ValueError('请选择报告中的“十一组实测档位.csv”；单组光谱请通过“选择光谱目录”导入。')
    device_key = '光源编号' if '光源编号' in headers else '设备编号'
    for key in ('批次', device_key):
        if len({r[key].strip() for r in rows if r.get(key) and r[key].strip()}) > 1:
            raise ValueError(f'档位表包含多个{key}，请选择同一轮次的报告。')
    result.device = next((r[device_key].strip() for r in rows if r.get(device_key)), '')
    ids = group_ids(batch)
    if '组标识' not in headers and any((r.get('组') or '').strip() not in {str(n) for n in BASE_IDS}
                                       for r in rows):
        raise ValueError('旧表含自定义组但缺少组标识，请从历史记录导入该轮次的完整备份。')
    for row in rows:
        if row.get('记录来源') == '未实测':
            continue
        number = (row.get('组') or '').strip()
        try:
            group = int(row.get('组标识') or number)
            if group not in ids:
                raise ValueError('组号与本轮不匹配，请核对组配置')
            if group in result.records:
                raise ValueError('组号重复')
            actual = gt.parse_levels([row.get(alias + '实际') for alias in aliases])
            source = resolve_source((row.get('实测源文件') or '').strip(), path)
            draft = dict(path=str(source), column=(row.get('强度列号') or '').strip(),
                         actual=list(map(str, actual)))
            record = compare_measurement(batch, group, draft)
            saved = row.get('保存或基准确认时间')
            result.records[group] = replace(record, created_at=saved or record.created_at)
            result.drafts[group] = draft
        except (ValueError, OSError) as exc:
            raise ValueError(f'第{number}组：{exc}') from exc
    if not result.records:
        raise ValueError('本表没有已实测的分组。')
    return result
