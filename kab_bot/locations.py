from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Dict, Iterable, List, Tuple


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value.replace('№', '#')).lower()
    value = value.replace("ё", "е").replace("’", "'").replace("ʼ", "'").replace("`", "'")
    value = value.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", value).strip()


@dataclass(frozen=True)
class Location:
    key: str
    hromada: str
    canonical: str
    aliases: Tuple[str, ...]


def _aliases(canonical: str, extra: Iterable[str] = ()) -> Tuple[str, ...]:
    base = normalize_text(canonical)
    values = {base, *(normalize_text(item) for item in extra)}
    # Telegram posts use Ukrainian case endings. Matching a short stem keeps
    # the gazetteer useful without accepting the broad "Сумщина" region name.
    last = base.split()[-1]
    if len(last) >= 5 and last[-1] in "аяеиіьй":
        stem = last[:-1]
        if " " in base:
            values.add(" ".join(base.split()[:-1] + [stem]))
        else:
            values.add(stem)
    return tuple(sorted(values, key=len, reverse=True))


def _location(key: str, hromada: str, canonical: str, extra: Iterable[str] = ()) -> Location:
    return Location(key, hromada, canonical, _aliases(canonical, extra))


# The three communities are deliberately explicit. The settlement lists are
# based on the current administrative composition published by the Ukrainian
# decentralisation portal; no other community is accepted by the classifier.
LOCATIONS: Tuple[Location, ...] = (
    # Сумська громада
    _location("sumy:sumy", "sumy", "Суми", ("місто Суми", "сум", "сумы", "сумах", "сумам", "суму")),
    _location("sumy:bytytsia", "sumy", "Битиця"),
    _location("sumy:vakalivshchyna", "sumy", "Вакалівщина"),
    _location("sumy:velyka-chernechchyna", "sumy", "Велика Чернеччина"),
    _location("sumy:verkhnie-pishchane", "sumy", "Верхнє Піщане"),
    _location("sumy:vilshanka", "sumy", "Вільшанка"),
    _location("sumy:zhyteiske", "sumy", "Житейське"),
    _location("sumy:zahirsk", "sumy", "Загірське"),
    _location("sumy:zelenyi-hai", "sumy", "Зелений Гай"),
    _location("sumy:kardashivka", "sumy", "Кардашівка"),
    _location("sumy:kyriiakivshchyna", "sumy", "Кирияківщина"),
    _location("sumy:lypniak", "sumy", "Липняк"),
    _location("sumy:mykilske", "sumy", "Микільське"),
    _location("sumy:pushkarivka", "sumy", "Пушкарівка"),
    _location("sumy:pishchane", "sumy", "Піщане"),
    _location("sumy:radkivka", "sumy", "Радьківка"),
    _location("sumy:rybtsi", "sumy", "Рибці"),
    _location("sumy:stetskivka", "sumy", "Стецьківка"),
    _location("sumy:trokhymenkove", "sumy", "Трохименкове"),
    _location("sumy:khomyne", "sumy", "Хомине"),
    _location("sumy:shevchenkove", "sumy", "Шевченкове"),
    # Хотінська громада
    _location("khotin:andriivka", "khotin", "Андріївка"),
    _location("khotin:bilovody", "khotin", "Біловоди"),
    _location("khotin:veselivka", "khotin", "Веселівка"),
    _location("khotin:vodolahy", "khotin", "Водолаги"),
    _location("khotin:volodymyrivka", "khotin", "Володимирівка"),
    _location("khotin:zhuravka", "khotin", "Журавка"),
    _location("khotin:kostiantynivka", "khotin", "Костянтинівка"),
    _location("khotin:kindrativka", "khotin", "Кіндратівка"),
    _location("khotin:novokostiantynivka", "khotin", "Новокостянтинівка"),
    _location("khotin:novomykolaivka", "khotin", "Новомиколаївка"),
    _location("khotin:oleksiivka", "khotin", "Олексіївка"),
    _location("khotin:pysarivka", "khotin", "Писарівка"),
    _location("khotin:stepne", "khotin", "Степне"),
    _location("khotin:khotin", "khotin", "Хотінь", ("хотин", "хотіна", "хотіну")),
    # Юнаківська громада
    _location("yunakivka:ivolzhanske", "yunakivka", "Іволжанське"),
    _location("yunakivka:basivka", "yunakivka", "Басівка"),
    _location("yunakivka:varachyne", "yunakivka", "Варачине"),
    _location("yunakivka:kyianytsia", "yunakivka", "Кияниця"),
    _location("yunakivka:korchakivka", "yunakivka", "Корчаківка"),
    _location("yunakivka:loknia", "yunakivka", "Локня"),
    _location("yunakivka:mala-korchakivka", "yunakivka", "Мала Корчаківка"),
    _location("yunakivka:marine", "yunakivka", "Мар'їне", ("марїне", "марьине")),
    _location("yunakivka:mohrytsia", "yunakivka", "Могриця"),
    _location("yunakivka:nova-sich", "yunakivka", "Нова Січ"),
    _location("yunakivka:novenke", "yunakivka", "Новеньке"),
    _location("yunakivka:sadky", "yunakivka", "Садки"),
    _location("yunakivka:khrapivshchyna", "yunakivka", "Храпівщина"),
    _location("yunakivka:yunakivka", "yunakivka", "Юнаківка", ("юнаковка", "юнаківку", "юнаківці")),
    _location("yunakivka:yablunivka", "yunakivka", "Яблунівка"),
)

HROMADA_LABELS: Dict[str, str] = {
    "sumy": "Сумська громада",
    "khotin": "Хотінська громада",
    "yunakivka": "Юнаківська громада",
}


def _compile_location_patterns() -> Tuple[Tuple[re.Pattern[str], Location], ...]:
    patterns: List[Tuple[re.Pattern[str], Location]] = []
    for item in LOCATIONS:
        for alias in item.aliases:
            # Avoid matching the short "сум" stem inside "Сумщина".
            if " " in alias:
                parts = []
                for word in alias.split():
                    stem = word[:-1] if len(word) >= 3 and word[-1] in "аяеиіьйє" else word
                    parts.append(re.escape(stem) + r"[а-яіїєґ]{0,4}")
                pattern = r"(?<![а-яіїєґ])" + r"\s+".join(parts) + r"(?![а-яіїєґ])"
            elif alias in {"сум", "сумськ"}:
                pattern = r"(?<![а-яіїєґ])" + re.escape(alias) + r"(?:и|ах|ам|ами|ою|у)?(?![а-яіїєґ])"
            elif len(alias) <= 4:
                pattern = r"(?<![а-яіїєґ])" + re.escape(alias) + r"(?![а-яіїєґ])"
            else:
                pattern = r"(?<![а-яіїєґ])" + re.escape(alias) + r"[а-яіїєґ]{0,4}(?![а-яіїєґ])"
            patterns.append((re.compile(pattern, re.IGNORECASE), item))

    # Explicit community names are valid targets even when no settlement is named.
    community_aliases = {
        "sumy": ("сумська громада", "сумської громади", "сумській громаді", "сумську громаду"),
        "khotin": ("хотінська громада", "хотінської громади", "хотінській громаді", "хотінську громаду"),
        "yunakivka": ("юнаківська громада", "юнаківської громади", "юнаківській громаді", "юнаківську громаду"),
    }
    for hromada, aliases in community_aliases.items():
        synthetic = Location("hromada:" + hromada, hromada, HROMADA_LABELS[hromada], aliases)
        for alias in aliases:
            patterns.append((re.compile(r"(?<![а-яіїєґ])" + re.escape(alias) + r"(?![а-яіїєґ])", re.IGNORECASE), synthetic))
        stem = {'sumy': 'сумськ', 'khotin': 'хотінськ', 'yunakivka': 'юнаківськ'}[hromada]
        # Shared noun: 'Юнаківської, Хотінської громади'. Require a comma/та
        # immediately after the adjective so a район is never a громада.
        patterns.append((re.compile(r'(?<![а-яіїєґ])' + stem + r'[а-яіїєґ]{0,4}(?![а-яіїєґ])\s*(?=,|та\b)(?=[^.!?;]{0,70}\bгромад)', re.I), synthetic))
    return tuple(patterns)


_LOCATION_PATTERNS = _compile_location_patterns()


def without_locations(text: str) -> str:
    normalized = normalize_text(text)
    # Mask complete names first, including their inflected spelling.
    spans = [(m.start(), m.end()) for pattern, _ in _LOCATION_PATTERNS for m in pattern.finditer(normalized)]
    characters = list(normalized)
    for start, end in spans:
        characters[start:end] = ' ' * (end - start)
    return ''.join(characters)


def find_locations(text: str, ordered: bool = False) -> Tuple[Location, ...]:
    normalized = normalize_text(text)
    matches = []
    for pattern, location in _LOCATION_PATTERNS:
        for match in pattern.finditer(normalized):
            resolved = location
            # 'Хотінь-Юнаківка (громади)' names the communities rather than
            # refining a previous community warning to particular villages.
            if location.key in {'sumy:sumy', 'khotin:khotin', 'yunakivka:yunakivka'} and re.match(
                    r'\s*(?:[-/,]\s*(?:хотін\w*|юнаків\w*|суми))*\s*\(\s*громади\s*\)', normalized[match.end():]):
                resolved = Location('hromada:' + location.hromada, location.hromada,
                                    HROMADA_LABELS[location.hromada], ())
            matches.append((match.start(), match.end(), resolved))
    # Prefer the complete settlement name, not a shorter name inside it.
    matches.sort(key=lambda item: (-(item[1] - item[0]), item[0]))
    spans = []
    seen = set()
    result: List[Location] = []
    for start, end, location in matches:
        if any(start < right and end > left for left, right in spans):
            continue
        spans.append((start, end))
        if location.key not in seen:
            seen.add(location.key)
            result.append((start, location))
    return tuple(item[1] for item in sorted(result, key=(lambda item: item[0]) if ordered else (lambda item: item[1].canonical)))
