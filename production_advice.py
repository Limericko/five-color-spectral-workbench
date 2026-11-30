"""Trial PWM levels from earlier, operator-confirmed groups of this task."""
from dataclasses import dataclass
from statistics import median

from calibration_groups import GROUP_CHANNELS


@dataclass(frozen=True)
class LevelAdvice:
    levels: tuple
    source: str
    note: str


def level_advice(batch, group, rows):
    by_id = {r['id']: r for r in rows}
    model = LevelAdvice(tuple(c.suggested for c in group.channels), '模型建议', '') if group.complete else None
    points = []
    for previous in batch.groups:
        if previous.number == group.number:
            break
        row = by_id.get(previous.number, {})
        if row.get('status') == '已确认' and row.get('confirmed_levels'):
            points.append((previous, row, row['confirmed_levels']))
    points = points[-3:]
    if group.number == batch.anchor_group or len(points) < 2:
        reason = '前面至少需要两组已确认实测，才能推算档位。'
        return model or LevelAdvice((), '', ' '.join(filter(None, (group.model_note, reason))))

    fixed = getattr(group.optimization, 'fixed_orange', None)
    levels, limited = [], []
    for i, (_, alias, _, _) in enumerate(GROUP_CHANNELS):
        if i == 0 and fixed is not None:
            levels.append(fixed)
            continue
        # Fixed-A production can have uneven group spacing and custom groups.
        if fixed is not None:
            xs = [actual[0] for _, _, actual in points]
            target = fixed
        else:
            xs = [p.channels[i].reference for p, _, _ in points]
            target = group.channels[i].reference
        if target is None or any(x is None for x in xs):
            xs = [row['number'] for _, row, _ in points]
            target = by_id[group.number]['number']
        ys = [actual[i] for _, _, actual in points]
        slopes = [(ys[b] - ys[a]) / (xs[b] - xs[a])
                  for b in range(1, len(xs)) for a in range(b) if xs[a] != xs[b]]
        if not slopes:
            return model or LevelAdvice((), '', '已确认组缺少不同的参考档位，暂不能推算。')
        estimate = round(ys[-1] + median(slopes) * (target - xs[-1]))
        value = min(4095, max(0, estimate))
        if estimate != value:
            limited.append(f'{alias} 限至 {value}')
        levels.append(value)
    source = '、'.join(str(row['number']) for _, row, _ in points)
    note = f'按已确认第 {source} 组推算，供试调'
    if limited:
        note += ' · ' + '、'.join(limited)
    if not group.complete and group.model_note:
        note += '。原模型：' + group.model_note
    return LevelAdvice(tuple(levels), '已确认组推算', note)
