from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from channel_consistency import collect, assess, read_peak
from production_self_check import synthetic_batch
from spectral_core import Spectrum


def test_saved_comparison_is_the_only_source_for_mixed_production_peaks():
    import group_transfer as gt
    import spectral_core as api
    x = np.arange(390., 701.)
    centers = [645, 600, 541, 455, 405]
    def peaks(grid, amplitudes):
        return .1 + sum(height * np.maximum(0, 1 - abs(grid - center) / 8)
                        for center, height in zip(centers, amplitudes))
    standard = Spectrum(x, peaks(x, [1]*5), unit='mW/nm')
    # Choose a different sampling grid, units, and non-default alignment point.
    grid = np.arange(389.5, 701., 1.)
    measured = Spectrum(grid, .5 * peaks(grid, [1, 1, 1, 1.005, 1]), unit='mW/m2/nm')
    aligned = gt.compare_spectra(api, standard, measured, gt.MATLAB_MODE, '真实标准第3组',
                                 alignment_sample=211)
    batch = replace(synthetic_batch(), anchor_measured=measured, standard=standard, anchor_comparison=aligned)
    def record(group, comparison):
        return SimpleNamespace(batch_id=batch.identity, group_number=group, actual_levels=(20, 10, 30, 40, 50),
                               measured=measured, comparison=comparison)
    raw = gt.compare_spectra(api, standard, measured, '仅数值', '本组建议档位的单路叠加模型')
    mixes, singles, _, single_standard, refs = collect(batch, [record(1, aligned), record(2, None), record(4, raw)])
    assert [r.level for r in mixes[1]] == [10, 20, 30, 40, 50]
    for group in (1, 3):
        blue = mixes[group][3]
        assert np.array_equal(blue.spectrum.wavelengths, aligned.wavelengths)
        assert np.array_equal(blue.spectrum.intensities, aligned.candidate)
        assert np.array_equal(refs[group][3].spectrum.intensities, aligned.reference)
        assert blue.height == aligned.candidate[aligned.wavelengths == 455].item()
        assert assess(blue, refs[group][3], numeric_only=True)[1] == '合格'
    for group in (2, 4, 5):
        assert mixes[group][3].height is None
        assert assess(mixes[group][3], refs[group][3], numeric_only=True)[1] == '待判定'
    assert singles[1][0].height == pytest.approx(105 / 880)
    assert single_standard[3].spectrum is standard


def test_missing_independent_peak_or_gap_is_local_to_its_band():
    x = np.r_[390.:530.,560.:701.]
    values = np.maximum(0, 5 - abs(x - 600)) + np.maximum(0, x - 620)
    spectrum = Spectrum(x, values)
    assert read_peak(100, spectrum, 1, '').height == 5
    for col, message in [(0, '未检出独立峰'), (2, '采样缺口'), (4, '未检出独立峰')]:
        result = read_peak(100, spectrum, col, '')
        assert result.height is None and message in result.reason and result.spectrum is spectrum


@pytest.mark.parametrize('height, expected', [(0.707, '合格'), (0.693, '合格'),
    (0.70700000001, '不合格'), (0.69299999999, '不合格'), (0.7, '合格')])
def test_standard_peak_limits_and_units(height, expected):
    x = np.arange(390., 701.)
    spectrum = Spectrum(x, np.maximum(0., 1 - abs(x-541)) * .7, unit='W/nm')
    standard = read_peak(None, spectrum, 2, '')
    measured = replace(standard, height=height)
    assert assess(measured, standard)[1] == expected
    different = replace(measured, spectrum=replace(spectrum, unit=''))
    assert assess(different, standard)[1] == '待判定'
    assert assess(different, standard, numeric_only=True)[1] == expected
    assert assess(measured, replace(standard, height=None, reason='未检出独立峰'))[1] == '待判定'
