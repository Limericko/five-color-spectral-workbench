"""Peak diagnostics on saved production comparisons and single-LED acquisitions."""
from dataclasses import dataclass
from decimal import Decimal

from calibration_groups import DISPLAY_CHANNELS, calibration_groups, display_channels
from custom_groups import display_number
from green_peak_tuning import GREEN_BAND, ORANGE_BAND, measure_peak
from group_transfer import MATLAB_MODE
from production_workflow import current_measurement, group_records
from spectral_core import Spectrum


BANDS = ((615, 700), ORANGE_BAND, GREEN_BAND, (430, 500), (390, 430))


@dataclass(frozen=True)
class Reading:
    level: int | None
    spectrum: Spectrum | None
    wavelength: float | None = None
    height: float | None = None
    reason: str = ''


def read_peak(level, spectrum, col, missing):
    if spectrum is None:
        return Reading(level, None, reason=missing)
    try:
        wavelength, height = measure_peak(spectrum, BANDS[col], DISPLAY_CHANNELS[col][2] + '峰')
    except ValueError as exc:
        return Reading(level, spectrum, reason=str(exc))
    return Reading(level, spectrum, wavelength, height)


def mixed_peaks(comparison, actual):
    levels = display_channels(actual) if actual else (None,) * len(BANDS)
    candidate = reference = None
    missing = '没有单点对齐比较' if actual else '未实测'
    if comparison is not None and comparison.mode == MATLAB_MODE:
        candidate = Spectrum(comparison.wavelengths, comparison.candidate)
        reference = Spectrum(comparison.wavelengths, comparison.reference)
    return ([read_peak(level, candidate, col, missing) for col, level in enumerate(levels)],
            [read_peak(None, reference, col, missing) for col in range(len(BANDS))])


def collect(batch, records):
    grouped = group_records(batch, records)
    mixes, singles, references = {}, {}, {}
    for group in batch.groups:
        _, actual, comparison, _ = current_measurement(batch, group.number, grouped)
        mixes[group.number], references[group.number] = mixed_peaks(comparison, actual)
    for group in calibration_groups(dict(batch.curves)):
        singles[group.number] = [read_peak(sample.level, sample.spectrum, col, sample.status)
                                 for col, sample in enumerate(display_channels(group.samples))]
    numbers = {g.number: display_number(batch, g.number) for g in batch.groups}
    standard = tuple(read_peak(None, batch.standard, col, '缺少标准谱') for col in range(len(BANDS)))
    return mixes, singles, numbers, standard, references


def assess(reading, reference, *, numeric_only=False):
    """Signed percent deviation from the saved standard, before display rounding."""
    if reference.height is None or reference.height <= 0:
        return None, '待判定', '标准谱：' + (reference.reason or '标准峰高须大于零')
    if reading.height is None:
        return None, '待判定', reading.reason
    if not numeric_only and (not reference.spectrum.unit or reading.spectrum.unit != reference.spectrum.unit):
        return None, '待判定', '单位不同或缺失，可勾选“仅比较数值”'
    measured = Decimal(str(reading.height))
    standard = Decimal(str(reference.height))
    difference = (measured - standard) * 100
    return difference / standard, '不合格' if abs(difference) > standard else '合格', ''
