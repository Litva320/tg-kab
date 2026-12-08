from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Tuple


class FactType(str, Enum):
    LAUNCH = "launch"
    REPEAT = "repeat"
    DIRECTION = "direction"
    FALL = "fall"
    FALLING = "falling"
    NOT_OBSERVED = "not_observed"
    NO_THREAT = "no_threat"
    THREAT = "threat"


@dataclass(frozen=True)
class SourceMessage:
    channel: str
    message_id: int
    text: str
    published_at: datetime
    received_at: datetime
    edited: bool = False
    reply_to_message_id: int = 0


@dataclass(frozen=True)
class Candidate:
    fact_type: FactType
    text: str
    published_at: datetime
    locations: Tuple[str, ...]
    location_labels: Tuple[str, ...]
    count: int = 0
    has_kab_term: bool = True
    # True when the source explicitly points to a direction/place, even if
    # that place is outside the three allowed hromadas.  Such a message must
    # never inherit the location of an unrelated active event.
    has_explicit_location: bool = False
    launch_number: int = 0
    count_max: int = 0
    position_locations: Tuple[str, ...] = ()
    position_labels: Tuple[str, ...] = ()
    movement: bool = False
    contextual: bool = False
    target_explicit: bool = True
    stage: str = ''
    position_relation: str = ''


@dataclass(frozen=True)
class Event:
    event_id: int
    location_key: str
    location_label: str
    last_at: datetime
    active: bool
