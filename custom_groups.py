"""Stable group identity, display order and end additions without rewriting measurements."""
from dataclasses import replace
import re
import uuid

BASE_IDS = tuple(range(1, 12))
MAX_GROUPS = 128


def group_ids(batch):
    return tuple(g.number for g in batch.groups)


def get_group(batch, identity):
    for group in batch.groups:
        if group.number == identity:
            return group
    raise ValueError('组不存在，请重新选择。')


def display_number(batch, identity):
    try:
        return group_ids(batch).index(identity) + 1
    except ValueError as exc:
        raise ValueError('组不存在，请重新选择。') from exc


def group_caption(batch):
    return '十一组' if len(batch.groups) == 11 else f'{len(batch.groups)}组'


def comparison_mode(batch, identity):
    from group_transfer import MATLAB_MODE
    return MATLAB_MODE if identity not in BASE_IDS else batch.mode


def parse_additions(text, *, predict, existing_count):
    if predict:
        parts = re.split(r'[\s,，;；]+', text.strip())
        if not parts or any(not re.fullmatch('[0-9]{1,4}', p) or not 0 <= int(p) <= 4095 for p in parts):
            raise ValueError('填写每组固定A档位，0–4095整数，用逗号或空格分隔。')
        values = tuple(map(int, parts))
    else:
        if not re.fullmatch('[0-9]{1,3}', text.strip()) or int(text) < 1:
            raise ValueError('新增组数须为正整数。')
        values = (None,) * int(text)
    if existing_count + len(values) > MAX_GROUPS:
        raise ValueError(f'每个设备任务最多{MAX_GROUPS}组，请减少本次添加数量。')
    return values


def validate_order(groups):
    ids = tuple(g.number for g in groups)
    if (not 11 <= len(ids) <= MAX_GROUPS or any(type(n) is not int or n < 1 for n in ids)
            or len(set(ids)) != len(ids) or tuple(n for n in ids if n in BASE_IDS) != BASE_IDS):
        raise ValueError('分组须保留原十一组及其顺序，新增组标识不能重复。')
    # Only prepend and append are supported, never insertion inside the base ladder.
    offset = ids.index(1)
    if ids[offset:offset+11] != BASE_IDS:
        raise ValueError('新增组只能位于原首组之前或末组之后。')
    identities = [g.custom_identity for g in groups if g.number not in BASE_IDS]
    if (len(set(identities)) != len(identities) or any(
            not isinstance(v, str) or not re.fullmatch('[0-9a-f]{32}', v) for v in identities)):
        raise ValueError('新增组身份无效或重复。')


def extend_batch(api, batch, position, values, *, use_saved_reference=False):
    from calibration_groups import GROUP_CHANNELS
    import group_transfer as gt
    from runtime_support import verify_snapshots
    if position not in ('before', 'after') or not values:
        raise ValueError('请选择首组前或末组后，并填写新增组。')
    if len(batch.groups) + len(values) > MAX_GROUPS:
        raise ValueError(f'每个设备任务最多{MAX_GROUPS}组。')
    if any(v is not None and (type(v) is not int or not 0 <= v <= 4095) for v in values):
        raise ValueError('固定A档位须为0–4095整数。')
    snapshots = () if use_saved_reference else batch.snapshots
    verify_snapshots(snapshots)
    if any(v is not None for v in values):
        from group_optimization import SpectralModel, predict_custom_group
        model = SpectralModel(api, dict(batch.curves), batch.standard, batch.anchor_measured,
            batch.anchor_levels, batch.anchor_comparison.alignment_sample or 299,
            batch.optimization.allow_low if batch.optimization else False)
    next_id = max(group_ids(batch))+1
    added = []
    for index, value in enumerate(values):
        identity = next_id+index
        if value is None:
            channels = tuple(gt.TransferChannel(k, alias, None, anchor, None, None, None, None,
                '自定义组 · 手动调测') for (k,alias,_,_),anchor in zip(GROUP_CHANNELS,batch.anchor_levels))
            added.append(gt.TransferGroup(identity, channels, model_note='待录入实测'))
        else:
            added.append(predict_custom_group(api, batch, model, identity, value))
        added[-1] = replace(added[-1], custom_identity=uuid.uuid4().hex)
    groups = (*added, *batch.groups) if position == 'before' else (*batch.groups, *added)
    validate_order(groups)
    verify_snapshots(snapshots)
    return replace(batch, groups=groups)


def layout_for(batch):
    return tuple({'base':g.number} if g.number in BASE_IDS else
        {'fixed_orange':g.optimization.fixed_orange if g.optimization else None} for g in batch.groups)


def validate_layout(layout):
    if not isinstance(layout, tuple) or not 11 <= len(layout) <= MAX_GROUPS:
        raise ValueError('模板分组格式无效。')
    base = []
    for item in layout:
        if not isinstance(item, dict):
            raise ValueError('模板分组格式无效。')
        if set(item) == {'base'} and type(item['base']) is int and item['base'] in BASE_IDS:
            base.append(item['base'])
        elif set(item) == {'fixed_orange'} and (item['fixed_orange'] is None or (
                type(item['fixed_orange']) is int and 0 <= item['fixed_orange'] <= 4095)):
            pass
        else:
            raise ValueError('模板分组档位无效。')
    if tuple(base) != BASE_IDS:
        raise ValueError('模板须保留原十一组。')
    offset = next(i for i,v in enumerate(layout) if v.get('base') == 1)
    if tuple(v.get('base') for v in layout[offset:offset+11]) != BASE_IDS:
        raise ValueError('模板只支持首尾加组。')


def apply_layout(api, batch, layout):
    if not layout:
        return batch
    validate_layout(layout)
    offset = next(i for i,v in enumerate(layout) if v.get('base') == 1)
    for side, items in (('before',layout[:offset]), ('after',layout[offset+11:])):
        if items:
            batch = extend_batch(api, batch, side, tuple(v['fixed_orange'] for v in items))
    return batch


def merge_groups(current, incoming):
    """Merge an extension/smaller backup. Reject divergent additions before mutation."""
    from session_store import record_signature
    left, right = {g.number:g for g in current.groups}, {g.number:g for g in incoming.groups}
    for key in left.keys() & right.keys():
        if key not in BASE_IDS and record_signature(left[key]) != record_signature(right[key]):
            raise ValueError('同一批次的新增组存在冲突，请分别保留记录，未合并覆盖。')
    if left.keys() <= right.keys():
        larger, smaller = incoming.groups, group_ids(current)
    elif right.keys() <= left.keys():
        larger, smaller = current.groups, group_ids(incoming)
    else:
        raise ValueError('同一批次在两处新增了不同分组，请分别保留记录。')
    if tuple(g.number for g in larger if g.number in set(smaller)) != smaller:
        raise ValueError('同一批次分组顺序冲突，未合并覆盖。')
    return tuple(left.get(g.number, g) for g in larger)
