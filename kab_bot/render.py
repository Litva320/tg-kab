from __future__ import annotations

from .models import Candidate, Event, FactType


TERMINAL_TYPES = {FactType.FALL, FactType.NOT_OBSERVED, FactType.NO_THREAT}


def render(candidate: Candidate, event: Event, detail=None) -> str:
    prefixes = {
        FactType.LAUNCH: 'Пуск КАБ', FactType.REPEAT: 'Повторний пуск КАБ',
        FactType.DIRECTION: 'КАБи', FactType.THREAT: 'Загроза КАБ',
        FactType.FALL: 'КАБи впали', FactType.NOT_OBSERVED: 'КАБи наразі не фіксуються',
        FactType.FALLING: 'КАБи падають',
        FactType.NO_THREAT: 'Повідомляють про відсутність загрози КАБ',
    }
    title = prefixes[candidate.fact_type]
    if candidate.fact_type in {FactType.LAUNCH, FactType.REPEAT, FactType.DIRECTION}:
        if candidate.stage == 'launch':
            title = 'Повторний пуск КАБ' if candidate.fact_type == FactType.REPEAT else 'Пуск КАБ'
        elif candidate.stage == 'moving':
            title = 'КАБи летять'
    if candidate.fact_type in TERMINAL_TYPES:
        location = ', '.join(candidate.location_labels) or event.location_label
        label = 'Район' if candidate.has_explicit_location else 'Останній напрямок'
        return title + '\n' + label + ': ' + location
    count = detail['count'] if detail else candidate.count
    count_max = detail['count_max'] if detail else candidate.count_max
    if count:
        quantity = str(count) if count_max <= count else '%d–%d' % (count, count_max)
        title += ' (' + quantity + ')'
    targets = detail['target_labels'] if detail else candidate.location_labels
    positions = detail['position_labels'] if detail else candidate.position_labels
    lines = [title]
    if positions:
        relation = detail.get('position_relation', '') if detail else candidate.position_relation
        if not candidate.position_locations:
            place = 'перетнули кордон' if relation == 'border_passed' else ('біля кордону' if relation == 'border_approaching' else ', '.join(positions))
            lines.append('Останнє повідомлене місце: ' + place)
        elif relation == 'border_passed':
            lines.append('Перетнули кордон')
        elif relation == 'border_approaching':
            lines.append('Наближаються до кордону')
        else:
            label = {'over': 'Над', 'near': 'Біля', 'approaching': 'Наближаються до'}.get(relation, 'Повідомлене місце')
            lines.append(label + ': ' + ', '.join(positions))
    if targets and targets != positions:
        label = ('Район' if candidate.has_explicit_location else 'Останній напрямок') if candidate.fact_type == FactType.FALLING else 'Напрямок'
        lines.append(label + ': ' + ', '.join(targets))
    return '\n'.join(lines)
