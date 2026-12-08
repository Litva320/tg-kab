from __future__ import annotations

import re
from datetime import datetime
from typing import Optional, Tuple

from .locations import Location, find_locations, normalize_text, without_locations
from .models import Candidate, FactType


KAB_RE = re.compile(
    r"\b(?:каб(?:и|ів|ами|ів)?|керован(?:і|их|ими)?\s+авіаційн(?:і|их|ими)?\s+бомб(?:и|ами)?|керовані\s+авіабомб(?:и|ами)?|фаб(?:[- ]?\d+)?\s*(?:з\s*умпк)?)\b",
    re.IGNORECASE,
)
LAUNCH_RE = re.compile(
    r"\b(?:пуск\w*|запуск\w*|скид\w*|скидан\w*|летить|летять|курс\w*|напрям\w*|направл\w*|загроз\w*|небезп\w*|пускових|на пуск)\b",
    re.IGNORECASE,
)
TARGET_RE = re.compile(r"\bкаб\w*\s+(?:на|у|в|до)\s+[^\n]{0,35}", re.IGNORECASE)
AFTERMATH_RE = re.compile(
    r"\b(?:влуч\w*|удар\w*|вдар\w*|авіаудар\w*|приліт\w*|пошкодж\w*|зруйн\w*|постраждал\w*|"
    r"вибит\w*|пожеж\w*|наслід\w*|цивільн\w*|інфраструктур\w*|загин\w*|поранен\w*|вбил\w*)\b",
    re.IGNORECASE,
)
FALL_RE = re.compile(
    r"\b(?:впал\w*|упал\w*|падін\w*|падал\w*|не\s+фіксу\w*|локаційно\s+зник\w*|без\s+повторн\w*\s+пуск\w*|без\s+загроз\w*|загроз\w*\s+нема)\b",
    re.IGNORECASE,
)
REPEAT_RE = re.compile(r"\b(?:повторн\w*|ще\s+(?:один|одна|пуск)|знов\w*|нов\w*\s+пуск|трива\w*\s+пуск)", re.IGNORECASE)
OTHER_WEAPON_RE = re.compile(r"\b(?:шах\w*|ланцет\w*|молні\w*|італмас\w*|италмас\w*|ракет\w*|баліст\w*|дрон\w*|бпла|бпл\w*|фпв\w*|fpv\w*)\b", re.IGNORECASE)
COUNT_RE = re.compile(r"\b(\d{1,2})\s*(?:каб\w*|фаб\w*)\b", re.IGNORECASE)
COUNT_RANGE_RE = re.compile(r"\b(\d{1,2})\s*[-–]\s*(\d{1,2})\s*(?:каб\w*|фаб\w*)\b", re.I)
NUMBER_RE = re.compile(r"\b(?:(\d{1,2})(?:\s*[-.]?\s*(?:й|ий|го))?\s+(?:пуск|скидання|хвиля)|(?:пуск|скидання|хвиля)\s*[№#]\s*(\d{1,2}))\b", re.I)
ORDINAL_RE = re.compile(r"\b(перш\w*|друг\w*|трет\w*|четверт\w*|п'ят\w*)\s+(?:пуск\w*|скид\w*|хвил\w*|каб\w*|пустил\w*|запустил\w*|скинул\w*)\b", re.I)
MOVEMENT_RE = re.compile(r"\b(?:курс\w*|напрям\w*|направл\w*|вектор\w*|летить|летять|руха\w*|пряму\w*|проход\w*|проліта\w*|пролет\w*|підліта\w*|наближа\w*|над|біля|поблизу|повз|у\s+бік|в\s+бік)\b", re.I)
POSITION_RE = re.compile(r"\b(?:над|біля|поблизу|повз|проход\w*\s+(?:над|біля)|проліта\w*\s+над|(?:підліта\w*|наближа\w*)\s+до)\s+", re.I)
EXPLICIT_LAUNCH_RE = re.compile(r'\b(?:пуск\w*|запуск\w*|скид\w*|пустил\w*|запустил\w*)\b', re.I)
FALLING_RE = re.compile(r'\b(?:падають|падає|падают|падает|падіння\s+каб\w*)\b', re.I)
BORDER_RE = re.compile(r'\b(?:пролет\w*|перетнул\w*|перетина\w*)\s+(?:дку|кордон)\b', re.I)
BORDER_APPROACH_RE = re.compile(r'\b(?:підліта\w*|наближа\w*)\s+до\s+(?:дку|кордон\w*)\b', re.I)


def _launch_number(text):
    match = NUMBER_RE.search(text)
    if match:
        return int(match.group(1) or match.group(2))
    match = ORDINAL_RE.search(text)
    if match:
        for stem, number in [('перш', 1), ('друг', 2), ('трет', 3), ('четверт', 4), ("п'ят", 5)]:
            if match.group(1).startswith(stem):
                return number
    return 0


def _terse_report(text):
    residue = KAB_RE.sub(' ', without_locations(text))
    return not re.search(r"[а-яіїєґa-z]", residue, re.I) and not re.search(r"\d", residue)


def _places(text):
    match = POSITION_RE.search(text)
    if not match:
        return find_locations(text), (), True, ''
    end = re.search(r",|\b(?:курс\w*|напрям\w*|вектор\w*|до|у\s+бік|в\s+бік)\b", text[match.end():])
    stop = match.end() + end.start() if end else len(text)
    positions = find_locations(text[match.end():stop], ordered=True)
    targets = find_locations(text[:match.start()] + ' ' + text[stop:])
    relation = 'approaching' if re.search(r'підліта|наближа', match.group(0)) else ('over' if 'над' in match.group(0) else 'near')
    return targets or positions, positions, bool(targets), relation
LOCATION_REFERENCE_RE = re.compile(
    r"\b(?:вектор\w*|напрям\w*|направл\w*|курс\w*|у\s+бік|в\s+бік|біля|поблизу)\s+[а-яіїєґ]",
    re.IGNORECASE,
)
LOCATION_PAIR_RE = re.compile(
    r"\b[а-яіїєґ]{3,}\s*[-/]\s*[а-яіїєґ]{3,}\b",
    re.IGNORECASE,
)
COMMUNITY_REFERENCE_RE = re.compile(r"\b[а-яіїєґ-]{4,}\s+громад\w*\b", re.IGNORECASE)
KNOWN_OUT_OF_SCOPE_LOCATION_RE = re.compile(r"\b(?:есман\w*|глухів\w*)\b", re.IGNORECASE)
CONTEXTUAL_FALL_TOKENS = frozenset(
    {
        "попередні",
        "попереднє",
        "попередній",
        "впали",
        "впала",
        "впало",
        "без",
        "повторних",
        "наразі",
        "авіація",
        "відлетіла",
        "відлетіли",
        "відлетів",
        "зникла",
        "зникли",
        "чисто",
        "чистий",
        "район",
        "нема",
        "немає",
        "зараз",
        "поки",
        "далі",
        "все",
        "upd",
        "не",
        "фіксуються",
        "фіксується",
        "локаційно",
        "загрози",
        "загроза",
        "падають", "падає", "падают", "падает", "упали", "упав", "впав",
    }
)
WORD_RE = re.compile(r"[а-яіїєґ']+", re.IGNORECASE)


def _count(text: str) -> int:
    match = COUNT_RE.search(text)
    return int(match.group(1)) if match else 0


def _has_explicit_location(text: str, locations: Tuple[object, ...]) -> bool:
    """Detect a named/directional target, including one outside our scope.

    Allowed locations are returned by the gazetteer.  The extra patterns are
    important for rejected locations: a message such as ``вектор Есмань-
    Глухів`` must not look like a locationless fall update and inherit an
    active Хотінь event.
    """
    if locations:
        return True
    if any(token not in CONTEXTUAL_FALL_TOKENS and not token.startswith("каб") for token in WORD_RE.findall(text)):
        return True
    return bool(
        LOCATION_REFERENCE_RE.search(text)
        or LOCATION_PAIR_RE.search(text)
        or COMMUNITY_REFERENCE_RE.search(text)
        or KNOWN_OUT_OF_SCOPE_LOCATION_RE.search(text)
    )


def _is_contextual_fall(text: str) -> bool:
    if not re.search(r"\b(?:впал\w*|упал\w*|впав|упав|падають|падає|падают|падает)\b", text, re.IGNORECASE):
        return False
    return all(token in CONTEXTUAL_FALL_TOKENS for token in WORD_RE.findall(text))


TERMINAL_TYPES = frozenset({FactType.FALL, FactType.NOT_OBSERVED, FactType.NO_THREAT})
NEGATED_RE = re.compile(
    r"\b(?:не\s+підтвердж\w*|скасован\w*|скасуван\w*|"
    r"нема\w*[^.!?;]{0,55}(?:пуск\w*|скид\w*)|"
    r"не\s+(?:було\s+)?(?:пуск\w*|лет\w*|скид\w*|впал\w*|упал\w*|впав|упав|пада\w*|підліта\w*|наближа\w*|на\s|над\s|біля\s|поблизу\s|курс\w*|руха\w*|пряму\w*|проход\w*)|"
    r"(?:пуск\w*|скид\w*)[^.!?;]{0,55}(?:нема\w*|не\s+було)|"
    r"загроз\w*[^.!?;]{1,55}нема\w*|"
    r"без\s+(?:повторн\w*\s+)?пуск\w*)\b", re.I)
POTENTIAL_RE = re.compile(
    r"\b(?:можлив\w*|ймовір\w*|імовір\w*|ризик\w*|загроз\w*\s+(?:застосуван\w*|пуск\w*)|"
    r"готуються|готов\w*\s+до|можуть|може|очіку\w*|вчора|учора|раніше)\b", re.I)
PREPARATION_RE = re.compile(r'\bзаход\w*\s+(?:ще\s+)?на\s+пуск\w*\b', re.I)
NOT_OBSERVED_RE = re.compile(r"\b(?:не\s+фіксу\w*|локаційно\s+зник\w*)\b", re.I)
NO_THREAT_RE = re.compile(r"\b(?:без\s+загроз\w*|загроз\w*\s+нема\w*)\b", re.I)
ACTUAL_FALL_RE = re.compile(r"\b(?:впал\w*|упал\w*|впав|упав)\b", re.I)
REPEAT_SIGNAL_RE = re.compile(r"\b(?:повторн\w*|ще|знов\w*|нов\w*\s+пуск)\b", re.I)
SPLIT_RE = re.compile(r"(?<=[.!?;])\s*|\n+|,\s*(?=(?:попередн|повторн|ще\b|новий\s+пуск))", re.I)
CURRENT_CLAUSE_RE = re.compile(r",\s*(?=(?:(?:а|але|проте)\s+)?(?:зараз|наразі|щойно|тепер)\b)", re.I)
HISTORICAL_RE = re.compile(
    r"\b(?:вчора|учора|позавчора|раніше|колись|"
    r"минул\w*\s+(?:рок\w*|рік|місяц\w*|тижн\w*|день|дн\w*|доб\w*|літа|весн\w*|осен\w*|зим\w*|"
    r"понеділ\w*|вівтор\w*|серед\w*|четвер\w*|п'ятниц\w*|субот\w*|неділ\w*)|"
    r"на\s+початку\s+(?:літа|весни|осені|зими|року|місяця|тижня)|"
    r"(?:рок\w*|рік|місяц\w*|тижн\w*|день|дні|днів|доби|діб|годин\w*)\s+тому|"
    r"(?:у|в)\s+(?:той\s+день|день\s+трагеді\w*)|того\s+дня)\b", re.I)
NARRATIVE_RE = re.compile(
    r"\b(?:згаду\w*|згадав\w*|спогад\w*|пам'ята\w*|"
    r"розповів|розповіла|розповіли|розповіда\w*|зателефонував\w*|"
    r"коли\s+(?:(?:я|він|вона|ми|вони)\s+)?(?:побач\w*|почув\w*|дізнав\w*))\b", re.I)
ADVICE_RE = re.compile(
    r"\b(?:якщо|якби|як\s+тільки|на\s+випадок|"
    r"наголо\w*[^.!?;]{0,100}\b(?:якщо|як\s+тільки)|"
    r"(?:реагуйте|реагуват\w*)[^.!?;]{0,70}\bколи|"
    r"заклика\w*[^.!?;]{0,70}\bреагуват\w*|приклад\w*|зразок\w*|правила\s+безпеки)\b", re.I)
CURRENT_SECTION_RE = re.compile(
    r"^[^\w«»\"“”„]*(?:(?:а|але|проте)\s+)?(?:зараз|наразі|щойно|тепер|увага|терміново|upd|оновлення)\b", re.I)


def _update_quotes(text, stack):
    pairs = {'«': '»', '“': '”', '„': '“', '"': '"'}
    for char in text:
        if stack and char == stack[-1]:
            stack.pop()
        elif char in pairs:
            stack.append(pairs[char])


def _background_reason(text):
    if HISTORICAL_RE.search(text) or NARRATIVE_RE.search(text):
        return 'historical_context'
    advice = ADVICE_RE.search(text)
    subject = KAB_RE.search(text)
    # A condition after a direct report does not turn the report into advice:
    # 'КАБи летять на Суми, якщо змінять курс - повідомимо'.
    if advice and (not subject or advice.start() < subject.start()):
        return 'non_current_example'
    return None


def _fragment(text: str, published_at: datetime):
    normalized = normalize_text(text)
    if '?' in text:
        return None, "question"
    locations, positions, target_explicit, position_relation = _places(normalized)
    launch_number = _launch_number(normalized)
    kab = bool(KAB_RE.search(normalized))
    if OTHER_WEAPON_RE.search(normalized):
        return None, "other_or_mixed_weapon"
    if AFTERMATH_RE.search(normalized):
        return None, "aftermath"
    if NEGATED_RE.search(normalized):
        return None, "negated"
    if POTENTIAL_RE.search(normalized) or PREPARATION_RE.search(normalized):
        return None, "potential_or_historical"
    if NOT_OBSERVED_RE.search(normalized):
        kind = FactType.NOT_OBSERVED
    elif NO_THREAT_RE.search(normalized):
        kind = FactType.NO_THREAT
    elif ACTUAL_FALL_RE.search(normalized):
        kind = FactType.FALL
    elif FALLING_RE.search(normalized):
        kind = FactType.FALLING
    elif not kab and not (locations and MOVEMENT_RE.search(normalized)):
        return None, "no_kab"
    elif launch_number > 1 or REPEAT_SIGNAL_RE.search(normalized):
        kind = FactType.REPEAT
    elif MOVEMENT_RE.search(normalized) or _terse_report(normalized):
        kind = FactType.DIRECTION
    elif re.search(r"\b(?:загроз\w*|небезп\w*)\b", normalized):
        kind = FactType.THREAT
    elif LAUNCH_RE.search(normalized) or TARGET_RE.search(normalized):
        kind = FactType.LAUNCH
    else:
        return None, "no_current_signal"
    if not kab and kind in TERMINAL_TYPES | {FactType.FALLING} and not _is_contextual_fall(normalized):
        return None, "unbound_context"
    if kind not in TERMINAL_TYPES | {FactType.FALLING} and not locations:
        return None, "outside_scope"
    explicit = _has_explicit_location(normalized, locations)
    if kind in TERMINAL_TYPES | {FactType.FALLING} and not locations and explicit:
        return None, "outside_scope"
    if locations and not positions and (BORDER_RE.search(normalized) or BORDER_APPROACH_RE.search(normalized)):
        positions = (Location('reported:border', '', 'Державний кордон', ()),)
        position_relation = 'border_passed' if BORDER_RE.search(normalized) else 'border_approaching'
    quantity_text = NUMBER_RE.sub(' ', normalized)
    count_range = COUNT_RANGE_RE.search(quantity_text)
    count = int(count_range.group(1)) if count_range else _count(quantity_text)
    count_max = int(count_range.group(2)) if count_range else count
    if count_range and count > count_max:
        return None, 'invalid_count'
    stage = 'launch' if EXPLICIT_LAUNCH_RE.search(normalized) else ('moving' if MOVEMENT_RE.search(normalized) or BORDER_RE.search(normalized) or positions else '')
    return Candidate(kind, text, published_at,
                     tuple(x.key for x in locations), tuple(x.canonical for x in locations),
                     count, kab, explicit, launch_number, count_max,
                     tuple(x.key for x in positions), tuple(x.canonical for x in positions),
                     bool(MOVEMENT_RE.search(normalized)) or _terse_report(normalized), not kab,
                     target_explicit, stage, position_relation), "candidate"


def analyze(text: str, published_at: datetime):
    """Extract independently scoped facts and diagnostic decisions per clause.

    A rejected named target/weapon in this same post blocks locationless
    terminal updates. Never attach its 'previous ones' to another channel.
    """
    fragments = [part.strip() for part in SPLIT_RE.split(text) if part.strip()]
    parsed = []
    background = None
    quotes = []
    unsafe_context = False
    for fragment in fragments:
        # Split a transition out of background text, without separating a
        # live KAB subject from its course/position in an ordinary report.
        sections = CURRENT_CLAUSE_RE.split(fragment) if background or _background_reason(normalize_text(fragment)) else [fragment]
        for part in sections:
            normalized = normalize_text(part)
            if not quotes and CURRENT_SECTION_RE.match(normalized):
                background = None
            # Publication time is not the time of the described event. Keep
            # retrospective/advice context across sentences, including quoted
            # alerts and bare fall updates inside a news story.
            background = _background_reason(normalized) or background
            candidate, reason = _fragment(part, published_at)
            # Ignoring background must not hide a mixed weapon or named
            # non-KAB clause that previously blocked a weaponless course.
            unsafe_context = unsafe_context or reason in {'outside_scope', 'other_or_mixed_weapon'} or (
                reason == 'no_kab' and _has_explicit_location(normalized, ()))
            parsed.append((part, None, background) if background else (part, candidate, reason))
            _update_quotes(part, quotes)
    candidates, decisions = [], []
    for part, candidate, reason in parsed:
        if candidate and (not candidate.locations or candidate.contextual) and unsafe_context:
            candidate, reason = None, "ambiguous_post_context"
        if candidate:
            candidates.append(candidate)
        decisions.append((part, reason))
    # 'Previous fell' must refer to a wave preceding this post's new launch.
    candidates.sort(key=lambda c: 0 if c.fact_type in TERMINAL_TYPES and re.search(r'\bпопередн\w*\b', c.text, re.I) else 1)
    return tuple(candidates), tuple(decisions)


def classify_all(text: str, published_at: datetime) -> Tuple[Candidate, ...]:
    return analyze(text, published_at)[0]


def classify(text: str, published_at: datetime) -> Optional[Candidate]:
    candidates = classify_all(text, published_at)
    return candidates[0] if candidates else None
