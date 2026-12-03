"""Compare OHSP databases across an operator-triggered measurement."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

import production_ohsp as ohsp
from production_paths import configured_database


def selected_database():
    path = configured_database().resolve()
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            pref = db.execute("SELECT value FROM preferences WHERE key='ohsp_path'").fetchone()
        if pref:
            return Path(json.loads(pref[0]))
    return ohsp.DEFAULT_DB


def snapshot(selected):
    folders = [selected.parent]
    local = os.environ.get('LOCALAPPDATA')
    if local and selected.drive.casefold() == Path(local).drive.casefold():
        virtual = Path(local, 'VirtualStore', *selected.parent.parts[1:])
        if virtual.is_dir():
            folders.append(virtual)
    files = {selected}
    for folder in folders:
        files.update(folder.glob('*.db'))
    results = {}
    for path in sorted(files):
        try:
            row = ohsp.latest(path)
            if row is None:
                results[path] = (None, '表为空')
                continue
            payload = row['Spect1nmData']
            length = len(payload) if isinstance(payload, bytes) else None
            signature = hashlib.sha256(payload).hexdigest() if length else None
            try:
                ohsp.spectrum_values(row)
                layout = '光谱格式可解析'
            except (TypeError, ValueError) as exc:
                layout = str(exc)
            description = (f"ID={row['ID']}  时间={row['TestDate']} {row['TestTime']}  "
                           f"波段={row['WaveStart']}–{row['WaveEnd']} nm  字节数={length}  {layout}")
            # Retain only an equality token for the samples in the two snapshots.
            summary = {k: row[k] for k in ('ID', 'TestDate', 'TestTime')}
            summary['Spect1nmData'] = signature
            results[path] = (summary, description)
        except (sqlite3.Error, OSError) as exc:
            results[path] = (None, f'读取失败：{exc}')
    return results


def diagnose(selected):
    print('正在读取单测前状态…')
    before = snapshot(selected)
    started = datetime.now()
    input('现在到工作台点一次“下发采集”。等 OHSP 显示测量完成并保留窗口，再回这里按回车。')
    after = snapshot(selected)
    lines = [f'工作台选库：{selected}', f'诊断开始：{started:%Y-%m-%d %H:%M:%S}',
             f'诊断结束：{datetime.now():%Y-%m-%d %H:%M:%S}']
    for path in sorted(before.keys() | after.keys()):
        previous, prev_text = before.get(path, (None, '未找到'))
        row, text = after.get(path, (None, '未找到'))
        lines.extend(['', str(path), '测前  ' + prev_text, '测后  ' + text])
        if row and row != previous:
            try:
                valid = ohsp.fresh(row, previous, started)
                status = '落在本次诊断时间范围内' if valid else '超出本次诊断时间范围'
            except (ValueError, TypeError) as exc:
                status = f'时间解析失败：{exc}'
            lines.append('最新记录发生变化，' + status)
        elif row:
            lines.append('最新记录未变化')
    return '\n'.join(lines)


def main():
    try:
        configured = selected_database()
    except (sqlite3.Error, OSError, ValueError) as exc:
        print('工作台配置读取失败：', exc)
        configured = ohsp.DEFAULT_DB
    print('工作台配置的库：', configured)
    raw = input('直接回车使用此路径；如现场选库不同，可粘贴完整 .db 文件路径：').strip().strip('"')
    selected = Path(raw or configured).resolve()
    if not selected.is_file():
        print('该文件不存在。请在 OHSP 保持打开时核对工作台实际选中的数据库文件。')
        return
    report = diagnose(selected)
    print(report)
    name = f'OHSP回读诊断_{datetime.now():%Y%m%d_%H%M%S_%f}.txt'
    directory = Path(sys.executable if getattr(sys, 'frozen', False) else __file__).resolve().parent
    try:
        target = directory / name
        target.write_text(report, encoding='utf-8-sig')
    except OSError:
        target = Path(tempfile.gettempdir()) / name
        target.write_text(report, encoding='utf-8-sig')
    print('\n诊断文件：', target)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, sqlite3.Error) as error:
        print('诊断未完成：', error)
    input('按回车关闭。')
