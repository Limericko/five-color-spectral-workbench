"""Reusable Qt spectrum canvas with bounded wheel zoom and debounced resizing."""
import math
from io import BytesIO
import numpy as np
from PySide6.QtCore import QTimer, Qt, Signal, QRect, QPoint, QPointF, QRectF, QSaveFile, QIODevice
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QCheckBox, QSizePolicy, QRubberBand, QFileDialog, QMessageBox, QMenu,
)
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib import rc_context, rcParams

from qt_components import button, label, ChoiceButtons, WrapLayout, theme_tokens, mono_font
from spectrum_display import reset_spectrum_view, visible_extrema, DISPLAY_BAND

rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'WenQuanYi Micro Hei', 'DejaVu Sans']
rcParams['axes.unicode_minus'] = False


class SpectrumCanvas(FigureCanvasQTAgg):
    history_changed = Signal(bool, bool)
    coordinates = Signal(str)
    data_available = Signal(bool)
    layers_changed = Signal()
    wavelength_hovered = Signal(float)
    bounds_changed = Signal(float, float)

    def __init__(self, *, show_prediction=False):
        with rc_context({'font.sans-serif': ['Microsoft YaHei', 'WenQuanYi Micro Hei', 'DejaVu Sans'],
                         'axes.unicode_minus': False}):
            t = theme_tokens('light')
            figure = Figure(figsize=(8, 4), facecolor=t['plot_bg'])
            self.axis = figure.add_subplot(111)
            self.axis.set_facecolor(t['plot_bg'])
            figure.subplots_adjust(left=.085, right=.98, top=.94, bottom=.17)
            self.reference, = self.axis.plot([], [], color=t['plot_ref'], lw=1.8, label='标准谱形')
            self.measured, = self.axis.plot([], [], color=t['plot_meas'], lw=1.7, ls='--', label='实测谱形')
            self.theory, = self.axis.plot([], [], color=t['plot_pred'], lw=1.2, ls=':', label='预测谱形')
            self.axis.set_xlabel('波长 / nm', color=t['plot_tick'])
            self.axis.set_ylabel('对齐后强度数值', color=t['plot_tick'])
            self.axis.spines[['top', 'right']].set_visible(False)
            self.axis.spines['left'].set_color(t['border_strong'])
            self.axis.spines['bottom'].set_color(t['border_strong'])
            self.axis.grid(axis='y', color=t['plot_grid'], linewidth=.7)
            self.axis.tick_params(colors=t['plot_tick'], labelsize=9)
            self._legend_text_color = t['text']
            self.legend = None
            self._legend_key = None
            self._series = []
            self._peak_guides = []
            self.layers = {}
            self._hidden = set() if show_prediction else {'prediction'}
        super().__init__(figure)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(240, 230)
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(70)
        self._resize_timer.timeout.connect(self.draw_idle)
        self._draw_timer = QTimer(self)
        self._draw_timer.setSingleShot(True)
        self._draw_timer.setInterval(33)
        self._draw_timer.timeout.connect(super().draw_idle)
        self._wheel_timer = QTimer(self)
        self._wheel_timer.setSingleShot(True)
        self._wheel_timer.setInterval(220)
        self._wheel_timer.timeout.connect(self._remember)
        self._history = []
        self._history_index = -1
        self.navigation_mode = 'pan'
        self.zoom_axis = 'both'
        self._rubber = QRubberBand(QRubberBand.Shape.Rectangle, self)
        self._pan = None
        self._hover_pos = None
        self._crosshair_dot_color = QColor(theme_tokens('light')['primary'])
        self._crosshair_color = QColor(self._crosshair_dot_color)
        self._crosshair_color.setAlpha(95)
        self.mpl_connect('scroll_event', self._scroll)
        self.mpl_connect('button_press_event', self._press)
        self.mpl_connect('motion_notify_event', self._move)
        self.mpl_connect('button_release_event', self._release)
        self.mpl_connect('key_press_event', self._key)
        self.mpl_connect('figure_leave_event', self._leave)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.clear()

    def resizeEvent(self, event):
        # Qt's native window frame stays responsive; coalesce raster work.
        self._resizing = True
        try:
            super().resizeEvent(event)
            self._layout_axes()
        finally:
            self._resizing = False
        self._resize_timer.start()

    def draw_idle(self):
        if getattr(self, '_resizing', False) or (
                hasattr(self, '_resize_timer') and self._resize_timer.isActive()):
            return
        if not hasattr(self, '_draw_timer'):
            return super().draw_idle()
        # Limit costly axis/tick rasterization during fast input; keep the latest view.
        if not self._draw_timer.isActive():
            self._draw_timer.start()

    def draw(self):
        if hasattr(self, '_draw_timer'):
            self._draw_timer.stop()
        super().draw()

    def clear(self, *, lock=False):
        self._cancel_drag()
        self._wheel_timer.stop()
        self.coordinates.emit('')
        for line in self.axis.lines:
            line.set_data([], [])
        self.theory.set_visible(False)
        self._set_layers([])
        if not lock:
            reset_spectrum_view(self.axis)
            self._new_history()
        self.update_legend()
        self.draw_idle()

    def _set_peak_guides(self, peaks, x, y):
        for guide in self._peak_guides:
            guide.remove()
        self._peak_guides.clear()
        if peaks is None or not len(x):
            return []
        layers = []
        for wave, name, color, style in (
            (peaks.orange_nm, '橙峰', '#c66a21', '--'),
            (peaks.green_nm, '绿峰', '#16805d', ':'),
        ):
            if x[0] <= wave <= x[-1]:
                height = np.interp(wave, x, y)
                self._peak_guides.append(self.axis.axhline(
                    height, label=f'{name} {wave:g} nm', color=color, ls=style, lw=1, zorder=1))
                layers.append((name, self._peak_guides[-1]))
        return layers

    def _set_layers(self, entries):
        self.layers = {key: line for key, line in entries if len(line.get_xdata())}
        for key, line in self.layers.items():
            line.set_visible(key not in self._hidden)
        self.layers_changed.emit()

    def set_layer_visible(self, key, visible):
        line = self.layers.get(key)
        if line is None:
            return
        if visible:
            self._hidden.discard(key)
        else:
            self._hidden.add(key)
        line.set_visible(visible)
        self.update_legend()
        self.draw_idle()

    def show_comparison(self, comparison=None, standard=None, predicted=None, *, lock=False, peaks=None):
        self._cancel_drag()
        self._wheel_timer.stop()
        for line in self._series:
            line.set_data([], [])
        reference = comparison if comparison is not None else predicted
        if reference is not None:
            self.reference.set_data(reference.wavelengths, reference.reference)
            self.measured.set_data(comparison.wavelengths if comparison is not None else [],
                                   comparison.candidate if comparison is not None else [])
            self.reference.set_label(
                '标准谱形' if '标准' in reference.reference_name else reference.reference_name)
            self.axis.set_ylabel('对齐后强度数值' if reference.alignment_sample else
                                 '归一化强度' if reference.mode == '归一化谱形' else '强度数值')
        else:
            self.reference.set_label('标准谱形')
            self.axis.set_ylabel('强度数值')
            self.reference.set_data(
                standard.wavelengths if standard is not None else [],
                standard.intensities if standard is not None else [])
            self.measured.set_data([], [])
        if predicted is not None:
            self.theory.set_data(predicted.wavelengths, predicted.candidate)
        else:
            self.theory.set_data([], [])
        guides = self._set_peak_guides(peaks, *self.measured.get_data())
        self.theory.set_visible(False)
        self._set_layers([('reference', self.reference), (('series', 'measured', 0), self.measured),
                          ('prediction', self.theory), *guides])
        if not lock:
            reset_spectrum_view(self.axis)
            self._new_history()
        self.update_legend()
        self.draw_idle()

    def show_series(self, series, *, ylabel='实测强度', lock=False, peaks=None, keys=None):
        """Draw named (x, y, label, color[, linestyle]) series on the shared axes."""
        self._cancel_drag()
        self._wheel_timer.stop()
        for line in (self.reference, self.measured, self.theory):
            line.set_data([], [])
        entries = []
        occurrences = {}
        for i, (x, y, text, color, *style) in enumerate(series):
            if i == len(self._series):
                self._series.append(self.axis.plot([], [], lw=1.2)[0])
            line = self._series[i]
            line.set_data(x, y)
            line.set_label(text)
            line.set_color(color)
            line.set_linestyle(style[0] if style else '-')
            identity = keys[i] if keys is not None else text
            ordinal = occurrences.get(identity, 0)
            occurrences[identity] = ordinal + 1
            entries.append((('series', identity, ordinal), line))
        for line in self._series[len(series):]:
            line.set_data([], [])
        guides = self._set_peak_guides(peaks, *(series[0][:2] if series else ((), ())))
        self._set_layers([*entries, *guides])
        self.axis.set_ylabel(ylabel)
        if not lock:
            reset_spectrum_view(self.axis)
            self._new_history()
        self.update_legend()
        self.draw_idle()

    def reset(self):
        self._cancel_drag()
        self._flush_wheel()
        reset_spectrum_view(self.axis)
        self._remember()
        self.draw_idle()

    def apply_theme(self, theme='light'):
        t = theme_tokens(theme)
        self.figure.set_facecolor(t['plot_bg'])
        self.axis.set_facecolor(t['plot_bg'])
        self.reference.set_color(t['plot_ref'])
        self.measured.set_color(t['plot_meas'])
        self.theory.set_color(t['plot_pred'])
        self.axis.xaxis.label.set_color(t['plot_tick'])
        self.axis.yaxis.label.set_color(t['plot_tick'])
        self.axis.spines['left'].set_color(t['border_strong'])
        self.axis.spines['bottom'].set_color(t['border_strong'])
        self.axis.grid(axis='y', color=t['plot_grid'], linewidth=.7)
        self.axis.tick_params(colors=t['plot_tick'], labelsize=9)
        self._legend_text_color = t['text']
        self._crosshair_dot_color = QColor(t['primary'])
        self._crosshair_color = QColor(self._crosshair_dot_color)
        self._crosshair_color.setAlpha(95)
        self._legend_key = None
        self.update_legend()
        self.draw_idle()

    def update_legend(self):
        handles = [line for line in self.axis.lines
                   if line.get_visible() and len(line.get_xdata())]
        key = tuple((id(line), line.get_label(), line.get_color(), line.get_linestyle())
                    for line in handles)
        if key == self._legend_key:
            return
        if self.legend is not None:
            self.legend.remove()
        self.legend = self.axis.legend(handles=handles, frameon=False, loc='lower left',
                                       bbox_to_anchor=(0, 1.015), borderaxespad=0,
                                       ncol=3, fontsize=9) if handles else None
        if self.legend is not None:
            for text in self.legend.get_texts():
                text.set_parse_math(False)
                text.set_color(getattr(self, '_legend_text_color', '#162B30'))
        self._legend_key = key
        self.data_available.emit(bool(handles))
        self._layout_axes()

    def _layout_axes(self):
        # Keep axis labels and legends outside curves even at small canvas sizes.
        width, height = max(self.width(), 240), max(self.height(), 230)
        legend_rows = math.ceil(len(self._legend_key or ())/3)
        top = min(height*.43, 12 + legend_rows*20)
        left = min(.28, 74/width)
        right = 1-18/width
        self.figure.subplots_adjust(left=left, right=right,
                                    top=1-top/height, bottom=min(.30, 48/height))
        self.bounds_changed.emit(left, right)

    def _view(self):
        return tuple(self.axis.get_xlim()), tuple(self.axis.get_ylim())

    def _new_history(self):
        self._history = [self._view()]
        self._history_index = 0
        self.history_changed.emit(False, False)

    def _remember(self):
        view = self._view()
        if self._history and np.allclose(
                view, self._history[self._history_index], rtol=1e-12, atol=1e-12):
            return
        self._history = self._history[:self._history_index + 1] + [view]
        self._history = self._history[-50:]
        self._history_index = len(self._history) - 1
        self.history_changed.emit(self._history_index > 0, False)

    def _flush_wheel(self):
        if self._wheel_timer.isActive():
            self._wheel_timer.stop()
            self._remember()

    def navigate(self, offset):
        self._cancel_drag()
        self._flush_wheel()
        index = max(0, min(len(self._history)-1, self._history_index + offset))
        self._history_index = index
        x, y = self._history[index]
        self.axis.set_xlim(x)
        self.axis.set_ylim(y)
        self.history_changed.emit(index > 0, index < len(self._history)-1)
        self.draw_idle()

    def _axes_for(self, event):
        key = getattr(event, 'key', None) or ''
        return 'x' if 'shift' in key else 'y' if 'control' in key or 'ctrl' in key else self.zoom_axis

    def _bounded_y(self, low, high):
        base = abs(self._history[0][1][1] - self._history[0][1][0]) if self._history else 1.
        return (math.isfinite(low) and math.isfinite(high)
                and max(base * 1e-8, 1e-15) <= high-low <= max(base * 100, 1.))

    def _scroll(self, event):
        if event.inaxes is not self.axis or event.xdata is None or self._pan is not None:
            return
        if not self._wheel_timer.isActive():
            self._remember()
        left, right = self.axis.get_xlim()
        step = getattr(event, 'step', 1 if event.button == 'up' else -1)
        factor = 1.22 ** (-max(-6., min(6., step)))
        span = min(DISPLAY_BAND[1] - DISPLAY_BAND[0], max(2., (right - left) * factor))
        start = event.xdata - (event.xdata - left) / (right - left) * span
        start = max(DISPLAY_BAND[0], min(start, DISPLAY_BAND[1] - span))
        axes = self._axes_for(event)
        if axes != 'y':
            self.axis.set_xlim(start, start + span)
        if axes != 'x' and event.ydata is not None:
            bottom, top = self.axis.get_ylim()
            low = event.ydata + (bottom-event.ydata) * factor
            high = event.ydata + (top-event.ydata) * factor
            if self._bounded_y(low, high):
                self.axis.set_ylim(low, high)
        self._wheel_timer.start()
        self.draw_idle()

    def _press(self, event):
        if event.inaxes is self.axis and event.button == 1:
            self.setFocus()
            if event.dblclick:
                self.reset()
            elif event.xdata is not None:
                self._flush_wheel()
                self._pan = (event.x, event.y, self._view(), self._axes_for(event))
                self.setCursor(Qt.CursorShape.ClosedHandCursor if self.navigation_mode == 'pan'
                               else Qt.CursorShape.CrossCursor)

    def set_mode(self, mode):
        self._cancel_drag()
        self.navigation_mode = mode
        self.setCursor(Qt.CursorShape.OpenHandCursor if mode == 'pan' else Qt.CursorShape.CrossCursor)

    def _leave(self, _):
        self._hover_pos = None
        self.coordinates.emit('')
        self.wavelength_hovered.emit(-1.0)
        self.update()

    def _move(self, event):
        if event.inaxes is self.axis and event.xdata is not None and event.ydata is not None and event.x is not None and event.y is not None:
            ratio = self.device_pixel_ratio or 1.0
            self._hover_pos = (event.x / ratio, self.height() - event.y / ratio)
            self.coordinates.emit(f'{event.xdata:.1f} nm   {event.ydata:.4g}')
            self.wavelength_hovered.emit(float(event.xdata))
            self.update()
        elif self._hover_pos is not None:
            self._hover_pos = None
            self.wavelength_hovered.emit(-1.0)
            self.update()
        if self._pan is not None and event.x is not None and event.y is not None:
            pixel, py, ((left, right), (bottom, top)), axes = self._pan
            if self.navigation_mode == 'box':
                ratio = self.device_pixel_ratio
                self._rubber.setGeometry(QRect(
                    QPoint(int(pixel/ratio), int(self.height()-py/ratio)),
                    QPoint(int(event.x/ratio), int(self.height()-event.y/ratio))).normalized())
                self._rubber.show()
                return
            span = right - left
            shift = (event.x - pixel) / max(1, self.axis.bbox.width) * span
            start = max(DISPLAY_BAND[0], min(left - shift, DISPLAY_BAND[1] - span))
            if axes != 'y':
                self.axis.set_xlim(start, start + span)
            if axes != 'x':
                shift_y = (event.y-py) / max(1, self.axis.bbox.height) * (top-bottom)
                self.axis.set_ylim(bottom-shift_y, top-shift_y)
            self.draw_idle()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._hover_pos is None or self._pan is not None:
            return
        x_qt, y_qt = self._hover_pos
        ratio = self.device_pixel_ratio or 1.0
        bbox = self.axis.bbox
        x0, x1 = bbox.x0 / ratio, bbox.x1 / ratio
        y_top = self.height() - bbox.y1 / ratio
        y_bot = self.height() - bbox.y0 / ratio
        if not (x0 <= x_qt <= x1 and y_top <= y_qt <= y_bot):
            return
        painter = QPainter(self)
        painter.setPen(QPen(self._crosshair_color, 1.0, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(x_qt, y_top), QPointF(x_qt, y_bot))
        painter.drawLine(QPointF(x0, y_qt), QPointF(x1, y_qt))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._crosshair_dot_color)
        painter.drawEllipse(QPointF(x_qt, y_qt), 3.0, 3.0)
        painter.end()

    def _release(self, event):
        if self._pan is not None:
            px, py, _, axes = self._pan
            if self.navigation_mode == 'box' and event.x is not None and event.y is not None:
                x, y = self.axis.transData.inverted().transform((
                    np.clip(event.x, self.axis.bbox.x0, self.axis.bbox.x1),
                    np.clip(event.y, self.axis.bbox.y0, self.axis.bbox.y1)))
                x0, y0 = self.axis.transData.inverted().transform((px, py))
                if axes != 'y' and abs(event.x-px) >= 5 and abs(x-x0) >= 2:
                    self.axis.set_xlim(sorted((x, x0)))
                if axes != 'x' and abs(event.y-py) >= 5 and self._bounded_y(*sorted((y, y0))):
                    self.axis.set_ylim(sorted((y, y0)))
            self._remember()
            self.draw_idle()
        self._cancel_drag()

    def _cancel_drag(self):
        self._pan = None
        self._rubber.hide()
        self.setCursor(Qt.CursorShape.OpenHandCursor if self.navigation_mode == 'pan'
                       else Qt.CursorShape.CrossCursor)

    def _key(self, event):
        if event.key == 'escape' and self._pan is not None:
            x, y = self._pan[2]
            self.axis.set_xlim(x)
            self.axis.set_ylim(y)
            self._cancel_drag()
            self.draw_idle()

    def fit_y(self):
        self._flush_wheel()
        extrema = visible_extrema(self.axis, self.axis.get_xlim())
        if extrema:
            low, high = extrema
            padding = (high-low)*.05 if high > low else max(abs(low)*.05, .05)
            self.axis.set_ylim(low-padding, high+padding)
            self._remember()
            self.draw_idle()


class SpectrumColorBar(QWidget):
    """Compact 390-700 nm visible spectrum reference strip with live cursor indicator."""
    _STOPS = (
        (0.00, '#6D28D9'),
        (0.14, '#4338CA'),
        (0.26, '#2563EB'),
        (0.38, '#06B6D4'),
        (0.49, '#16A34A'),
        (0.60, '#84CC16'),
        (0.69, '#EAB308'),
        (0.77, '#F97316'),
        (0.90, '#EF4444'),
        (1.00, '#991B1B'),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self._left = 0.085
        self._right = 0.98
        self._view = DISPLAY_BAND
        self._cursor_fraction = None
        self._border_color = QColor('#101828')
        self.setFixedHeight(10)
        self.setToolTip('390–700 nm 物理可见光谱色域标尺')

    def set_bounds(self, left, right):
        self._left, self._right = left, right
        self.update()

    def sync_range(self, axis):
        self._view = axis.get_xlim()
        self.update()

    def set_wavelength(self, nm):
        low, high = self._view
        self._cursor_fraction = (nm - low) / (high - low) if low <= nm <= high else None
        self.update()

    def set_border_color(self, color):
        self._border_color = QColor(color)
        self.update()

    def paintEvent(self, event):
        x0 = self.width() * self._left
        x1 = self.width() * self._right
        span = max(12.0, x1 - x0)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        low, high = self._view
        pixels_per_nm = span / (high - low)
        gradient = QLinearGradient(x0 + (DISPLAY_BAND[0] - low) * pixels_per_nm, 0,
                                   x0 + (DISPLAY_BAND[1] - low) * pixels_per_nm, 0)
        for pos, hex_color in self._STOPS:
            gradient.setColorAt(pos, QColor(hex_color))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.setOpacity(0.85)
        painter.drawRoundedRect(QRectF(x0, 3.0, span, 4.0), 2.0, 2.0)
        if self._cursor_fraction is not None:
            cx = x0 + self._cursor_fraction * span
            painter.setOpacity(1.0)
            painter.setPen(QPen(self._border_color, 1.5))
            painter.setBrush(QColor('#FFFFFF'))
            painter.drawEllipse(QPointF(cx, 5.0), 3.6, 3.6)
        painter.end()


class SpectrumPlot(QWidget):
    def __init__(self, parent=None, *, image_export=False, show_prediction=False):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        actions = QHBoxLayout()
        self.caption = label('标准与实测', role='muted')
        actions.addWidget(self.caption, 1)
        self.visibility = button('显示曲线')
        self.visibility.setToolTip('勾选要显示的光谱或峰高线')
        self.visibility.setMenu(QMenu(self.visibility))
        self.visibility.setEnabled(False)
        self.lock = QCheckBox('锁定视图')
        self.lock.setToolTip('切换光谱时保留当前坐标范围')
        self.focus = QCheckBox('专注看图')
        actions.addWidget(self.visibility)
        actions.addWidget(self.lock)
        actions.addWidget(self.focus)
        self.canvas = SpectrumCanvas(show_prediction=show_prediction)
        self.canvas.layers_changed.connect(self.update_curve_menu)
        if image_export:
            self.image_button = button('导出对比图…', self.export_image)
            self.image_button.setEnabled(False)
            self.canvas.data_available.connect(self.image_button.setEnabled)
            actions.addWidget(self.image_button)
        layout.addLayout(actions)
        self.tools = QWidget()
        tools = WrapLayout(self.tools)
        self.mode = ChoiceButtons((
            ('平移', 'pan', '拖动图形平移；Shift只移动横轴，Ctrl只移动纵轴'),
            ('框选', 'box', '拖出矩形放大；Esc取消')),
            '图形操作')
        tools.addWidget(self.mode)
        self.axes = ChoiceButtons((
            ('双轴', 'both', '滚轮同时缩放横轴和纵轴'),
            ('横轴', 'x', '只缩放或移动横轴'),
            ('纵轴', 'y', '只缩放或移动纵轴')),
            '缩放方向')
        tools.addWidget(self.axes)
        self.back = button('后退', lambda: self.canvas.navigate(-1))
        self.forward = button('前进', lambda: self.canvas.navigate(1))
        self.back.setEnabled(False)
        self.forward.setEnabled(False)
        self.canvas.history_changed.connect(lambda back, forward: (
            self.back.setEnabled(back), self.forward.setEnabled(forward)))
        navigation = QWidget()
        navigation_layout = QHBoxLayout(navigation)
        navigation_layout.setContentsMargins(0, 0, 0, 0)
        for widget in (self.back, self.forward, button('适应高度', self.canvas.fit_y),
                       button('复位', self.canvas.reset)):
            widget.setToolTip({'后退': '返回上一视图', '前进': '恢复下一视图',
                               '适应高度': '按当前可见波段调整纵轴',
                               '复位': '恢复390–700 nm全图；也可双击图形'}[widget.text()])
            navigation_layout.addWidget(widget)
        tools.addWidget(navigation)
        layout.addWidget(self.tools)
        layout.addWidget(self.canvas, 1)
        self.color_bar = SpectrumColorBar(self)
        self.color_bar.sync_range(self.canvas.axis)
        self.canvas.axis.callbacks.connect('xlim_changed', self.color_bar.sync_range)
        self.canvas.bounds_changed.connect(self.color_bar.set_bounds)
        self.canvas.wavelength_hovered.connect(self.color_bar.set_wavelength)
        layout.addWidget(self.color_bar)
        self.position = label('', role='muted')
        self.position.setFont(mono_font(11))
        layout.addWidget(self.position)
        self.mode.currentIndexChanged.connect(self.update_navigation)
        self.axes.currentIndexChanged.connect(self.update_navigation)
        self.canvas.coordinates.connect(self.update_position)
        self.update_navigation()

    def update_navigation(self):
        self.canvas.set_mode(self.mode.currentData())
        self.canvas.zoom_axis = self.axes.currentData()
        self.update_position('')

    def update_position(self, coordinates):
        gesture = '拖动平移' if self.canvas.navigation_mode == 'pan' else '拖框放大'
        axis = {'both': '双轴', 'x': '横轴', 'y': '纵轴'}[self.canvas.zoom_axis]
        self.position.setText(coordinates or f'{axis} · 滚轮缩放 · {gesture} · 双击复位')

    def update_curve_menu(self):
        menu = self.visibility.menu()
        menu.clear()
        for key, line in self.canvas.layers.items():
            action = menu.addAction(line.get_label().replace('&', '&&'))
            action.setCheckable(True)
            action.setChecked(line.get_visible())
            action.toggled.connect(lambda visible, k=key: self.canvas.set_layer_visible(k, visible))
        self.visibility.setEnabled(bool(self.canvas.layers))

    def export_image(self):
        path, _ = QFileDialog.getSaveFileName(self, '导出对比图', '光谱对比.png', 'PNG 图片 (*.png)')
        if not path or self.canvas.legend is None:
            return
        try:
            image = BytesIO()
            self.canvas.figure.savefig(image, format='png', dpi=150, bbox_inches='tight')
            output = QSaveFile(path)
            if not output.open(QIODevice.OpenModeFlag.WriteOnly):
                raise OSError(output.errorString())
            data = image.getvalue()
            if output.write(data) != len(data) or not output.commit():
                raise OSError(output.errorString())
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, '导出对比图失败', str(exc))

    def apply_theme(self, theme='light'):
        self.canvas.apply_theme(theme)
        self.color_bar.set_border_color(theme_tokens(theme)['text'])

    def show_data(self, comparison=None, standard=None, predicted=None, *, peaks=None):
        self.canvas.show_comparison(comparison, standard, predicted, lock=self.lock.isChecked(), peaks=peaks)
