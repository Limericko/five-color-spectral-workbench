import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from qt_components import LevelInputs
from qt_preparation import PreparationForm


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


def test_level_entry_display_focus_and_canonical_api(app):
    fields = LevelInputs()
    fields.show()
    fields.activateWindow()
    fields.setFocus()
    app.processEvents()
    grid = fields.layout()
    edits = [grid.itemAtPosition(2, col).widget() for col in range(1, 6)]
    assert [edit.accessibleName() for edit in edits] == [
        f'{alias}实际档位' for alias in ('R', 'A', 'G', 'B', 'UV')]
    assert fields.invalid_reason() == '请填写 R 实际档位'
    assert fields.edits == [edits[1], edits[0], *edits[2:]]
    for edit, value in zip(edits, ('11', '22', '33', '44', '55')):
        assert fields.focusWidget() is edit
        QTest.keyClicks(edit, value)
        QTest.keyClick(edit, Qt.Key.Key_Tab)
    assert fields.values() == ('22', '11', '33', '44', '55')
    assert fields.invalid_reason() == ''

    fields.set_values((7, 8))
    fields.set_suggestions((0, None, 3, 4, 5))
    assert [edit.text() for edit in edits] == ['8', '7', '', '', '']
    assert [grid.itemAtPosition(1, col).widget().text() for col in range(1, 6)] == [
        '—', '0', '3', '4', '5']
    fields.close()


def test_preparation_calibration_rows_and_paste(app, monkeypatch):
    form = PreparationForm()
    keys = ['red', 'orange', 'green', 'blue', 'violet']
    form.load({'calibration': {key: (key + '.csv', str(i)) for i, key in enumerate(keys)}})
    grid = form.calibration['red'][0].parentWidget().layout()
    for row, (key, title) in enumerate(zip(keys, ['R 红', 'A 橙', 'G 绿', 'B 蓝', 'UV 紫']), 1):
        assert grid.itemAtPosition(row, 0).widget().text() == title
        assert grid.itemAtPosition(row, 1).widget().path.text() == key + '.csv'
        assert grid.itemAtPosition(row, 2).widget().text() == str(row - 1)
    assert all(suggestion.isHidden() for suggestion in form.levels.suggestions)
    clipboard = app.clipboard()
    monkeypatch.setattr(clipboard, 'text', lambda: '0 4095 123 456 789')
    form.levels.paste.click()
    assert form.values()['actual'] == ('4095', '0', '123', '456', '789')
    monkeypatch.setattr(clipboard, 'text', lambda: '1 2 3')
    form.levels.paste.click()
    assert form.levels.error.text()
    assert form.values()['actual'] == ('4095', '0', '123', '456', '789')
    form.close()


def test_vertical_level_inputs_suggestion_click_and_focus(app):
    fields = LevelInputs(orientation='vertical')
    fields.show()
    app.processEvents()
    fields.set_suggestions((100, 200, 300, 400, 500))
    # Clicking a suggestion label fills only that channel's input.
    sug = fields._suggestion_by_key['green']
    QTest.mouseClick(sug, Qt.MouseButton.LeftButton)
    assert fields.values() == ('', '', '300', '', '')
    fields.close()
