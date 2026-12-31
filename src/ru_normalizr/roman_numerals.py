from __future__ import annotations

import re

import roman

from ._morph import canonicalize_case, parse_word, word_is_known
from .abbreviation_context import detached_heading_case
from .constants import KNOWN_ABBREVIATIONS
from .numerals._constants import is_exact_unit_token
from .numerals._helpers import get_numeral_case
from .numerals._hyphen import is_safe_numeric_hyphen_unit
from .ordinal_utils import (
    choose_noun_parse,
    noun_parse_case,
    render_ordinal,
    render_ordinal_from_noun_parse,
    render_ordinal_from_noun_word,
)
from .text_context import normalize_context_token, simple_tokenize
from .text_scan import compile_scan

_ROMAN_ABBREVIATION_EXCEPTIONS = frozenset(
    {
        *(abbr for abbr in KNOWN_ABBREVIATIONS if re.fullmatch(r"[A-Z-]+", abbr)),
        "DC",
        "MD",
        "CV",
        "CI",
        "DI",
        "MC",
        "CM",
        "MM",
    }
)

_REGNAL_CASE_CONTEXT = {
    "в": "loct",
    "во": "loct",
    "на": "loct",
    "о": "loct",
    "об": "loct",
    "обо": "loct",
    "при": "loct",
    "к": "datv",
    "ко": "datv",
    "по": "datv",
    "с": "gent",
    "со": "gent",
    "из": "gent",
    "от": "gent",
    "до": "gent",
    "у": "gent",
    "без": "gent",
    "для": "gent",
    "около": "gent",
    "после": "gent",
    "ради": "gent",
    "между": "ablt",
    "над": "ablt",
    "под": "ablt",
    "перед": "ablt",
    "пред": "ablt",
}
_ROMAN_CONTEXT_LEMMAS = frozenset(
    {
        "век",
        "столетие",
        "тысячелетие",
        "глава",
        "раздел",
        "часть",
        "том",
        "книга",
        "квартал",
        "выпуск",
    }
)
_ROMAN_HEADING_LEMMAS = frozenset(
    {"глава", "раздел", "часть", "том", "книга", "квартал", "выпуск"}
)
# Bibliographic heading markers that keep their abbreviated spelling in speech:
# only the roman numeral after them becomes an ordinal, and it agrees with the
# gender of the word the abbreviation stands for.
_ROMAN_HEADING_ABBREVIATION_LEMMAS = {
    "т": "том",
    "кн": "книга",
    "гл": "глава",
    "разд": "раздел",
    "ч": "часть",
}
_ROMAN_ABBREVIATION_TO_CONTEXT = {
    "в": ("век", "sing"),
    "вв": ("век", "plur"),
    "кв": ("квартал", "sing"),
    "стол": ("столетие", "sing"),
}
# «стол» без точки — обычное существительное, а не «столетие»: сокращённое
# чтение допустимо только для написания с точкой.
_ROMAN_DOT_ONLY_ABBREVIATIONS = frozenset({"стол"})
_ROMAN_SHARED_SEPARATOR_PATTERN = compile_scan(r"(\s*,\s*|\s+(?:и|или)\s+)")
_ROMAN_SERIES_ITEM_PATTERN = r"[IVXLCDM]+(?:(?:\s*,\s*|\s+(?:и|или)\s+)[IVXLCDM]+)+"
_ROMAN_CONTEXT_WORD_PATTERN = r"[A-Za-zА-ЯЁа-яё]+\.?"
_ROMAN_CYRILLIC_LOOKALIKE_CHARS = frozenset("ХхСсІіМм")
_ROMAN_LATIN_CHARS = frozenset("IVXLCDM")
# Слова-«части века», после которых номер века стоит в родительном падеже
# независимо от предлога слева: «к середине XIX в.» — «к середине
# девятнадцатого века».
_ROMAN_CENTURY_HEAD_PATTERN = (
    r"(?:конец|конц[ауе]|концом|начал[оаеу]|началом|"
    r"середин[аыуе]|серединой|половин[аыуе]|половиной|"
    r"треть|трети|третью|четверть|четверти|четвертью)"
)
#: Слово-«часть века» вплотную слева: «до середины XIX в у нас» — здесь «в»
#: всё-таки сокращение века, потому что «середины» требует номера века справа.
_CENTURY_HEAD_BEFORE_PATTERN = re.compile(
    rf"\b{_ROMAN_CENTURY_HEAD_PATTERN}\s+$", re.IGNORECASE
)
#: Контекстное слово «век» справа: оно делает кириллические двойники римским
#: числом, даже если сами по себе они читались бы буквами.
_CENTURY_WORD_AFTER_PATTERN = re.compile(
    r"\s+(?:вв?\.|век(?:а|е|у|ом|ов|и|ам|ами|ах)?|столети[еяюи]\w*)(?!\w)", re.IGNORECASE
)
_ROMAN_SHARED_CENTURY_RANGE_PATTERN = compile_scan(
    rf"\b(?P<left_head>{_ROMAN_CENTURY_HEAD_PATTERN})\s+"
    r"(?P<left>[IVXLCDM]+)"
    r"(?P<mid>\s*[—–-]\s*|\s+(?:и|до|по)\s+)"
    rf"(?P<right_head>{_ROMAN_CENTURY_HEAD_PATTERN})\s+"
    r"(?P<right>[IVXLCDM]+)\s+(?P<word>вв?\.|веков?|век[аеу]?|веком|веках|веками)(?!\w)",
    re.IGNORECASE,
)


def _split_context_word_punctuation(word: str) -> tuple[str, str]:
    if word.endswith(".") and normalize_context_token(word) not in _ROMAN_ABBREVIATION_TO_CONTEXT:
        return word[:-1], "."
    return word, ""


def _resolve_roman_context_noun(
    word: str,
    *,
    allow_abbreviations: bool = True,
) -> tuple[str, object, str | None] | None:
    normalized = normalize_context_token(word)
    if not normalized:
        return None
    if (
        allow_abbreviations
        and normalized in _ROMAN_ABBREVIATION_TO_CONTEXT
        and (normalized not in _ROMAN_DOT_ONLY_ABBREVIATIONS or word.endswith("."))
    ):
        lemma, abbreviation_number = _ROMAN_ABBREVIATION_TO_CONTEXT[normalized]
        parse = choose_noun_parse(lemma)
        if parse is None:
            return None
        return lemma, parse, abbreviation_number
    parse = choose_noun_parse(word)
    if parse is None or parse.normal_form not in _ROMAN_CONTEXT_LEMMAS:
        return None
    return parse.normal_form, parse, None


def _render_context_noun_word(
    word: str,
    lemma: str,
    noun_parse,
    *,
    case: str,
    abbreviation_number: str | None,
) -> str:
    if abbreviation_number is None:
        return word
    inflected = noun_parse.inflect({case, abbreviation_number})
    return inflected.word if inflected else lemma


def _render_ordinal_for_context_noun(
    number: int,
    noun_parse,
    *,
    case: str | None = None,
) -> str:
    return render_ordinal(
        number,
        case=case or noun_parse_case(noun_parse),
        gender=noun_parse.tag.gender or "masc",
        inanimate="inan" in noun_parse.tag,
    )


def _resolve_explicit_roman_context_form(
    word: str,
    *,
    case_override: str | None = None,
    number_override: str | None = None,
) -> tuple[object, str, str] | None:
    base_word, trailing_punctuation = _split_context_word_punctuation(word)
    resolved = _resolve_roman_context_noun(base_word)
    if resolved is None:
        return None
    lemma, noun_parse, abbreviation_number = resolved
    case = case_override or ("nomn" if abbreviation_number else noun_parse_case(noun_parse))
    rendered_word = _render_context_noun_word(
        base_word,
        lemma,
        noun_parse,
        case=case,
        abbreviation_number=number_override or abbreviation_number,
    )
    return noun_parse, case, f"{rendered_word}{trailing_punctuation}"


def _governing_noun_precedes(text: str, start: int) -> bool:
    """Стоит ли вплотную слева неодушевлённое существительное-управитель.

    «К середине XIX в.» — век зависит не от предлога «к», а от «середине», и
    читается в родительном падеже. Слово должно примыкать к совпадению через
    пробел: знак препинания между ними разрывает управление. Слова с разбором
    имени или фамилии (в том числе угаданные вне словаря, как «Шафарик»)
    не управляют: после них номер — не родительное определение.

    Лучший разбор бывает одушевлённым у слова, которое здесь заведомо рубрика:
    «глава» — и заголовок книги, и глава города, и морфология ставит
    одушевлённое чтение первым, из-за чего «Глава IV в этом издании» теряло
    предлог. Поэтому у вершин рубрикации (`_ROMAN_HEADING_LEMMAS`) берётся
    подходящий неодушевлённый разбор, если он есть. Общего ослабления тут нет:
    слово вне этого списка по-прежнему обязано быть неодушевлённым в лучшем
    разборе, иначе «Петра I в Москву» снова потеряет предлог.
    """
    left = text[max(0, start - 40) : start]
    trimmed = left.rstrip()
    if trimmed == left or not trimmed:
        return False
    word_match = re.search(r"[А-ЯЁа-яё-]+$", trimmed)
    if word_match is None:
        return False
    parses = parse_word(word_match.group(0).lower())
    if not parses:
        return False
    best = parses[0]
    if "NOUN" not in best.tag or "inan" not in best.tag:
        heading = next(
            (
                candidate
                for candidate in parses
                if "NOUN" in candidate.tag
                and "inan" in candidate.tag
                and candidate.normal_form in _ROMAN_HEADING_LEMMAS
            ),
            None,
        )
        if heading is None:
            return False
    return not any(
        marker in candidate.tag
        for candidate in parses
        for marker in ("Name", "Surn", "Patr")
    )


def _animate_name_precedes(text: str, start: int) -> bool:
    left = text[max(0, start - 40) : start]
    trimmed = left.rstrip()
    if trimmed == left or not trimmed:
        return False
    word_match = re.search(r"[А-ЯЁ][а-яё]+$", trimmed)
    if word_match is None:
        return False
    return any(
        "anim" in candidate.tag
        and any(marker in candidate.tag for marker in ("Name", "Surn", "Patr"))
        for candidate in parse_word(word_match.group(0))
    )


def _is_counted_plural_form(noun_parse) -> bool:
    return "plur" in noun_parse.tag and noun_parse_case(noun_parse) == "gent"


def _agreeing_adjective_precedes(text: str, start: int, noun_parse) -> bool:
    """Согласованное прилагательное вплотную слева от существительного.

    «Маленьких глав XXXVII—XL» нельзя переставлять в «тридцать седьмую —
    сороковую глав»: прилагательное потеряет свою вершину. При согласованном
    определении слева порядок «существительное — номера» сохраняется.
    """
    left = text[max(0, start - 40) : start]
    trimmed = left.rstrip()
    if trimmed == left or not trimmed:
        return False
    word_match = re.search(r"[А-ЯЁа-яё-]+$", trimmed)
    if word_match is None:
        return False
    noun_case = noun_parse_case(noun_parse)
    noun_number = noun_parse.tag.number
    return any(
        candidate.tag.POS in {"ADJF", "PRTF"}
        and canonicalize_case(candidate.tag.case) == noun_case
        and candidate.tag.number == noun_number
        for candidate in parse_word(word_match.group(0).lower())
    )


def _infer_roman_context_case(
    text: str,
    match: re.Match[str],
    noun_word: str,
) -> str:
    if _governing_noun_precedes(text, match.start()):
        return "gent"
    left_context = text[max(0, match.start() - 60) : match.start()]
    right_context = text[match.end() : match.end() + 60]
    left_tokens = simple_tokenize(left_context)
    tokens = [*left_tokens, "1", noun_word, *simple_tokenize(right_context)]
    return get_numeral_case(tokens, len(left_tokens))


def _resolve_full_noun_case_or_none(
    word: str,
    lemma: str,
) -> str | None:
    cases = {
        canonicalize_case(candidate.tag.case)
        for candidate in parse_word(word.lower())
        if "NOUN" in candidate.tag and candidate.normal_form == lemma
    }
    if len(cases) == 1:
        return next(iter(cases))
    return None


def _resolve_contextual_ordinal_case(
    text: str,
    match: re.Match[str],
    noun_word: str,
    lemma: str,
    *,
    abbreviation_number: str | None,
) -> str:
    if abbreviation_number and lemma == "век":
        return _infer_abbreviated_century_case(text, match)
    if abbreviation_number and lemma == "квартал":
        return _infer_abbreviated_quarter_case(text, match)
    if abbreviation_number:
        return _infer_roman_context_case(text, match, lemma)
    explicit_case = _resolve_full_noun_case_or_none(noun_word, lemma)
    if explicit_case is not None:
        return explicit_case
    return _infer_roman_context_case(text, match, noun_word)


def _preceding_word(text: str, match: re.Match[str]) -> str:
    left_tokens = simple_tokenize(text[max(0, match.start() - 40) : match.start()])
    return next(
        (
            normalize_context_token(token)
            for token in reversed(left_tokens)
            if any(char.isalpha() for char in token)
        ),
        "",
    )


def _infer_abbreviated_context_case(
    text: str,
    match: re.Match[str],
    lemma: str,
    locative_prepositions: frozenset[str],
) -> str:
    """Infer the case of an ordinal that stands next to an abbreviated head noun.

    The head noun keeps its abbreviated spelling, so its own form gives no case
    signal and the ordinal has to be decided from the surrounding words. The
    accusative reading is the ambiguous one: after a locative preposition the
    same slot is locative, and only the preposition tells them apart.
    """
    case = _infer_roman_context_case(text, match, lemma)
    if case != "accs":
        return case
    if _preceding_word(text, match) in locative_prepositions:
        return "loct"
    return case


_CENTURY_LOCATIVE_PREPOSITIONS = frozenset({"в", "во", "на", "о", "об", "обо", "при"})
_HEAD_LOCATIVE_PREPOSITIONS = frozenset({"в", "во", "о", "об", "обо", "при"})


def _infer_abbreviated_century_case(
    text: str,
    match: re.Match[str],
) -> str:
    return _infer_abbreviated_context_case(
        text, match, "век", _CENTURY_LOCATIVE_PREPOSITIONS
    )


def _infer_abbreviated_quarter_case(
    text: str,
    match: re.Match[str],
) -> str:
    return _infer_abbreviated_context_case(
        text, match, "квартал", _HEAD_LOCATIVE_PREPOSITIONS
    )


def _render_shared_ordinal_in_context(
    text: str,
    match: re.Match[str],
    number: int,
    noun_word: str,
) -> str | None:
    resolved = _resolve_roman_context_noun(noun_word, allow_abbreviations=False)
    if resolved is None:
        return None
    lemma, noun_parse, abbreviation_number = resolved
    case = _resolve_contextual_ordinal_case(
        text,
        match,
        noun_word,
        lemma,
        abbreviation_number=abbreviation_number,
    )
    return _render_ordinal_for_context_noun(number, noun_parse, case=case)


def _render_single_roman_with_context(
    text: str,
    match: re.Match[str],
    number: int,
    noun_word: str,
) -> str | None:
    base_word, trailing_punctuation = _split_context_word_punctuation(noun_word)
    resolved = _resolve_roman_context_noun(base_word)
    if resolved is None:
        return None
    lemma, noun_parse, abbreviation_number = resolved
    # «Сочинил XII книг»: родительный множественного — счётная форма, число
    # при ней читается количественным. Отдаём арабскую цифру стадии
    # числительных, которая согласует количественное с контекстом.
    if abbreviation_number is None and _is_counted_plural_form(noun_parse):
        return f"{number} {base_word}{trailing_punctuation}"
    case = (
        noun_parse_case(noun_parse)
        if not abbreviation_number
        else _resolve_contextual_ordinal_case(
            text,
            match,
            base_word,
            lemma,
            abbreviation_number=abbreviation_number,
        )
    )
    rendered_noun = _render_context_noun_word(
        base_word,
        lemma,
        noun_parse,
        case=case,
        abbreviation_number=abbreviation_number,
    )
    rendered_ordinal = _render_ordinal_for_context_noun(
        number,
        noun_parse,
        case=case,
    )
    return f"{rendered_ordinal} {rendered_noun}{trailing_punctuation}"


def _render_roman_series_with_context(
    text: str,
    match: re.Match[str],
    series: str,
    noun_word: str,
    *,
    noun_first: bool = False,
) -> str | None:
    base_word, trailing_punctuation = _split_context_word_punctuation(noun_word)
    resolved = _resolve_roman_context_noun(base_word)
    if resolved is None:
        return None
    lemma, noun_parse, abbreviation_number = resolved
    keep_noun_first = noun_first and _agreeing_adjective_precedes(
        text, match.start(), noun_parse
    )
    case = (
        noun_parse_case(noun_parse)
        if keep_noun_first
        else _resolve_contextual_ordinal_case(
            text,
            match,
            base_word,
            lemma,
            abbreviation_number=abbreviation_number,
        )
    )
    parts = _ROMAN_SHARED_SEPARATOR_PATTERN.split(series)
    rendered_parts: list[str] = []
    for part in parts:
        if not part:
            continue
        if _ROMAN_SHARED_SEPARATOR_PATTERN.fullmatch(part):
            rendered_parts.append(part)
            continue
        try:
            number = roman.fromRoman(part.upper())
        except roman.InvalidRomanNumeralError:
            return None
        rendered_parts.append(
            _render_ordinal_for_context_noun(number, noun_parse, case=case)
        )
    rendered_series = "".join(rendered_parts)
    rendered_noun = _render_context_noun_word(
        base_word,
        lemma,
        noun_parse,
        case=case,
        abbreviation_number=abbreviation_number,
    )
    if noun_first:
        if keep_noun_first:
            return f"{rendered_noun} {rendered_series}{trailing_punctuation}"
        if noun_word[:1].isupper() and rendered_series:
            rendered_series = rendered_series[:1].upper() + rendered_series[1:]
        return f"{rendered_series} {rendered_noun.lower()}{trailing_punctuation}"
    return f"{rendered_series} {rendered_noun}{trailing_punctuation}"


def _render_roman_hyphen_range_with_context(
    text: str,
    match: re.Match[str],
    left_number: int,
    right_number: int,
    noun_word: str,
    *,
    noun_first: bool = False,
) -> str | None:
    base_word, trailing_punctuation = _split_context_word_punctuation(noun_word)
    resolved = _resolve_roman_context_noun(base_word)
    if resolved is None:
        return None
    lemma, noun_parse, abbreviation_number = resolved
    # При согласованном определении слева существительное остаётся вершиной
    # на своём месте, и номера согласуются с его собственной формой, а не с
    # выведенным из контекста падежом.
    keep_noun_first = noun_first and _agreeing_adjective_precedes(
        text, match.start(), noun_parse
    )
    case = (
        noun_parse_case(noun_parse)
        if keep_noun_first
        else _resolve_contextual_ordinal_case(
            text,
            match,
            base_word,
            lemma,
            abbreviation_number=abbreviation_number,
        )
    )
    rendered_noun = _render_context_noun_word(
        base_word,
        lemma,
        noun_parse,
        case=case,
        abbreviation_number=abbreviation_number,
    )
    left_ordinal = _render_ordinal_for_context_noun(left_number, noun_parse, case=case)
    right_ordinal = _render_ordinal_for_context_noun(right_number, noun_parse, case=case)
    rendered_range = f"{left_ordinal} — {right_ordinal}"
    if noun_first:
        if keep_noun_first:
            return f"{rendered_noun} {rendered_range}{trailing_punctuation}"
        if noun_word[:1].isupper() and rendered_range:
            rendered_range = rendered_range[:1].upper() + rendered_range[1:]
        return f"{rendered_range} {base_word.lower()}{trailing_punctuation}"
    return f"{rendered_range} {rendered_noun}{trailing_punctuation}"


def convert_shared_roman_words(text: str) -> str:
    pattern = compile_scan(
        rf"\b(?P<series>{_ROMAN_SERIES_ITEM_PATTERN})\s+(?P<suffix>{_ROMAN_CONTEXT_WORD_PATTERN})(?!\w)"
    )

    def repl(match: re.Match[str]) -> str:
        rendered = _render_roman_series_with_context(
            text,
            match,
            match.group("series"),
            match.group("suffix"),
        )
        return rendered if rendered is not None else match.group(0)

    return pattern.sub(repl, text)


def convert_left_shared_roman_words(text: str) -> str:
    pattern = compile_scan(
        rf"\b(?P<suffix>{_ROMAN_CONTEXT_WORD_PATTERN})\s+(?P<series>{_ROMAN_SERIES_ITEM_PATTERN})\b",
        re.IGNORECASE,
    )

    def repl(match: re.Match[str]) -> str:
        rendered = _render_roman_series_with_context(
            text,
            match,
            match.group("series"),
            match.group("suffix"),
            noun_first=True,
        )
        return rendered if rendered is not None else match.group(0)

    return pattern.sub(repl, text)


def convert_roman_words(text: str) -> str:
    pattern = compile_scan(
        rf"\b(?P<roman>[IVXLCDM]+)(?P<spacing>\s*)(?P<word>{_ROMAN_CONTEXT_WORD_PATTERN})(?!\w)",
        re.IGNORECASE,
    )

    def repl(match: re.Match[str]) -> str:
        try:
            number = roman.fromRoman(match.group("roman").upper())
        except roman.InvalidRomanNumeralError:
            return match.group(0)
        left_hyphen_context = text[max(0, match.start() - 16) : match.start()]
        if re.search(r"[IVXLCDM]+[-–—]\s*$", left_hyphen_context, re.IGNORECASE):
            return match.group(0)
        if not match.group("spacing") and normalize_context_token(match.group("word")) != "в":
            return match.group(0)
        # Сокращение «в»/«вв» без точки читается веком только там, где предлогом
        # оно быть не может. Строчная запись римского числа — вообще не число, а
        # латинское слово («Слово mix в русском языке»), а существительное-
        # управитель слева делает номер своим определением, и «в» после него —
        # предлог («Часть II в переводе»). Исключение — слово-«часть века»:
        # «до середины XIX в у нас» требует именно века.
        if (
            match.group("spacing")
            and match.group("word").lower() in {"в", "вв"}
            and (
                not match.group("roman").isupper()
                or (
                    _governing_noun_precedes(text, match.start())
                    and not _CENTURY_HEAD_BEFORE_PATTERN.search(
                        text[max(0, match.start() - 40) : match.start()]
                    )
                )
            )
        ):
            return match.group(0)
        # «Петра I в Москву»: после имени римская цифра — номер монарха, а
        # голое «в» — предлог, не сокращение века.
        if match.group("word") in {"в", "В"} and _animate_name_precedes(
            text, match.start()
        ):
            return match.group(0)
        rendered = _render_single_roman_with_context(
            text,
            match,
            number,
            match.group("word"),
        )
        if rendered is None:
            rendered = _render_roman_before_common_noun(text, match, number)
        return rendered if rendered is not None else match.group(0)

    return pattern.sub(repl, text)


#: Однобуквенные римские цифры, которые перед русским словом читаются числом.
#: C, L, D, M в одиночку — обычно латинские буквы («Отсек C закрыт»).
_SINGLE_LETTER_ROMAN_BEFORE_NOUN = frozenset({"I", "V", "X"})
_PLAIN_SPACING_PATTERN = re.compile(r"[ \t ]+")
_LOWERCASE_CYRILLIC_WORD_PATTERN = re.compile(r"[а-яё]+")
#: Слово с точкой не длиннее этого считается сокращением: «ст.», «гл.», «кн.».
_MAX_ABBREVIATION_LETTERS = 4


def _render_roman_before_common_noun(
    text: str,
    match: re.Match[str],
    number: int,
) -> str | None:
    """«XX съезда» — «двадцатого съезда»: номер перед обычным существительным.

    Римскими цифрами в русском тексте пишут номер, а не количество, поэтому
    число становится порядковым и согласуется с существительным справа. Слова
    из `_ROMAN_CONTEXT_LEMMAS` сюда не доходят: их разбирает
    `_render_single_roman_with_context`.

    Правило срабатывает только когда связь номера со словом однозначна:
    римское число записано заглавными (одна буква — только I, V, X), стоит в
    той же строке, а справа строчное словарное слово, лучший разбор которого —
    существительное. Номер не трогается, если слева рубрика («Часть XX
    съезд делегатов») или имя монарха («Людовик XIV король»): число
    принадлежит им. Падеж берётся из формы существительного в единственном
    числе, а если она неоднозначна («IV конференции») — из контекста. Счётная форма
    («XX лет») уходит количественному чтению стадии числительных.
    """
    roman_token = match.group("roman")
    if not roman_token.isupper() or roman_token in _ROMAN_ABBREVIATION_EXCEPTIONS:
        return None
    if len(roman_token) == 1 and roman_token not in _SINGLE_LETTER_ROMAN_BEFORE_NOUN:
        return None
    if not _PLAIN_SPACING_PATTERN.fullmatch(match.group("spacing")):
        return None
    word, trailing_punctuation = _split_context_word_punctuation(match.group("word"))
    # Короткое слово с точкой — сокращение («к концу XVI ст.»): его род и падеж
    # неизвестны, согласовывать номер не с чем.
    if trailing_punctuation and len(word) <= _MAX_ABBREVIATION_LETTERS:
        return None
    # Слово должно быть словарным: угаданный разбор делает существительными
    # дореформенные глаголы («Карлъ XII обнаружилъ»).
    if not _LOWERCASE_CYRILLIC_WORD_PATTERN.fullmatch(word) or not word_is_known(word):
        return None
    parses = parse_word(word)
    if not parses or "NOUN" not in parses[0].tag:
        return None
    if _heading_noun_precedes(text, match.start()) or _animate_name_precedes(
        text, match.start()
    ):
        return None
    if _is_counted_plural_form(parses[0]):
        return f"{number} {word}{trailing_punctuation}"
    lemma = parses[0].normal_form
    singular_parses = [
        candidate
        for candidate in parses
        if "NOUN" in candidate.tag
        and candidate.normal_form == lemma
        and "sing" in candidate.tag
    ]
    if not singular_parses:
        return None
    cases = {canonicalize_case(candidate.tag.case) for candidate in singular_parses}
    case = (
        next(iter(cases))
        if len(cases) == 1
        else _infer_roman_context_case(text, match, word)
    )
    rendered_ordinal = _render_ordinal_for_context_noun(
        number, singular_parses[0], case=case
    )
    return f"{rendered_ordinal} {word}{trailing_punctuation}"


def _heading_noun_precedes(text: str, start: int) -> bool:
    """Слева вплотную слово-рубрика («Глава XX», «Часть XX»): номер — его."""
    left = text[max(0, start - 40) : start]
    trimmed = left.rstrip()
    if trimmed == left or not trimmed:
        return False
    if trimmed.endswith("."):
        # После препроцесса «гл. V § 32» справа уже слово «параграф».
        # Номер относится к рубрике слева.
        marker = re.search(r"\b([А-ЯЁа-яё]+)\.$", trimmed)
        return bool(marker and marker[1].casefold() in _ROMAN_HEADING_ABBREVIATION_LEMMAS)
    word_match = re.search(r"[А-ЯЁа-яё]+$", trimmed)
    if word_match is None:
        return False
    return any(
        "NOUN" in candidate.tag and candidate.normal_form in _ROMAN_CONTEXT_LEMMAS
        for candidate in parse_word(word_match.group(0).lower())
    )


def convert_roman_century_ranges(text: str) -> str:
    pattern = compile_scan(
        r"\b(?P<prep>с|со|от)\s+(?P<left>[IVXLCDM]+)\s+(?P<mid>до|по)\s+(?P<right>[IVXLCDM]+)\s+(?P<word>век(?:а|у|е|ом|ами|ах|ов)?|в\.|вв\.)(?!\w)",
        re.IGNORECASE,
    )

    def repl(match: re.Match[str]) -> str:
        try:
            left_number = roman.fromRoman(match.group("left").upper())
            right_number = roman.fromRoman(match.group("right").upper())
        except roman.InvalidRomanNumeralError:
            return match.group(0)
        right_case = "gent" if match.group("mid").lower() == "до" else "accs"
        resolved = _resolve_explicit_roman_context_form(
            match.group("word"),
            case_override=right_case,
            number_override="sing",
        )
        if resolved is None:
            return match.group(0)
        noun_parse, resolved_right_case, rendered_word = resolved
        return (
            f"{match.group('prep')} {_render_ordinal_for_context_noun(left_number, noun_parse, case='gent')} "
            f"{match.group('mid')} {_render_ordinal_for_context_noun(right_number, noun_parse, case=resolved_right_case)} {rendered_word}"
        )

    return pattern.sub(repl, text)


def convert_shared_roman_century_ranges(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        try:
            left_number = roman.fromRoman(match.group("left").upper())
            right_number = roman.fromRoman(match.group("right").upper())
        except roman.InvalidRomanNumeralError:
            return match.group(0)
        left_ordinal = render_ordinal(
            left_number, case="gent", gender="masc", inanimate=True
        )
        right_ordinal = render_ordinal(
            right_number, case="gent", gender="masc", inanimate=True
        )
        mid = match.group("mid")
        connector = " — " if any(char in "—–-" for char in mid) else f" {mid.strip()} "
        # У сокращённого «в.»/«вв.» нет собственной формы, и общий для пары
        # веков счёт читается во множественном родительном; полное слово
        # («века», «веков») уже согласовано автором и остаётся как есть.
        word = match.group("word")
        rendered_word = "веков" if word.lower() in {"в.", "вв."} else word
        return (
            f"{match.group('left_head')} {left_ordinal}{connector}"
            f"{match.group('right_head')} {right_ordinal} {rendered_word}"
        )

    return _ROMAN_SHARED_CENTURY_RANGE_PATTERN.sub(repl, text)


def convert_hyphenated_roman_ranges(text: str) -> str:
    pattern = compile_scan(
        rf"\b(?P<left>[IVXLCDM]+)\s*[-–—]\s*(?P<right>[IVXLCDM]+)\s+(?P<word>{_ROMAN_CONTEXT_WORD_PATTERN})(?!\w)"
    )

    def repl(match: re.Match[str]) -> str:
        try:
            left_number = roman.fromRoman(match.group("left").upper())
            right_number = roman.fromRoman(match.group("right").upper())
        except roman.InvalidRomanNumeralError:
            return match.group(0)
        rendered = _render_roman_hyphen_range_with_context(
            text,
            match,
            left_number,
            right_number,
            match.group("word"),
        )
        return rendered if rendered is not None else match.group(0)

    return pattern.sub(repl, text)


def convert_left_shared_hyphenated_roman_ranges(text: str) -> str:
    pattern = compile_scan(
        rf"\b(?P<word>{_ROMAN_CONTEXT_WORD_PATTERN})\s+(?P<left>[IVXLCDM]+)\s*[-–—]\s*(?P<right>[IVXLCDM]+)\b",
        re.IGNORECASE,
    )

    def repl(match: re.Match[str]) -> str:
        try:
            left_number = roman.fromRoman(match.group("left").upper())
            right_number = roman.fromRoman(match.group("right").upper())
        except roman.InvalidRomanNumeralError:
            return match.group(0)
        rendered = _render_roman_hyphen_range_with_context(
            text,
            match,
            left_number,
            right_number,
            match.group("word"),
            noun_first=True,
        )
        return rendered if rendered is not None else match.group(0)

    return pattern.sub(repl, text)


def convert_roman_names(text: str) -> str:
    pattern = r"\b(?P<name>[А-ЯЁ][а-яё]+)\s+(?P<roman>[IVXLCDM]+)(?![-–—][а-яА-ЯёЁ])\b"

    def filter_name_parses(word: str) -> list:
        return [
            candidate
            for candidate in parse_word(word)
            if "NOUN" in candidate.tag
            and "anim" in candidate.tag
            and any(
                marker in candidate.tag for marker in ("Name", "Surn", "Patr")
            )
        ]

    def pick_name_parse(match: re.Match[str]):
        name = match.group("name")
        parses = filter_name_parses(name)
        # Дореформенный твёрдый знак на конце («Карлъ») скрывает имя от
        # словаря; современная форма без «ъ» разбирается штатно.
        if not parses and name.endswith(("ъ", "Ъ")):
            parses = filter_name_parses(name[:-1])
        if not parses:
            return None

        left_context = text[max(0, match.start() - 40) : match.start()]
        left_tokens = simple_tokenize(left_context)
        left_word = next(
            (
                normalize_context_token(token)
                for token in reversed(left_tokens)
                if any(char.isalpha() for char in token)
            ),
            "",
        )
        target_case = _REGNAL_CASE_CONTEXT.get(left_word)
        if target_case is None and left_word:
            # «Движение Карла XII»: после существительного имя — родительное
            # приложение, и омонимичный разбор («Карла» как женское имя в
            # именительном) уступает родительному.
            left_parses = parse_word(left_word)
            if left_parses and "NOUN" in left_parses[0].tag:
                target_case = "gent"
        if target_case is not None:
            for candidate in parses:
                candidate_case = canonicalize_case(candidate.tag.case)
                if candidate_case == target_case:
                    return candidate
        return parses[0]

    def repl(match: re.Match[str]) -> str:
        try:
            number = roman.fromRoman(match.group("roman"))
        except roman.InvalidRomanNumeralError:
            return match.group(0)
        parse = pick_name_parse(match)
        if parse is None:
            return match.group(0)
        case = noun_parse_case(parse)
        gender = parse.tag.gender or "masc"
        return f"{match.group('name')} {render_ordinal(number, case=case, gender=gender)}"

    return re.sub(pattern, repl, text)


def convert_suffixed_roman_regnal_names(text: str) -> str:
    pattern = compile_scan(
        r"\b(?P<name>[А-ЯЁ][а-яё]+)\s+(?P<roman>[IVXLCDM]+)[-–—](?P<suffix>[а-яё]{1,4})\b",
        re.IGNORECASE,
    )

    def repl(match: re.Match[str]) -> str:
        try:
            number = roman.fromRoman(match.group("roman").upper())
        except roman.InvalidRomanNumeralError:
            return match.group(0)
        noun_parse = choose_noun_parse(match.group("name"), prefer_inanimate=False)
        if noun_parse is None or "anim" not in noun_parse.tag:
            return match.group(0)
        # «Участники X-го съезда» — одушевлённое слово перед римской цифрой
        # ещё не монарх: без разбора-имени наращение читает стадия суффиксов.
        if not any(
            marker in candidate.tag
            for candidate in parse_word(match.group("name"))
            for marker in ("Name", "Surn", "Patr")
        ):
            return match.group(0)
        return (
            f"{match.group('name')} "
            f"{render_ordinal_from_noun_parse(number, noun_parse, singularize_plural=True)}"
        )

    return pattern.sub(repl, text)


def _render_abbreviated_heading(text: str, match: re.Match[str]) -> str:
    """Render «т. II» and friends as an ordinal without expanding the marker."""
    word = match.group("word")
    if not word.endswith("."):
        return match.group(0)
    lemma = _ROMAN_HEADING_ABBREVIATION_LEMMAS.get(normalize_context_token(word[:-1]))
    if lemma is None:
        return match.group(0)
    # «Т. И. Петров» has the same shape as «т. I»: a one-letter marker, a
    # one-letter roman numeral and a dot. Initials are by far the commoner
    # reading of that shape, so the numeral stays a letter there — unless a
    # page reference follows («Т. I. С. 315»), which only a bibliographic
    # volume produces. A marker of two letters or more («кн. V.») cannot be
    # an initial at all.
    if (
        len(word) == 2
        and len(match.group("roman")) == 1
        and text[match.end() : match.end() + 1] == "."
        and re.match(
            r"\.\s+(?:[Сс](?:тр)?\.|[Сс]траниц[а-яё]*)\s*\d",
            text[match.end() : match.end() + 16],
        )
        is None
    ):
        return match.group(0)
    noun_parse = choose_noun_parse(lemma)
    if noun_parse is None:
        return match.group(0)
    try:
        number = roman.fromRoman(match.group("roman").upper())
    except roman.InvalidRomanNumeralError:
        return match.group(0)
    case = detached_heading_case(text, match.start()) or _infer_abbreviated_context_case(
        text, match, lemma, _HEAD_LOCATIVE_PREPOSITIONS
    )
    ordinal = _render_ordinal_for_context_noun(number, noun_parse, case=case)
    return f"{word} {ordinal}"


def convert_heading_roman_numerals(text: str) -> str:
    pattern = compile_scan(
        rf"\b(?P<word>{_ROMAN_CONTEXT_WORD_PATTERN})\s+(?P<roman>[IVXLCDM]+)\b",
        re.IGNORECASE,
    )

    def repl(match: re.Match[str]) -> str:
        if match.group("roman") != match.group("roman").upper():
            return match.group(0)
        resolved = _resolve_roman_context_noun(
            match.group("word"),
            allow_abbreviations=False,
        )
        if resolved is None or resolved[0] not in _ROMAN_HEADING_LEMMAS:
            return _render_abbreviated_heading(text, match)
        try:
            ordinal = render_ordinal_from_noun_word(
                roman.fromRoman(match.group("roman").upper()),
                match.group("word"),
            )
            if ordinal is None:
                return f"{match.group('word')} {roman.fromRoman(match.group('roman').upper())}"
            return f"{match.group('word')} {ordinal}"
        except roman.InvalidRomanNumeralError:
            return match.group(0)

    return pattern.sub(repl, text)


def convert_suffixed_roman_ordinals(text: str) -> str:
    """«X-го», «IX-му» — римская цифра с наращением становится арабской.

    Наращение — русское падежное окончание, поэтому и одиночные «X»/«V»
    здесь однозначно числа, а не латинские буквы. Дальше цифру с наращением
    штатно читает стадия числовых суффиксов.
    """
    pattern = compile_scan(r"\b([IVXLCDM]+)(?=[-–—][а-яё]{1,4}\b)")

    def repl(match: re.Match[str]) -> str:
        try:
            return str(roman.fromRoman(match.group(1)))
        except roman.InvalidRomanNumeralError:
            return match.group(0)

    return pattern.sub(repl, text)


def convert_other_roman_numerals(text: str) -> str:
    pattern = r"\b([IVXLCDM]{2,})\b"

    def repl(match: re.Match[str]) -> str:
        source_token = match.group(1)
        if is_exact_unit_token(source_token):
            return source_token
        token = source_token.upper()
        left_hyphen_context = text[max(0, match.start() - 16) : match.start()]
        right_hyphen_context = text[match.end() : match.end() + 16]
        left_hyphen_match = re.search(
            r"([IVXLCDM]+)[-–—]\s*$", left_hyphen_context, re.IGNORECASE
        )
        if left_hyphen_match is not None:
            try:
                roman.fromRoman(left_hyphen_match.group(1).upper())
            except roman.InvalidRomanNumeralError:
                return match.group(0)
        right_hyphen_match = re.match(
            r"\s*[-–—]([IVXLCDM]+)", right_hyphen_context, re.IGNORECASE
        )
        if right_hyphen_match is not None:
            try:
                roman.fromRoman(right_hyphen_match.group(1).upper())
            except roman.InvalidRomanNumeralError:
                return match.group(0)
        if token in _ROMAN_ABBREVIATION_EXCEPTIONS:
            return match.group(0)
        try:
            return str(roman.fromRoman(token))
        except roman.InvalidRomanNumeralError:
            return match.group(0)

    return re.sub(pattern, repl, text)


def _join_dotted_roman(word: str, cyrillic_to_latin: dict[str, str]) -> str:
    """«M.DC.LXXX» → «MDCLXXX»: точки внутри римского числа — разделители.

    Так записывали даты в старых изданиях. Признак того, что это одно число,
    а не три сокращения и не адрес, — каноничность: склейка групп должна
    записываться этим же числом обратно. Двухгрупповые записи («D.C.», «I. II»)
    правило не берёт: там точка чаще конец сокращения или предложения.
    """
    joined = "".join(
        cyrillic_to_latin.get(char, char) for char in word if char != "."
    ).upper()
    try:
        value = roman.fromRoman(joined)
    except roman.InvalidRomanNumeralError:
        return word
    if roman.toRoman(value) != joined:
        return word
    return joined


#: Кириллические двойники, которые без «века» справа ещё могут быть номером:
#: «ХХ съезд», «ХІХ конференция». «С» и «М» сюда не входят — «СС», «СМ»,
#: «МС» в русском тексте почти всегда аббревиатуры, а не 200, 900 и 1100.
_CYRILLIC_ROMAN_NOUN_CHARS = frozenset("ХІ")
#: Хвост после кириллического двойника: необязательный ряд других римских
#: чисел через запятую, «и», «или» («ХХ и XXII съезды») и слово справа в той же
#: строке.
_CYRILLIC_ROMAN_NOUN_TAIL_PATTERN = re.compile(
    r"(?:(?:[ \t ]*,[ \t ]*|[ \t ]+(?:и|или)[ \t ]+)[IVXLCDMХІ]+)*"
    r"[ \t ]+(?P<word>[а-яё]+)(?![\w-])"
)


#: Генетический контекст: «хромосомы ХХ», «ХХ или XY». Здесь «ХХ» — набор
#: половых хромосом, а не номер, сколько бы существительных ни стояло справа.
#: Генотип узнаётся по латинской «Y» (XY, ХY, XXY, XYY): кириллическое «ХУ»
#: слишком часто значит другое.
_GENOTYPE_CONTEXT_PATTERN = re.compile(
    r"(?i:хромосом)|(?<![\w-])[XХ]{1,2}Y{1,2}(?![\w-])"
)
#: Граница предложения или строки для окна генетического контекста.
_SENTENCE_BOUNDARY_PATTERN = re.compile(r"[.!?\n]")
#: Сколько символов в каждую сторону смотреть в поисках генетического контекста.
_GENOTYPE_CONTEXT_WINDOW = 160


def _in_genotype_context(text: str, start: int, end: int) -> bool:
    """Стоит ли запись в одном предложении с генетическим контекстом."""
    left = text[max(0, start - _GENOTYPE_CONTEXT_WINDOW) : start]
    boundaries = list(_SENTENCE_BOUNDARY_PATTERN.finditer(left))
    if boundaries:
        left = left[boundaries[-1].end() :]
    right = text[end : end + _GENOTYPE_CONTEXT_WINDOW]
    boundary = _SENTENCE_BOUNDARY_PATTERN.search(right)
    if boundary:
        right = right[: boundary.start()]
    return bool(
        _GENOTYPE_CONTEXT_PATTERN.search(left)
        or _GENOTYPE_CONTEXT_PATTERN.search(right)
    )


def _cyrillic_roman_numbers_noun(text: str, word: str, start: int, end: int) -> bool:
    """Номерует ли кириллическая запись («ХХ») существительное справа.

    Римскими цифрами пишут номер, поэтому «ХХ съезда» — это «XX съезда», а не
    две буквы. Существительное должно быть строчным словарным словом с лучшим
    разбором `NOUN` и не стоять в счётной форме: «набор ХХ хромосом» — скорее
    обозначение, чем «двадцать хромосом», и остаётся буквами. Глагол или
    предлог справа («Буквы ХХ выглядят», «ХХ у женщин») тоже оставляет буквы.
    В одном предложении с хромосомами или генотипом («хромосом ХХ гена»,
    «ХХ женщины или XY мужчины») запись — набор хромосом, а не номер.
    """
    if not all(char in _CYRILLIC_ROMAN_NOUN_CHARS for char in word):
        return False
    tail = _CYRILLIC_ROMAN_NOUN_TAIL_PATTERN.match(text, end)
    if tail is None:
        return False
    if _in_genotype_context(text, start, end):
        return False
    noun = tail.group("word")
    if not word_is_known(noun):
        return False
    parses = parse_word(noun)
    if not parses or "NOUN" not in parses[0].tag:
        return False
    return not _is_counted_plural_form(parses[0])


def normalize_cyrillic_roman(text: str) -> str:
    cyrillic_to_latin = {
        "Х": "X",
        "х": "X",
        "С": "C",
        "с": "C",
        "І": "I",
        "і": "I",
        "М": "M",
        "м": "M",
    }
    pattern = compile_scan(
        r"\b([IVXLCDMХхСсІіМм]{2,}|"
        r"[IVXLCDMХхСсІіМм]+(?:\.[IVXLCDMХхСсІіМм]+){2,})\b"
    )

    def repl(match: re.Match[str]) -> str:
        word = match.group(1)
        if word == word.lower():
            return word
        if word != word.upper():
            return word
        if "." in word:
            return _join_dotted_roman(word, cyrillic_to_latin)
        if is_safe_numeric_hyphen_unit(word):
            left_context = text[max(0, match.start() - 32) : match.start()]
            if re.search(r"\d+(?:[.,]\d+)?\s*[-–—]?\s*$", left_context):
                return word
        if not any(char in "ХхСсІіМм" for char in word):
            return word
        if (
            not any(char in _ROMAN_LATIN_CHARS for char in word)
            and all(char in _ROMAN_CYRILLIC_LOOKALIKE_CHARS for char in word)
            and not _CENTURY_WORD_AFTER_PATTERN.match(text, match.end())
            and not _cyrillic_roman_numbers_noun(
                text, word, match.start(), match.end()
            )
        ):
            # Целиком кириллическая запись сама за себя не говорит («ХХ» — это
            # и две буквы), но слово «век» или номеруемое существительное
            # справа снимает неоднозначность.
            return word
        latin_word = "".join(cyrillic_to_latin.get(char, char) for char in word).upper()
        try:
            roman.fromRoman(latin_word)
            return latin_word
        except roman.InvalidRomanNumeralError:
            return word

    return pattern.sub(repl, text)


def normalize_roman(text: str) -> str:
    text = normalize_cyrillic_roman(text)
    text = convert_shared_roman_century_ranges(text)
    text = convert_roman_century_ranges(text)
    text = convert_hyphenated_roman_ranges(text)
    text = convert_shared_roman_words(text)
    text = convert_left_shared_hyphenated_roman_ranges(text)
    text = convert_left_shared_roman_words(text)
    text = convert_roman_words(text)
    text = convert_suffixed_roman_regnal_names(text)
    text = convert_suffixed_roman_ordinals(text)
    text = convert_roman_names(text)
    text = convert_heading_roman_numerals(text)
    text = convert_other_roman_numerals(text)
    return text
