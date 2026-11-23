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
