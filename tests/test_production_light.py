import pytest
import serial

from production_light import QUERY_SN, connect_light, level_frame, read_table, write_frame


def test_manual_frames_and_corrupt_cells():
    table = read_table()
    assert level_frame(table, (718, 338, 543, 151, 37)) == bytes.fromhex(
        'FE01 134E 29EF 1F3C 0AA9 02A6 55EF0D0A')
    assert level_frame(table, (0,) * 5) == bytes.fromhex('FE01' + '0000' * 5 + '55EF0D0A')
    assert level_frame(table, (4095,) * 5) == bytes.fromhex('FE01' + 'E666' * 4 + 'F5C355EF0D0A')
    with pytest.raises(ValueError, match='R 527档'):
        level_frame(table, (0, 527, 0, 0, 0))
    assert level_frame(table, (527, 0, 0, 0, 0))
    for bad in ('', -1, 4096):
        with pytest.raises(ValueError):
            level_frame(table, (0, bad, 0, 0, 0))


class FakePort:
    port = 'COM_TEST'

    def __init__(self, reply):
        self.reply = reply
        self.frames = []
        self.closed = False

    def open(self):
        pass

    def close(self):
        self.closed = True

    def reset_input_buffer(self):
        pass

    def read(self, size):
        return self.reply[:size]

    def write(self, frame):
        self.frames.append(frame)
        return len(frame)


@pytest.mark.parametrize('reply,expected,valid', [
    (b'SN:202501150004\r\n', 'bench', True),
    (b'SN202511230036', 'SN202501150004', False),
    (b'', '', False), (QUERY_SN, '', False)])
def test_no_adjustment_on_connect(monkeypatch, reply, expected, valid):
    port = FakePort(reply)
    monkeypatch.setattr(serial, 'Serial', lambda **opts: port)
    if valid:
        assert connect_light('COM_TEST', expected) == (port, 'SN202501150004')
    else:
        with pytest.raises(ValueError):
            connect_light('COM_TEST', expected)
        assert port.closed
    assert port.frames == [QUERY_SN]


def test_short_write_never_retries():
    class Short(FakePort):
        def write(self, frame):
            super().write(frame)
            return len(frame) - 1
    port = Short(b'')
    with pytest.raises(OSError):
        write_frame(port, b'abc')
    assert port.frames == [b'abc']


def test_capture_rejects_missing_database_and_zero_basis_before_send(tmp_path):
    import sqlite3
    from threading import Event
    from production_calibration_capture import acquire
    port = FakePort(b'')
    args = (port, read_table(), tmp_path / 'missing.db', tmp_path)
    with pytest.raises(ValueError, match='非零'):
        acquire(*args, 'basis', (1, 2, 0, 4, 5), Event(), lambda _: None)
    with pytest.raises(sqlite3.OperationalError):
        acquire(*args, 'anchor', (1, 2, 3, 4, 5), Event(), lambda _: None)
    assert not port.frames


def test_identical_ohsp_spectrum_requires_new_record_or_timestamp():
    from datetime import datetime, timedelta
    from production_ohsp import fresh
    now = datetime.now().replace(microsecond=0)
    base = dict(ID=1, TestDate=now.date().isoformat(), TestTime=now.time().isoformat(), Spect1nmData=b'abc')
    assert not fresh(dict(base), base, now)
    assert fresh(dict(base, ID=2), base, now)
    assert not fresh(dict(base, ID=2), base, now + timedelta(seconds=1))


def test_db_lookup_rejects_unchanged_locked_stale_and_incompatible_results(tmp_path):
    from datetime import datetime
    import struct
    from production_ohsp import changed_databases
    now = datetime.now()
    row = dict(ID=2, TestDate=now.date().isoformat(), TestTime=now.strftime('%H:%M:%S'),
               WaveStart=300, WaveEnd=950, Spect1nmData=struct.pack('<901f', *([.1]*901)))
    paths = [tmp_path / f'{n}.db' for n in range(7)]
    before = dict(zip(paths[:5], [row, False, None, None, dict(row, ID=1)]))
    after = dict(zip(paths, [row, row, dict(row, TestDate='2000-01-01'), dict(row, Spect1nmData=b''),
                             row, row, dict(row, TestDate='?')]))
    assert changed_databases(before, after, now) == paths[4:6]
