"""Reachability and state preservation for the compact workflow."""
import numpy as np

from test_workbench_ui import workbench
from test_group_transfer import setup_ui
from test_performance_workflow import pump


def test_main_window_direct_prediction_entry_and_more_menu(workbench):
    app = workbench
    app.root.deiconify()
    app.root.update()
    assert app.transfer_entry_button.winfo_viewable()
    app.transfer_entry_button.invoke()
    app.root.update()
    assert app.transfer_window.winfo_viewable()
    assert app.transfer_calibration_button.winfo_viewable()
    assert app.transfer_notebook.tab(app.transfer_anchor_page, 'text').startswith('1')
    assert not app.transfer_advanced_panel.winfo_manager()
    assert app.transfer_generate_button.winfo_viewable()
    labels = [app.more_menu.entrycget(i, 'label') for i in range(app.more_menu.index('end')+1)]
    assert '原始五色光谱' in labels and '完整评价与色度' in labels


def test_folded_measurement_and_details_preserve_drafts_batch_and_chart(workbench, tmp_path):
    app = workbench
    app.root.deiconify()
    setup_ui(app, tmp_path)
    batch = app.transfer_batch
    assert app.transfer_measurement_panel.winfo_manager()
    assert not app.transfer_details_panel.winfo_manager()
    app.transfer_actual_levels['orange'].set('123')
    app.transfer_measurement_path.set('draft.csv')
    app.transfer_measurement_button.invoke()
    assert app.transfer_batch is batch
    assert app.transfer_actual_levels['orange'].get() == '123'
    assert app.transfer_measurement_path.get() == 'draft.csv'
    app.transfer_measurement_button.invoke()
    app.transfer_details_button.invoke()
    app.root.update()
    assert app.transfer_record_button.winfo_viewable()
    assert app.transfer_detail_text.winfo_viewable()
    np.testing.assert_array_equal(app.transfer_lines[1].get_ydata(), batch.anchor_comparison.candidate)


def test_advanced_point_change_still_invalidates_and_summary_stays_visible(workbench, tmp_path):
    app = workbench
    setup_ui(app, tmp_path)
    batch = app.transfer_batch
    app.transfer_notebook.select(app.transfer_anchor_page)
    app.transfer_advanced_button.invoke()
    app.transfer_alignment_sample.set('250')
    app.transfer_advanced_button.invoke()
    assert '250' in app.transfer_mode_summary.get()
    assert app.transfer_batch is None and app.transfer_batches[-1] is batch
    assert not app.transfer_confirm.get()
