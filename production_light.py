"""LJX V3.2 manual table and binary UART protocol."""
import csv
import hashlib
import io
from pathlib import Path
import re

from calibration_groups import DISPLAY_ALIASES, display_channels
from group_transfer import parse_levels

DEFAULT_TABLE = Path(__file__).resolve().parent / 'data' / 'ljx_manual_4096.csv'
TABLE_SHA256 = '01f9e73724efea6ce4e9d360f4bb7b523736d087b151eb80a7587a54ae2dbf3e'
KNOWN_DEVICES = {'SN202501150004', 'SN202511230036'}
QUERY_SN = bytes.fromhex('FE FE 07 C7 00 01 00 07 55 EF EF 0D 0A')
SOFT_ON = bytes.fromhex('FE FE 07 C6 AA 01 00 00 55 EF EF 0D 0A')
STANDBY = bytes.fromhex('FE FE 07 C6 AA 02 00 00 55 EF EF 0D 0A')


def read_table(path=DEFAULT_TABLE):
    raw = Path(path).read_bytes()
    if path == DEFAULT_TABLE and hashlib.sha256(raw).hexdigest() != TABLE_SHA256:
        raise ValueError('内置手动命令表校验失败，请重新解压完整发布包。')
    reader = csv.reader(io.StringIO(raw.decode('utf-8-sig')))
    if next(reader, None) != ['Mode', 'LED1', 'LED2', 'LED3', 'LED4', 'LED5']:
        raise ValueError('需要厂家六列手动命令表 Mode、LED1 至 LED5。')
    rows = {}
    for fields in reader:
        if len(fields) != 6 or not re.fullmatch(r'[0-9]+', fields[0]):
            raise ValueError(f'手动命令表第 {reader.line_num} 行格式错误。')
        level = int(fields[0])
        if level in rows or not 0 <= level <= 4095:
            raise ValueError(f'手动命令表档位重复或越界：{level}')
        rows[level] = tuple(fields[1:])
    if len(rows) != 4096:
        raise ValueError('手动命令表未覆盖全部 4096 档。')
    return rows


def level_frame(table, levels):
    words = []
    for column, level in enumerate(display_channels(parse_levels(levels))):
        word = table[level][column]
        if not re.fullmatch(r'[0-9a-fA-F]{4}', word):
            raise ValueError(f'{DISPLAY_ALIASES[column]} {level}档的厂家控制值为“{word}”，请核对原表。')
        words.append(word)
    return bytes.fromhex('FE01' + ''.join(words) + '55EF0D0A')


class LightWriteError(OSError):
    """The light's state after this serial command is uncertain."""


def write_frame(port, frame):
    try:
        written = port.write(frame)
    except OSError as exc:
        raise LightWriteError(str(exc)) from exc
    if written != len(frame):
        raise LightWriteError('串口只写入了部分命令，请核实光源状态后重新连接。')


def read_light_sn(port):
    port.reset_input_buffer()
    write_frame(port, QUERY_SN)
    raw = port.read(256)
    numbers = set(re.findall(rb'(?<!\d)(\d{12})(?!\d)', raw))
    if len(numbers) != 1:
        raise ValueError('未读到唯一的光源 SN，接收：' + (raw.hex(' ').upper() or '无数据'))
    return 'SN' + numbers.pop().decode('ascii')


def probe_light_sn(name):
    port, sn = connect_light(name)
    try:
        return sn
    finally:
        port.close()


def connect_light(name, expected=''):
    import serial
    port = serial.Serial(port=None, baudrate=115200, timeout=1.2, write_timeout=.6)
    port.port = name
    port.dtr = port.rts = False
    try:
        port.open()
        sn = read_light_sn(port)
        if re.fullmatch(r'(?:SN)?\d{12}', expected.strip(), re.I) and sn[2:] != expected.strip().upper().removeprefix('SN'):
            raise ValueError(f'连接的是 {sn}，当前任务设备为 {expected}。')
        return port, sn
    except Exception:
        port.close()
        raise
