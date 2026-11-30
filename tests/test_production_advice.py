from dataclasses import replace
from types import SimpleNamespace

from production_advice import level_advice
from test_production_store import base, curves


def test_seventh_group_uses_only_prior_confirmations_and_keeps_fixed_orange(base):
    target = replace(base.groups[6], optimization=SimpleNamespace(fixed_orange=2000, acceptable=False),
                     model_note='超出标定范围')
    batch = replace(base, groups=(*base.groups[:6], target, *base.groups[7:]))
    rows = [dict(id=g.number, number=g.number, status='未测') for g in batch.groups]
    for idx, levels in ((3, (1000, 500, 800, 160, 30)), (5, (1500, 700, 1200, 240, 50))):
        rows[idx].update(status='已确认', confirmed_levels=levels)
    rows[4].update(status='待复核', confirmed_levels=(4095,) * 5)
    rows[7].update(status='已确认', confirmed_levels=(0,) * 5)
    advice = level_advice(batch, target, rows)
    assert advice.levels == (2000, 900, 1600, 320, 70)
    assert advice.source == '已确认组推算' and '4、6' in advice.note and '超出' in advice.note
    assert not target.complete
    rows[3]['status'] = '输入未保存'
    assert not level_advice(batch, target, rows).levels
    assert level_advice(batch, base.groups[2], rows).levels == base.anchor_levels


def test_hardware_limits_and_irregular_reference_steps(base):
    rows = [dict(id=g.number, number=g.number, status='未测') for g in base.groups]
    rows[4].update(status='已确认', confirmed_levels=(1000, 1200, 1400, 1500, 200))
    rows[5].update(status='已确认', confirmed_levels=(3000, 1100, 1450, 1600, 0))
    advice = level_advice(base, base.groups[6], rows)
    assert advice.levels[0] == 4095 and advice.levels[-1] == 0
    assert 'A 限至 4095' in advice.note and 'UV 限至 0' in advice.note
    assert advice.levels[1] == round(1100 - 100 * (730 - 597) / (597 - 525))
