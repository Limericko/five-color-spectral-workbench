"""Reuse plot artists; lay out on geometry/data changes, not every repaint."""
import math
import time
from types import SimpleNamespace

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from spectrum_display import DISPLAY_BAND, reset_spectrum_view


class WorkbenchCanvas(FigureCanvasTkAgg):
    def __init__(self, *args, **kwargs):
        self._layout_size = None
        self._frame_after = self._settle_after = None
        self._pending_size = None
        self._resizing = self._drawing = self._disposed = False
        self._last_draw = self._draw_cost = 0.
        self._wheel_time = 0.
        self._wheel_entry = None
        self.settled_container = False
        super().__init__(*args, **kwargs)
        widget = self.get_tk_widget()
        widget._workbench_plot_canvas = self
        self.get_tk_widget().bind('<Map>', self._mapped, add='+')
        self.get_tk_widget().bind('<Unmap>', self._suspend, add='+')
        self.get_tk_widget().bind('<Destroy>', self._dispose, add='+')
        self.mpl_connect('scroll_event', self._zoom_at_pointer)

    def _cancel(self, name):
        identifier = getattr(self, name)
        if identifier is not None:
            self.get_tk_widget().after_cancel(identifier)
            setattr(self, name, None)

    def _mapped(self, _event=None):
        # Configure can arrive before a notebook page is mapped. In that case
        # resize() remembers the size but cannot start its settling timer yet.
        if self._disposed:
            return
        if self._resizing or self._pending_size is not None:
            self._cancel('_settle_after')
            self._settle_after = self.get_tk_widget().after(100,self._finish_resize)
        self.invalidate_layout()
        self.draw_idle()

    def _suspend(self, _event=None):
        for name in ('_frame_after', '_settle_after', '_idle_draw_id'):
            self._cancel(name)
        self._resizing = False
        self._wheel_entry = None

    def _dispose(self, event):
        if event.widget is self.get_tk_widget():
            self._suspend()
            self._disposed = True

    def resize(self, event):
        """Coalesce BOTH Tk image allocations and Agg paints to the latest size."""
        size = (max(1, event.width), max(1, event.height))
        if self._disposed or size == self._pending_size:
            return
        if self._pending_size is None and size == tuple(map(round, self.figure.bbox.size)):
            return
        self._pending_size = size
        if self.settled_container:
            self._resizing = False
            self._layout_size = None
            self.draw_idle()
            return
        self._resizing = True
        self._cancel('_settle_after')
        if self.get_tk_widget().winfo_ismapped():
            self._settle_after = self.get_tk_widget().after(100, self._finish_resize)
            self.draw_idle()

    def _finish_resize(self):
        self._settle_after = None
        self._resizing = False
        self._layout_size = None
        self._cancel('_frame_after')
        self.draw()

    def end_wheel_gesture(self):
        self._wheel_entry = None

    def scroll_event_windows(self, event):
        widget = self.get_tk_widget()
        if widget.winfo_containing(event.x_root, event.y_root) is widget:
            super().scroll_event_windows(event)
            return 'break'

    def _zoom_at_pointer(self, event):
        axis = event.inaxes
        toolbar = self.toolbar
        if (axis is None or not axis.get_navigate() or event.xdata is None
                or event.ydata is None or not math.isfinite(event.step) or not event.step
                or not any(line.get_visible() and len(line.get_xdata()) > 1 for line in axis.lines)):
            return
        # Do not interrupt a drag that is already in progress.
        if toolbar is not None and (getattr(toolbar, '_pan_info', None)
                                    or getattr(toolbar, '_zoom_info', None)):
            return
        factor = 1.2 ** -max(-5, min(5, event.step))
        limits = []
        for direction, anchor in (('x', event.xdata), ('y', event.ydata)):
            transform = getattr(axis, direction + 'axis').get_transform()
            old = transform.transform(getattr(axis, 'get_' + direction + 'lim')())
            center = float(transform.transform([anchor])[0])
            scaled = center + (old - center) * factor
            new = transform.inverted().transform(scaled)
            minimum_span = max(1e-300, max(abs(value) for value in new) * 1e-12)
            if (not all(math.isfinite(value) for value in new)
                    or not minimum_span < abs(new[1] - new[0]) < 1e300):
                return
            limits.append(new)
        if toolbar is not None and toolbar._nav_stack() is None:
            toolbar.push_current()
        now = time.monotonic()
        continuing = (toolbar is not None and now - self._wheel_time < .35
                      and self._wheel_entry is not None
                      and toolbar._nav_stack() is self._wheel_entry)
        axis.set_xlim(limits[0])
        axis.set_ylim(limits[1])
        if toolbar is not None:
            if continuing:
                # Replace the gesture's last endpoint, retaining its starting view.
                toolbar._nav_stack.back()
            toolbar.push_current()
            self._wheel_entry = toolbar._nav_stack()
        self._wheel_time = now
        self.draw_idle()

    def invalidate_layout(self):
        self._layout_size = None

    def draw(self):
        if self._disposed or self._drawing or not self.get_tk_widget().winfo_ismapped():
            return
        self._cancel('_frame_after')
        start = time.monotonic()
        self._drawing = True
        try:
            if self._pending_size is not None:
                width, height = self._pending_size
                self._pending_size = None
                super().resize(SimpleNamespace(width=width, height=height))
            size = tuple(self.figure.bbox.size)
            precise = not self._resizing
            self.figure.set_layout_engine(
                'constrained' if precise and self._layout_size != size else 'none')
            super().draw()
            if precise:
                self._layout_size = size
        finally:
            self.figure.set_layout_engine('none')
            self._drawing = False
            self._last_draw = time.monotonic()
            self._draw_cost = self._last_draw - start

    def draw_idle(self):
        if (self._disposed or self._drawing or self._frame_after is not None
                or not self.get_tk_widget().winfo_ismapped()):
            return
        interval = max(.033, min(.12, self._draw_cost))
        delay = max(1, round((self._last_draw + interval - time.monotonic()) * 1000))
        def paint():
            self._frame_after = None
            self.draw()
        self._frame_after = self.get_tk_widget().after(delay, paint)


class SpectrumPresenter:
    def __init__(self, app):
        self.app = app
        a, b = app.ax_spectrum, app.ax_residual
        self.main = [a.plot([], [], lw=1.7, label='标准')[0],
                     a.plot([], [], lw=1.8, linestyle=(0, (5, 2.5)), label='理论重建')[0],
                     a.plot([], [], lw=1.6, linestyle=(0, (7, 2, 1.5, 2)), label='实测')[0]]
        self.residual = [b.plot([], [], lw=1.2, linestyle=(0, (5, 2.5)))[0],
                         b.plot([], [], lw=1.2, linestyle=(0, (7, 2, 1.5, 2)))[0]]
        self.zero = b.axhline(0, lw=.6)
        self.placeholder = a.text(.5, .5, '从“数据与标定”准备光谱，然后计算配比\n导入本次实测后，在这里比较差异',
                                  transform=a.transAxes, ha='center', va='center',
                                  fontsize=11, linespacing=1.8)
        self.source_placeholder = app.ax_sources.text(
            .5, .5, '计算后显示五路原始光谱与峰位', transform=app.ax_sources.transAxes, ha='center')
        self.sources, self.annotations = [], []
        for _, spec in app.display_specs:
            self.sources.append(app.ax_sources.plot(
                [], [], lw=1.7, label=f'{app.domain.LED_CHANNEL[spec.key]} {spec.display_name}')[0])
            self.annotations.append(app.ax_sources.annotate(
                '', (0, 0), xytext=(0, 9), textcoords='offset points', ha='center', fontsize=9))
        b.set_ylabel('差值\n标准−实测', fontsize=9)
        b.set_xlabel('波长 / nm', fontsize=9)
        a.tick_params(labelbottom=False)
        self.last_result = self.last_validation = self.last_sources = None
        self.theme = None
        self.initialized = False
        self.legend_kind = None
        self.last_theory_visible = None
        self.last_residual_visible = None

    def update(self, preserve_view=False):
        app, r, v, c = self.app, self.app.reconstruction, self.app.validation, self.app.colors
        changed = not self.initialized or r is not self.last_result or v is not self.last_validation
        themed = self.theme != app.theme
        show_theory = app.show_theory_var.get()
        show_residual = app.show_residual_var.get() and r is not None and (show_theory or v is not None)
        residual_changed = self.last_residual_visible != show_residual
        visibility_changed = self.last_theory_visible != show_theory or residual_changed
        a, b, source = app.ax_spectrum, app.ax_residual, app.ax_sources
        view = (a.get_xlim(), a.get_ylim(), b.get_ylim())
        if residual_changed:
            b.set_visible(show_residual)
            b.set_in_layout(show_residual)
            a.set_subplotspec(app.plot_grid[0] if show_residual else app.plot_grid[:, 0])
            a.tick_params(labelbottom=not show_residual)
            a.set_xlabel('' if show_residual else '波长 / nm', fontsize=9)
            app.canvas.invalidate_layout()
        if changed or visibility_changed:
            b.set_ylabel('差值\n标准−理论/实测' if show_theory else '差值\n标准−实测', fontsize=8)
            self.placeholder.set_visible(r is None)
            self.zero.set_visible(r is not None and (show_theory or v is not None))
            self.main[0].set_visible(r is not None)
            self.main[1].set_visible(r is not None and show_theory)
            self.residual[0].set_visible(r is not None and show_theory)
            self.main[2].set_visible(v is not None)
            self.residual[1].set_visible(v is not None)
        if changed:
            if r is not None:
                self.main[0].set_data(r.wavelengths, r.target)
                self.main[1].set_data(r.wavelengths, r.reconstructed)
                self.residual[0].set_data(r.wavelengths, r.residual)
                a.set_ylabel(r.unit or '强度（单位未知）', fontsize=9)
                if v is not None:
                    self.main[2].set_data(v.wavelengths, v.measured)
                    self.residual[1].set_data(v.wavelengths, v.residual)
                for axis in (a, b):
                    axis.relim(visible_only=True)
                    axis.autoscale(enable=True, axis='both')
                    reset_spectrum_view(axis)
            else:
                for axis in (a, b):
                    axis.set(xlim=DISPLAY_BAND, ylim=(0, 1))
                    reset_spectrum_view(axis)
                a.set_ylabel('')
        if changed or visibility_changed:
            kind = (r is not None, v is not None, show_theory)
            if kind != self.legend_kind:
                if a.get_legend() is not None:
                    a.get_legend().remove()
                if r is not None:
                    a.legend(handles=[line for line in self.main if line.get_visible()], loc='upper left',
                             bbox_to_anchor=(0, 1.15), ncol=3, frameon=False, fontsize=9)
                self.legend_kind = kind
            if changed and not preserve_view:
                app.plot_toolbar.update()
            if changed and r is not self.last_result:
                app.canvas.invalidate_layout()
        source_changed = not self.initialized or app.source_spectra is not self.last_sources
        if source_changed:
            spectra = app.source_spectra
            self.source_placeholder.set_visible(not spectra)
            for line, annotation, (_, spec) in zip(self.sources, self.annotations, app.display_specs):
                line.set_visible(bool(spectra))
                annotation.set_visible(bool(spectra))
                if spectra:
                    spectrum = spectra[spec.key]
                    peak = int(app.domain.np.argmax(spectrum.intensities))
                    line.set_data(spectrum.wavelengths, spectrum.intensities)
                    annotation.xy = (spectrum.wavelengths[peak], spectrum.intensities[peak])
                    annotation.set_text(f'{spectrum.wavelengths[peak]:g} nm')
                    annotation.set_visible(DISPLAY_BAND[0] <= spectrum.wavelengths[peak] <= DISPLAY_BAND[1])
            if spectra:
                source.relim(visible_only=True)
                source.autoscale(enable=True)
                source.margins(y=.2)
                reset_spectrum_view(source)
                source.set_xlabel('波长 / nm')
                units = {s.unit for s in spectra.values()}
                source.set_ylabel(next(iter(units)) if len(units) == 1 and next(iter(units)) else '强度')
                if source.get_legend() is None:
                    source.legend(frameon=False, ncol=5, loc='upper right', fontsize=9)
                source.get_legend().set_visible(True)
            else:
                source.set(xlim=DISPLAY_BAND, ylim=(0, 1))
                reset_spectrum_view(source)
                if source.get_legend() is not None:
                    source.get_legend().set_visible(False)
            app.source_canvas.invalidate_layout()
        if themed:
            for axis in (a, b, source):
                app._style_axes(axis)
            self.placeholder.set_color(c['muted'])
            self.source_placeholder.set_color(c['muted'])
            self.zero.set_color(c['muted'])
            app.canvas.invalidate_layout()
            app.source_canvas.invalidate_layout()
            for line, key in zip(self.main, ('target', 'model', 'measured')):
                line.set_color(c[key])
            for line, key in zip(self.residual, ('model', 'measured')):
                line.set_color(c[key])
            for line, annotation, (_, spec) in zip(self.sources, self.annotations, app.display_specs):
                line.set_color(app.channel_colors[app.theme][spec.key])
                annotation.set_color(c['text'])
        for axis, lines in ((a, self.main), (source, self.sources)):
            legend = axis.get_legend()
            if legend is not None:
                # Legend handles are copies, so theme changes must recolor them explicitly.
                for handle, line in zip(legend.get_lines(), (line for line in lines if line.get_visible())):
                    handle.set_color(line.get_color())
                for text in legend.get_texts():
                    text.set_color(c['muted'])
        if preserve_view and changed:
            a.set_xlim(view[0])
            a.set_ylim(view[1])
            b.set_ylim(view[2])
        if changed or themed or visibility_changed:
            app.canvas.draw_idle()
        if source_changed or themed:
            app.source_canvas.draw_idle()
        self.initialized = True
        self.last_result, self.last_validation = r, v
        self.last_sources, self.theme = app.source_spectra, app.theme
        self.last_theory_visible = show_theory
        self.last_residual_visible = show_residual
