from datetime import datetime
import struct
from threading import Event

import pytest

from production_ohsp import export_csv
from production_usb import Instrument, parse_result
from spectral_core import load_single_spectrum


def payload():
    data = bytearray(5600)
    data[:12] = b'OHSP350MU\x01\xdc\x05'
    for offset, value in [(36, 5.97), (44, 5794), (80, 91.4), (116, 56), (336, 5000000)]:
        struct.pack_into('<f', data, offset, value)
    data[368:388] = b'2000-05-17\0' + b'00:21:28\0'
    struct.pack_into('<651f', data, 388, *range(651))
    struct.pack_into('<2f', data, 5592, 300, 950)
    return data


def test_fragmented_single_and_csv(tmp_path):
    status = iter([(0, 0), (0, 0), (0, 1), (1, 0)])
    class Port:
        def write(self, cmd):
            if cmd == b'\x8c\x03':
                done, mode = next(status)
                self.buffer = cmd + bytes((0, done, 0, mode, 0, 0, 0))
            elif cmd == b'\x8c\x13':
                self.buffer = cmd + b'\x15\xe0' + payload()
            elif cmd == b'\x8c\x00':
                self.buffer = cmd + b'OHSP350MU\0' + struct.pack('<I', 352112717)
            else:
                assert cmd == b'\x8c\x0e\x01'
                self.buffer = cmd[:2]
            return len(cmd)

        def read(self, n):
            n = min(n, 37)
            part, self.buffer = self.buffer[:n], self.buffer[n:]
            return part

    device = Instrument(Port(), Event())
    device.identify()
    row = device.measure()
    assert row['TestDate'] == datetime.now().date().isoformat()
    assert row['IntegTime'] == 5000
    path = export_csv(row, tmp_path)
    spectrum = load_single_spectrum(path, visible_only=False)
    assert list(spectrum.intensities) == list(range(651))
    assert spectrum.unit == 'mW/m2/nm'
    meta = dict(spectrum.metadata)
    assert meta['光谱仪编号'] == '352112717' and meta['R9'] == '56'
    assert 'USB' in path.name


@pytest.mark.parametrize('offset,value', [(5592, 380), (388, float('nan'))])
def test_reject_unknown_layout_and_invalid_samples(offset, value):
    data = payload()
    struct.pack_into('<f', data, offset, value)
    with pytest.raises(ValueError):
        parse_result(data, 'OHSP350MU', 1, datetime.now())


def test_missing_usb_before_light_output(tmp_path, monkeypatch):
    from production_calibration_capture import acquire
    from production_light import read_table
    monkeypatch.setattr('production_usb.usb_ports', lambda: [])
    with pytest.raises(ValueError, match='连接 USB'):
        acquire(None, read_table(), None, tmp_path, 'anchor', (0,) * 5,
                Event(), lambda text: None, usb_port='')
    assert not list(tmp_path.iterdir())
