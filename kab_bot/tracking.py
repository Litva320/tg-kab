"""Persist reported directions/places without extrapolating a flight path."""
from datetime import datetime, timedelta
import re

from .database import stamp
from .models import FactType


CONTEXT_WINDOW = timedelta(minutes=3)
REPEAT_WINDOW = timedelta(seconds=90)


def message_waves(database, waves, channel, message_id):
    if not message_id:
        return []
    return [(wave, targets) for wave, targets in waves
            if any(row['message_id'] == message_id and row['kind'] not in {'fall', 'not_observed', 'no_threat'}
                   for row in database.source_observations(wave['id'], channel))]


def latest_source_waves(database, waves, message):
    result = []
    for wave, targets in waves:
        rows = database.source_observations(wave['id'], message.channel)
        if rows:
            last = max(datetime.fromisoformat(row['published_at']) for row in rows)
            if timedelta(0) <= message.published_at - last <= CONTEXT_WINDOW:
                result.append((wave, targets))
    return result


def merge_details(database, wave_id, candidate, targets, launch_number=0):
    old = database.details(wave_id)
    # Older installations already have targets and notifications. Seed their
    # state lazily; never replay historical notices during migration.
    if old is None:
        known = database.connection.execute('SELECT kind,published_at FROM notifications WHERE wave_id=? ORDER BY id DESC LIMIT 1', (wave_id,)).fetchone()
        old = {
            'launch_number': launch_number, 'count': 0, 'count_max': 0,
            'target_keys': tuple(row['location'] for row in targets),
            'target_labels': tuple(row['label'] for row in targets),
            'position_keys': (), 'position_labels': (),
            'position_relation': '', 'stage': '',
            'updated_at': known['published_at'] if known else stamp(candidate.published_at),
        }
    if candidate.published_at < datetime.fromisoformat(old['updated_at']):
        return old, False, True
    detail = dict(old)
    if candidate.launch_number:
        detail['launch_number'] = candidate.launch_number
    if candidate.count:
        detail['count'], detail['count_max'] = candidate.count, candidate.count_max or candidate.count
    if candidate.target_explicit:
        detail['target_keys'], detail['target_labels'] = candidate.locations, candidate.location_labels
    if candidate.position_locations:
        detail['position_keys'], detail['position_labels'] = candidate.position_locations, candidate.position_labels
        detail['position_relation'] = candidate.position_relation
    # Course paraphrases confirm the same state; an explicit movement verb
    # or reported position marks actual progression from a launch.
    if candidate.fact_type == FactType.FALLING:
        detail['stage'] = 'falling'
    elif not detail['stage']:
        detail['stage'] = candidate.stage
    elif detail['stage'] == 'launch' and candidate.stage == 'moving' and (candidate.position_locations or re.search(r'\b(?:летить|летять|руха\w*|пряму\w*|пролет\w*|підліта\w*|наближа\w*)\b', candidate.text, re.I)):
        detail['stage'] = 'moving'
    changed = any(detail[key] != old[key] for key in ('launch_number', 'count', 'count_max', 'position_keys', 'position_relation'))
    changed = changed or bool(old['stage']) and detail['stage'] != old['stage']
    detail['updated_at'] = stamp(candidate.published_at)
    return detail, changed, False


def record_route(database, wave_id, candidate):
    if candidate.target_explicit:
        database.add_route_step(wave_id, 'direction', candidate.locations, candidate.location_labels, candidate.published_at)
    database.add_route_step(wave_id, 'position', candidate.position_locations, candidate.position_labels, candidate.published_at)


def inferred_number(database, waves, candidate, compatible):
    if candidate.launch_number:
        return candidate.launch_number
    related = [(wave, targets) for wave, targets in waves
               if any(any(compatible(key, row['location']) for key in candidate.locations) for row in targets)]
    if candidate.fact_type == FactType.REPEAT and related:
        previous = database.details(related[0][0]['id'])
        if previous and previous['launch_number']:
            return previous['launch_number'] + 1
    if candidate.fact_type == FactType.LAUNCH or (candidate.fact_type == FactType.DIRECTION and re.search(r'\b(?:пуск\w*|скид\w*)\b', candidate.text, re.I)):
        return 1
    return 0
