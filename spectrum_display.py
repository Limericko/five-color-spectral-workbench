"""Presentation-only wavelength window; never alter spectra or metric inputs."""
import numpy as np

DISPLAY_BAND = (390., 700.)


def _bounded_xlim(axis):
    original = axis.get_xlim()
    left, right = sorted(original)
    lower, upper = DISPLAY_BAND
    span = right-left
    if span >= upper-lower:
        limits = (lower, upper)
    else:
        left = max(lower, min(left, upper-span))
        limits = (left, left+span)
    if original[0] > original[1]:
        limits = limits[::-1]
    if limits != original:
        # Update shared axes together without recursive limit notifications.
        for sibling in axis.get_shared_x_axes().get_siblings(axis):
            sibling.set_xlim(limits, emit=False)


def visible_extrema(axis, band):
    """Range of visible spectral lines, including interpolated edge values."""
    left, right = sorted(band)
    extrema = []
    for line in axis.lines:
        if not line.get_visible() or line.get_transform() != axis.transData:
            continue  # Ignore axhline's axes-coordinate X and hidden theories.
        x, y = np.asarray(line.get_xdata(), dtype=float), np.asarray(line.get_ydata(), dtype=float)
        if not x.size or x.shape != y.shape:
            continue
        values = y[(x >= left) & (x <= right) & np.isfinite(y)]
        if values.size:
            extrema.extend((float(values.min()), float(values.max())))
        # Include line intersections at the borders; never extrapolate.
        for boundary in (left, right):
            i = int(np.searchsorted(x, boundary))
            if 0 < i < len(x) and x[i-1] < boundary < x[i] and np.all(np.isfinite(y[i-1:i+1])):
                extrema.append(float(np.interp(boundary, x[i-1:i+1], y[i-1:i+1])))
    return (min(extrema), max(extrema)) if extrema else None


def reset_spectrum_view(axis):
    """Keep navigation inside the display band and scale Y to its visible curves."""
    if getattr(axis, '_spectrum_band_callback', None) is None:
        axis._spectrum_band_callback = axis.callbacks.connect('xlim_changed', _bounded_xlim)
    axis.set_xlim(DISPLAY_BAND)
    extrema = visible_extrema(axis, DISPLAY_BAND)
    if extrema:
        low, high = extrema
        margin = max(0., axis.margins()[1])
        padding = (high-low)*margin if high > low else max(abs(low)*.05, .05)
        axis.set_ylim(low-padding, high+padding)
    else:
        axis.set_ylim(0, 1)
