"""Direct single measurements for the verified OHSP350MU USB result layout."""
from contextlib import contextmanager
from datetime import datetime
import math
import struct
from time import monotonic

import serial
from serial.tools.list_ports import comports


def instrument_port(info):
    return (getattr(info, 'vid', None), getattr(info, 'pid', None)) == (0x0483, 0x5741)


def usb_ports():
    return sorted(p.device for p in comports() if instrument_port(p))


def parse_result(payload, model, serial_number, stamp):
    if (len(payload) != 5600 or payload[:9] != model.encode('ascii')
            or payload[9:12] != b'\x01\xdc\x05'
            or struct.unpack_from('<2f', payload, 5592) != (300., 950.)):
        raise ValueError('光谱仪结果格式与已验证的 300–950 nm 型号不同。')
    values = struct.unpack_from('<651f', payload, 388)
    if not all(math.isfinite(v) and v >= 0 for v in values):
        raise ValueError('USB 光谱数据无效，请重新采集。')
    def number(offset):
        value, = struct.unpack_from('<f', payload, offset)
        return value if math.isfinite(value) else None
    exposure = number(336)
    device_time = payload[368:378] + b' ' + payload[379:387]
    return dict(Source='USB 直采', Unit='mW/m2/nm', USBValues=values,
                TestDate=stamp.date().isoformat(), TestTime=stamp.strftime('%H:%M:%S'),
                WaveStart=300, WaveEnd=950, Flux=number(36), CCT=number(44), Ra=number(80),
                Ri=payload[84:144], IntegTime=exposure / 1000 if exposure is not None else None,
                Instrument=(('光谱仪型号', model), ('光谱仪编号', str(serial_number)),
                            ('仪器时间', device_time.decode('ascii', errors='replace'))))


class Instrument:
    def __init__(self, port, stop):
        self.port, self.stop = port, stop

    def check(self):
        if self.stop.is_set():
            raise ValueError('采集已停止。')

    def read(self, size, seconds):
        deadline = monotonic() + seconds
        data = bytearray()
        while len(data) < size:
            self.check()
            if monotonic() >= deadline:
                raise ValueError(f'光谱仪回包超时，已收到 {len(data)}/{size} 字节。')
            data.extend(self.port.read(size - len(data)))
        return bytes(data)

    def request(self, command, size):
        self.check()
        if self.port.write(command) != len(command):
            raise ValueError('光谱仪指令发送不完整。')
        reply = self.read(size, 3)
        if reply[:2] != command[:2]:
            raise ValueError('光谱仪回复的命令字不匹配。')
        return reply

    def identify(self):
        reply = self.request(b'\x8c\x00', 16)
        if reply[2:12].rstrip(b'\0') != b'OHSP350MU':
            raise ValueError('USB 直采目前支持已验证的 OHSP350MU 型号。')
        self.model = 'OHSP350MU'
        self.sn, = struct.unpack_from('<I', reply, 12)
        self.ensure_stopped()

    def ensure_stopped(self):
        if self.request(b'\x8c\x03', 9)[5] != 0:
            raise ValueError('光谱仪正在测量，请等结束后再采集。')

    def measure(self):
        self.ensure_stopped()
        self.request(b'\x8c\x0e\x01', 2)
        deadline = monotonic() + 120
        saw_single = False
        while monotonic() < deadline:
            status = self.request(b'\x8c\x03', 9)
            if status[3] == 0 and status[5] == 1:
                saw_single = True
            if saw_single and status[3] == 1 and status[5] == 0:
                break
            self.stop.wait(.08)
        else:
            raise ValueError('未确认本次单测从测量中转为完成，请重新采集。')
        header = self.request(b'\x8c\x13', 4)
        if int.from_bytes(header[2:], 'big') != 5600:
            raise ValueError('光谱仪结果帧长度不匹配。')
        return parse_result(self.read(5600, 8), self.model, self.sn, datetime.now())


@contextmanager
def open_instrument(selected, stop):
    ports = usb_ports()
    if selected and selected not in ports:
        raise ValueError(f'未找到已选 USB 光谱仪端口 {selected}，请在采集设置重新选择。')
    if not selected and len(ports) != 1:
        raise ValueError('请连接 USB 光谱仪。' if not ports else '发现多台 USB 光谱仪，请在采集设置选择端口。')
    name = selected or ports[0]
    try:
        with serial.Serial(name, 115200, timeout=.15, write_timeout=1) as port:
            port.reset_input_buffer()
            device = Instrument(port, stop)
            device.identify()
            yield device
    except serial.SerialException as exc:
        raise ValueError(f'无法通讯（{name}）。请检查连接或释放 OHSP 占用的端口；也可选择 OHSP 备用采集。{exc}') from exc
