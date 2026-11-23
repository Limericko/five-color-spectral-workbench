"""Read instrument metrics from the validated, selected-column table snapshot.

No spectrum integration, CCT calculation, CRI reconstruction, or file rereading.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, DecimalException, InvalidOperation, localcontext
import re
import unicodedata


@dataclass(frozen=True)
class MetricDefinition:
    key: str
    label: str
    aliases: tuple[str, ...]
    units: tuple[str, ...] = ()


DEFINITIONS = (
    MetricDefinition('flux', '光通量 (lm)', ('光通量', 'luminousflux'), ('lm', '流明')),
    MetricDefinition('cct', '色温 (K)', ('相关色温', '色温', 'cct',
                     'correlatedcolortemperature', 'colortemperature'), ('k', 'kelvin')),
    MetricDefinition('ra', '显色指数 Ra', ('显色指数ra', '一般显色指数ra', '平均显色指数ra',
                     '显色指数', '一般显色指数', 'ra', 'cri', 'crira',
                     'colorrenderingindex', 'colorrenderingindexra')),
    MetricDefinition('r9', 'R9', ('r9', '显色指数r9', '特殊显色指数r9')),
)


def _normalize(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(text))).casefold()


@dataclass(frozen=True)
class TableValue:
    value: Decimal | None = None
    status: str = '未提供'

    @property
    def display(self):
        return decimal_text(self.value) if self.value is not None else self.status


def decimal_text(value, signed=False):
    if value == 0:
        return '0'  # Never turn negative round-off or table -0 into an apparent difference.
    # Keep normal instrument precision; cap pathological exponents/long values.
    text = format(value, 'f') if -8 <= value.adjusted() <= 10 else format(value, '.6g')
    if len(text) > 16:
        text = format(value, '.6g')
    return '+' + text if signed and value > 0 else text


def _match_field(key, definition):
    normalized = _normalize(key)
    compact = re.sub(r'[()[\]]', '', normalized)
    if compact in definition.aliases:
        return True, ''
    for alias in sorted(definition.aliases, key=len, reverse=True):
        for unit in definition.units:
            if compact == alias + unit:
                return True, unit
        # Recognize an explicitly wrong unit, without matching Ra to R9,
        # luminous efficacy to flux, or radiometric flux to luminous flux.
        match = re.fullmatch(re.escape(alias) + r'[\[(]([^()\[\]]+)[\])]', normalized)
        if match:
            return True, match[1]
    return False, ''


def _parse_value(raw, key_unit, definition):
    text = unicodedata.normalize('NFKC', str(raw)).strip().replace('−', '-')
    if text.casefold() in ('', '-', '--', '—', 'n/a', 'na', '未提供', '未测', '未记录'):
        return TableValue()
    if key_unit and key_unit not in definition.units:
        return TableValue(status='单位不符')
    match = re.fullmatch(
        r'([+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d*)?|\d+(?:\.\d*)?|\.\d+)'
        r'(?:[eE][+-]?\d+)?)\s*([A-Za-z]+|流明)?', text)
    if match is None:
        return TableValue(status='无效记录')
    value_unit = (match[2] or '').casefold()
    if value_unit and value_unit not in definition.units:
        return TableValue(status='单位不符')
    try:
        value = Decimal(match[1].replace(',', ''))
    except InvalidOperation:
        return TableValue(status='无效记录')
    if not value.is_finite():
        return TableValue(status='无效记录')
    # Preserve recorded zero and negative Ra/R9; do not replace instrument
    # readings using the application's internally computed chromaticity.
    return TableValue(value=value, status='')


def read_table_metrics(detail):
    # New snapshots preserve duplicate rows. Old snapshots retain the mapping.
    rows = detail.get('metadata_rows')
    if rows is None:
        metadata = detail.get('metadata', {})
        rows = metadata.items() if isinstance(metadata, dict) else metadata
    result = {}
    for definition in DEFINITIONS:
        candidates = []
        for key, raw in rows:
            matched, unit = _match_field(key, definition)
            if matched:
                candidates.append(_parse_value(raw, unit, definition))
        if not candidates:
            result[definition.key] = TableValue()
        elif all(item == candidates[0] for item in candidates):
            result[definition.key] = candidates[0]
        else:
            result[definition.key] = TableValue(status='字段冲突')
    return result


def comparison_rows(validation):
    details = validation.input_details
    target = read_table_metrics(details[0] if len(details) > 0 else {})
    measured = read_table_metrics(details[1] if len(details) > 1 else {})
    rows = []
    for definition in DEFINITIONS:
        a, b = target[definition.key], measured[definition.key]
        difference = '不可比较'
        if a.value is not None and b.value is not None:
            try:
                with localcontext() as context:
                    context.prec = 32
                    difference = decimal_text(a.value - b.value, signed=True)
            except DecimalException:
                pass
        rows.append((definition.label, a.display, b.display, difference))
    return rows
