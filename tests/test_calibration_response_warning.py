"""Measurement completeness and invertible PWM response are separate contracts."""
from dataclasses import replace
import json
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import five_color_reconstruction_tool as m
import background_workflow as background
from calibration_groups import calibration_groups, column_mapping
from test_calibration_groups import write_group_files
from test_group_standard_comparison import group_target, save_target
from test_workbench_ui import workbench
from test_performance_workflow import pump
from test_feedback_prediction import prediction_case, curves as prediction_curves


def nonmonotonic_files(folder, severe=False):
    paths=write_group_files(folder)
    path=Path(paths['blue'])
    rows,_=m._read_document(path)
    values=np.loadtxt(path,delimiter=',',skiprows=2)
    # Reproduce the real B first-to-second peak change with synthetic spectra.
    profile=np.exp(-.5*((values[:,0]-455)/12)**2)
    values[:,1]=profile*(5 if severe else .764506)
    values[:,2]=profile*.761246
    # Keep later peaks above the first pair so there is one deliberate regression.
    for n in range(3,12):
        values[:,n]=np.exp(-.5*((values[:,0]-454)/12)**2) * (1+n*.2)
    np.savetxt(path,values,delimiter=',',header='\n'.join(','.join(r) for r in rows[:2]),
               comments='',encoding='utf-8')
    return paths


def configuration(paths):
    return dict(calibration_paths=paths, calibration_mappings={key:'' for key in paths},
                common_column_levels='')


@pytest.mark.parametrize('severe',[False,True])
def test_response_reversal_preserves_raw_records_without_relaxing_inverse(tmp_path,severe):
    path=nonmonotonic_files(tmp_path,severe)['blue']
    with pytest.raises(ValueError,match='回退'):
        m.load_calibration_csv(path,expected_color='blue')
    c=m.load_calibration_csv(path,expected_color='blue',require_monotonic=False)
    assert c.response_error and '18→99' in c.response_error
    assert len(c.spectra)==11 and len(c)==11
    for i,spectrum in enumerate(c.spectra,1):
        original=m.load_single_spectrum(path,intensity_column=i)
        np.testing.assert_array_equal(spectrum.intensities,original.intensities)
        assert not spectrum.intensities.flags.writeable
    with pytest.raises(ValueError,match='回退'):
        m.calibrate_level(c,.762)
    record=m.calibration_record(c)
    assert record['response_error']==c.response_error and 'spectra' not in record
    json.dumps(record,allow_nan=False)


def test_background_keeps_all_55_and_only_warning_error_can_keep_spectra(tmp_path):
    curves,errors,_,_=background.compute_calibration(m,configuration(nonmonotonic_files(tmp_path)))
    assert set(errors)=={'blue'} and set(curves)=={'blue','green','red','violet','orange'}
    assert all(g.complete for g in calibration_groups(curves,errors))
    assert all(s.warning for g in calibration_groups(curves,errors) for s in g.samples if s.key=='blue')
    arbitrary=dict(errors,blue='列映射无效')
    assert all(g.count==4 for g in calibration_groups(curves,arbitrary))


@pytest.mark.parametrize('fault',['missing','color','mapping'])
def test_measurement_preservation_does_not_bypass_structural_checks(tmp_path,fault):
    path=Path(nonmonotonic_files(tmp_path)['blue'])
    kwargs=dict(expected_color='blue',require_monotonic=False)
    if fault=='missing':
        text=path.read_text(encoding='utf-8').splitlines()
        cells=text[10].split(',')
        cells[3]='NaN'
        text[10]=','.join(cells)
        path.write_text('\n'.join(text),encoding='utf-8')
    elif fault=='color':
        kwargs['expected_color']='red'
    else:
        kwargs['levels']=tuple(reversed(column_mapping('blue')))
    with pytest.raises(ValueError):
        m.load_calibration_csv(path,**kwargs)


def test_prediction_never_uses_nonmonotonic_response_even_with_linear_enabled(prediction_case,tmp_path):
    make,_=prediction_case
    result,validation=make()
    curves=prediction_curves(tmp_path)
    c=curves['blue']
    curves['blue']=replace(c,points=((0,0),(1000,.3),(2000,.2),(3000,.8),(4095,1)),
                           response_error='测得回退')
    for errors in ({},{'blue':'测得回退'}):
        predicted=m.predict_next_levels(result,validation,curves,errors=errors,allow_linear=True)
        blue=next(c for c in predicted.channels if c.key=='blue')
        assert blue.suggested==blue.current and blue.lower==blue.upper
        assert blue.method=='保持当前' and '回退' in blue.note


def test_actual_import_warning_is_visible_compare_still_works_and_export_is_guarded(workbench,tmp_path):
    app=workbench
    app.calibration_paths=nonmonotonic_files(tmp_path/'inputs')
    assert app._calibrate_async()
    pump(app,lambda:not app._busy)
    assert '55/55' in app.calibration_groups_summary.get()
    assert 'B反查异常' in app.calibration_groups_summary.get()
    assert '反查不可用' in app.calibration_status['blue'].get()
    assert '0.4264%' in app.calibration_group_note.get()
    assert sum(line.get_visible() for line in app.calibration_group_lines)==5
    app.calibration_group_mode.set('按通道查看 · 十一组')
    app.calibration_group_channel.set('B 蓝 / LED4')
    app._draw_calibration_groups()
    assert all(line.get_visible() for line in app.calibration_group_lines)
    app.target_path.set(save_target(tmp_path/'self_comparison.csv',group_target(app._calibration_groups[3])))
    assert app._compare_groups_async()
    pump(app,lambda:not app._busy)
    assert all(not score.reason for score in app._group_comparisons.groups)
    assert app._group_comparisons.groups[3].overlap_percent==pytest.approx(100)
    assert 'B反查异常' in app.calibration_group_note.get()
    # The old fit and report path still prohibits B target PWM.
    app._solve()
    plans=m.channel_plans(app.reconstruction,app.calibration,app.calibration_errors)
    assert plans[1].level is None and '回退' in plans[1].calibration_status
    app.measured_path.set(app.target_path.get())
    app._validate()
    assert app._export_async(tmp_path/'export')
    pump(app,lambda:not app._busy,timeout=45)
    folder=next((tmp_path/'export').iterdir())
    record=json.loads((folder/'计算记录.json').read_text(encoding='utf-8'))
    assert '回退' in record['calibration']['blue']['response_error']
    assert 'blue' in record['calibration_errors']
    assert (folder/'配比报告.pdf').is_file()
    assert not app._test_dialogs
