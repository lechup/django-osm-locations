"""
Names in Latin letters, for the countries that write theirs in another script.

Θεσσαλονίκη is Thessaloniki to most people who look it up, and OSM has that
for a few: in Greece 60% of places and half the districts carry ``name:en``,
streets hardly any. A name with no translation came back in Greek whatever
language was asked for, and could not be found typed in Latin letters.

Each script goes by the romanization its country made official, the one on
its road signs and passports, rather than a letter-for-letter table: Greek by
ELOT 743, so ου is "ou" and αυ "av" or "af" by the sound after it; Ukrainian
by the national system of 2010, Київ Kyiv and Харків Kharkiv; Bulgarian by
its 2009 law, Serbian in its own Latin alphabet, Macedonian, Belarusian (the
2007 system, Магілёў Mahilioŭ), Georgian by the national system of 2002 with
the ejectives' apostrophes left out, as signs leave them, and Armenian by
BGN/PCGN, Երևան Yerevan. Cyrillic reads differently in each language -- Г is
h in Ukraine and g in Bulgaria -- so it goes by the country, and where that is
not known, by the letters only one language has. Any other script is left to
anyascii.

A name goes a word at a time and each word is remembered: a country's
addresses repeat their streets' and places' words millions of times.
"""
import functools
import re
import unicodedata

from anyascii import anyascii

#: Where a romanized name is kept in ``names``: BCP 47 for no language in
#: particular, written in Latin script.
LATIN = 'und-Latn'

#: Letters of the scripts handled here; a name with none needs nothing.
_NON_LATIN = re.compile('[Ͱ-Ͽἀ-῿Ѐ-ԯ԰-֏'
                        'Ⴀ-ჿᲐ-Ჿ]')

#: A word, apostrophes inside it included -- Знам'янка is one -- or one
#: character of anything else.
_TOKEN = re.compile(r"[^\W\d_]+(?:['’ʼ][^\W\d_]+)*|.", re.DOTALL)

APOSTROPHES = "'’ʼ"

#: The language of a country's Cyrillic.
CYRILLIC = {
    'UA': 'uk', 'BY': 'be', 'BG': 'bg', 'MK': 'mk',
    'RS': 'sr', 'BA': 'sr', 'ME': 'sr', 'XK': 'sr',
    'MD': 'ru', 'RU': 'ru', 'KZ': 'ru',
}


#: Between the parts of a name given in two scripts.
_PARTS = re.compile(r'\s+/\s+')


def _latin_letter(letter):
    """
    Up to U+02FF everything is Latin's, the ordinal signs of "1º de Maio"
    and the okina of "Hawaiʻi" with it; past that, what Unicode names Latin.
    """
    return letter <= '\u02ff' or unicodedata.name(letter, '').startswith('LATIN')


def in_latin_letters(text):
    """
    Whether every letter of ``text`` is a Latin one: "Höfuðborgarsvæðið" is,
    "Београд", "ירושלים" and "東京" are not. ``romanize`` answers only for the
    scripts it romanizes, and None from it is no answer for Hebrew.
    """
    return all(_latin_letter(c) for c in text or '' if c.isalpha())


def romanize(text, country=None):
    """
    ``text`` in Latin letters, or None when it has none of another script.

    A name given in both scripts, "Bosna i Hercegovina / Босна и Херцеговина",
    is the one name in Latin letters: its two halves came out the same, and
    ba-2026-12-07 called the country "Bosna i Hercegovina / Bosna i
    Hercegovina" in English. Halves that come out different are both kept.

    ``country``: ISO 3166-1 alpha-2, which says what language its Cyrillic is.
    """
    if not text or not _NON_LATIN.search(text):
        return None
    parts = _PARTS.split(text)
    if len(parts) == 1:
        return _romanize(text, country)
    latin = {}
    for part in parts:
        out = _romanize(part, country)
        latin.setdefault(out.casefold(), out)
    return ' / '.join(latin.values())


@functools.lru_cache(maxsize=100000)
def _romanize(text, country):
    # whole, for the names every document of a town has above it
    language = cyrillic_language(text, country)
    return ''.join(_word(token, language) for token in _TOKEN.findall(text))


def cyrillic_language(text, country=None):
    """The language ``text``'s Cyrillic is read in: the country's, or what its letters say."""
    if country and country.upper() in CYRILLIC:
        return CYRILLIC[country.upper()]
    lower = text.lower()
    if 'ў' in lower:
        return 'be'
    if any(c in lower for c in 'ѓќѕ'):
        return 'mk'
    if any(c in lower for c in 'ђћџљњј'):
        return 'sr'
    if any(c in lower for c in 'їєґ'):
        return 'uk'
    return 'ru'


@functools.lru_cache(maxsize=200000)
def _word(token, language):
    if not _NON_LATIN.search(token):
        return token
    first = token[0]
    if 'Ͱ' <= first <= 'Ͽ' or 'ἀ' <= first <= '῿':
        out = _greek(token)
    elif 'Ѐ' <= first <= 'ԯ':
        out = CYRILLIC_RULES[language](token)
    elif 'Ⴀ' <= first <= 'ჿ' or 'Ა' <= first <= 'Ჿ':
        out = _georgian(token)
    elif '԰' <= first <= '֏':
        out = _armenian(token)
    else:
        out = token
    # a word of two scripts, or letters none of the tables has
    return ''.join(anyascii(c) if _NON_LATIN.match(c) else c for c in out)


# --- the walk every script shares


def _lower(text):
    """``text`` lowercased a character for a character, so indexes stay in step."""
    return ''.join(c.lower() if len(c.lower()) == 1 else c for c in text)


def _walk(text, step, lower=None):
    """
    ``step(lower, i)`` gives ``(latin, length)`` for the letters at ``i``, or
    None to keep the character. A capital gives a capital: Θ is "Th", and in
    a word all in capitals "TH".
    """
    lower = _lower(text) if lower is None else lower
    capitals = len(text) > 1 and text.isupper()
    out, i = [], 0
    while i < len(text):
        found = step(lower, i)
        if found is None:
            out.append(text[i])
            i += 1
            continue
        piece, length = found
        if piece and text[i] != lower[i]:
            piece = piece.upper() if capitals else piece[0].upper() + piece[1:]
        out.append(piece)
        i += length
    return ''.join(out)


def _at_start(lower, i):
    return i == 0


def _after_vowel(lower, i, vowels):
    return i > 0 and (lower[i - 1] in vowels or lower[i - 1] in APOSTROPHES)


# --- Greek: ELOT 743


_GREEK = {
    'α': 'a', 'β': 'v', 'γ': 'g', 'δ': 'd', 'ε': 'e', 'ζ': 'z', 'η': 'i',
    'θ': 'th', 'ι': 'i', 'κ': 'k', 'λ': 'l', 'μ': 'm', 'ν': 'n', 'ξ': 'x',
    'ο': 'o', 'π': 'p', 'ρ': 'r', 'σ': 's', 'ς': 's', 'τ': 't', 'υ': 'y',
    'φ': 'f', 'χ': 'ch', 'ψ': 'ps', 'ω': 'o',
}
#: what makes αυ, ευ, ηυ "v" rather than "f": a vowel or a voiced consonant
_VOICED = set('αεηιουωβγδζλμνρ')


def _greek(token):
    # accents and breathings go; a diaeresis stays, as it parts a pair: αϋ is a-y
    bases, parted = [], []
    for c in token:
        decomposed = unicodedata.normalize('NFD', c)
        bases.append(decomposed[0])
        parted.append('̈' in decomposed)
    base = ''.join(bases)
    lower = _lower(base)

    def step(lower, i):
        c = lower[i]
        if c not in _GREEK:
            return None
        nxt = lower[i + 1] if i + 1 < len(lower) else ''
        pair_upsilon = nxt == 'υ' and not parted[i + 1]
        if c == 'ο' and pair_upsilon:
            return 'ou', 2
        if c in 'αεη' and pair_upsilon:
            after = lower[i + 2] if i + 2 < len(lower) else ''
            return _GREEK[c] + ('v' if after in _VOICED else 'f'), 2
        if c == 'γ' and nxt in 'γξχ' and nxt:
            return 'n' + _GREEK[nxt], 2
        if c == 'γ' and nxt == 'κ':
            return ('g' if _at_start(lower, i) else 'gk'), 2
        if c == 'μ' and nxt == 'π':
            return ('b' if _at_start(lower, i) else 'mp'), 2
        if c == 'ν' and nxt == 'τ':
            return ('d' if _at_start(lower, i) else 'nt'), 2
        return _GREEK[c], 1

    return _walk(base, step, lower)


# --- Cyrillic, a language at a time


def _cyrillic(table, softened=None, iotated=None, vowels='', special=None):
    """
    A Cyrillic romanization: ``table`` for each letter; ``iotated``, the
    letters written one way at the start of a word or after a vowel and
    another after a consonant, as ``{letter: (start, after)}``; ``softened``,
    a consonant and soft sign written as one letter; ``special(lower, i)``
    for anything else.
    """
    iotated = iotated or {}
    softened = softened or {}

    def step(lower, i):
        c = lower[i]
        if c in APOSTROPHES:
            # between two letters it only parts them
            return ('', 1) if 0 < i < len(lower) - 1 else None
        if special:
            found = special(lower, i)
            if found:
                return found
        nxt = lower[i + 1] if i + 1 < len(lower) else ''
        if c in softened and nxt == 'ь':
            return softened[c], 2
        if c in iotated:
            start, after = iotated[c]
            return (start if _at_start(lower, i) or _after_vowel(lower, i, vowels) else after), 1
        if c in table:
            return table[c], 1
        return None

    return lambda token: _walk(token, step)


_UK = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'h', 'ґ': 'g', 'д': 'd', 'е': 'e', 'ж': 'zh',
    'з': 'z', 'и': 'y', 'і': 'i', 'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o',
    'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u', 'ф': 'f', 'х': 'kh', 'ц': 'ts',
    'ч': 'ch', 'ш': 'sh', 'щ': 'shch', 'ь': '', 'ъ': '', 'ы': 'y', 'э': 'e', 'ё': 'io',
}


def _uk_special(lower, i):
    # the national system's one pair: зг is zgh, apart from zh
    if lower.startswith('зг', i):
        return 'zgh', 2
    if lower[i] in 'єїйюя':
        start, after = {'є': ('ye', 'ie'), 'ї': ('yi', 'i'), 'й': ('y', 'i'),
                        'ю': ('yu', 'iu'), 'я': ('ya', 'ia')}[lower[i]]
        return (start if _at_start(lower, i) else after), 1
    return None


_BG = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ж': 'zh', 'з': 'z',
    'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o', 'п': 'p',
    'р': 'r', 'с': 's', 'т': 't', 'у': 'u', 'ф': 'f', 'х': 'h', 'ц': 'ts', 'ч': 'ch',
    'ш': 'sh', 'щ': 'sht', 'ъ': 'a', 'ь': 'y', 'ю': 'yu', 'я': 'ya',
}


def _bg_special(lower, i):
    # -ия at the end of a word is "ia": България Bulgaria, София Sofia
    if lower.startswith('ия', i) and i + 2 == len(lower):
        return 'ia', 2
    return None


_SR = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'ђ': 'đ', 'е': 'e', 'ж': 'ž',
    'з': 'z', 'и': 'i', 'ј': 'j', 'к': 'k', 'л': 'l', 'љ': 'lj', 'м': 'm', 'н': 'n',
    'њ': 'nj', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'ћ': 'ć', 'у': 'u',
    'ф': 'f', 'х': 'h', 'ц': 'c', 'ч': 'č', 'џ': 'dž', 'ш': 'š',
}

_MK = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'ѓ': 'gj', 'е': 'e', 'ж': 'zh',
    'з': 'z', 'ѕ': 'dz', 'и': 'i', 'ј': 'j', 'к': 'k', 'л': 'l', 'љ': 'lj', 'м': 'm',
    'н': 'n', 'њ': 'nj', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'ќ': 'kj',
    'у': 'u', 'ф': 'f', 'х': 'h', 'ц': 'c', 'ч': 'ch', 'џ': 'dj', 'ш': 'sh',
}

_BE = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'h', 'ґ': 'g', 'д': 'd', 'ж': 'ž', 'з': 'z',
    'і': 'i', 'й': 'j', 'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o', 'п': 'p',
    'р': 'r', 'с': 's', 'т': 't', 'у': 'u', 'ў': 'ŭ', 'ф': 'f', 'х': 'ch', 'ц': 'c',
    'ч': 'č', 'ш': 'š', 'ы': 'y', 'э': 'e', 'ь': '', 'и': 'i', 'щ': 'šč', 'ъ': '',
}

_RU = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'ж': 'zh', 'з': 'z', 'и': 'i',
    'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r',
    'с': 's', 'т': 't', 'у': 'u', 'ф': 'f', 'х': 'kh', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh',
    'щ': 'shch', 'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu', 'я': 'ya',
    'і': 'i', 'ї': 'yi', 'є': 'ye', 'ґ': 'g', 'ў': 'u',
}

CYRILLIC_RULES = {
    'uk': _cyrillic(_UK, special=_uk_special),
    'bg': _cyrillic(_BG, special=_bg_special),
    'sr': _cyrillic(_SR),
    'mk': _cyrillic(_MK),
    # 2007: a soft consonant takes an acute, and е ё ю я are je jo ju ja at
    # the start of a word and after a vowel, ie io iu ia after a consonant
    'be': _cyrillic(_BE, softened={'з': 'ź', 'л': 'ĺ', 'н': 'ń', 'с': 'ś', 'ц': 'ć'},
                    iotated={'е': ('je', 'ie'), 'ё': ('jo', 'io'), 'ю': ('ju', 'iu'),
                             'я': ('ja', 'ia')},
                    vowels='аеёіоуыэюяўь'),
    'ru': _cyrillic(_RU, iotated={'е': ('ye', 'e'), 'ё': ('yo', 'e')}, vowels='аеёиоуыэюяьъ'),
}


# --- Georgian: the national system of 2002, without the ejectives' apostrophes


_GEORGIAN = {
    'ა': 'a', 'ბ': 'b', 'გ': 'g', 'დ': 'd', 'ე': 'e', 'ვ': 'v', 'ზ': 'z', 'თ': 't',
    'ი': 'i', 'კ': 'k', 'ლ': 'l', 'მ': 'm', 'ნ': 'n', 'ო': 'o', 'პ': 'p', 'ჟ': 'zh',
    'რ': 'r', 'ს': 's', 'ტ': 't', 'უ': 'u', 'ფ': 'p', 'ქ': 'k', 'ღ': 'gh', 'ყ': 'q',
    'შ': 'sh', 'ჩ': 'ch', 'ც': 'ts', 'ძ': 'dz', 'წ': 'ts', 'ჭ': 'ch', 'ხ': 'kh',
    'ჯ': 'j', 'ჰ': 'h',
}


def _georgian(token):
    # Mkhedruli has no capitals; a name in Latin letters has, at its start
    lower = _lower(token)
    out = ''.join(_GEORGIAN.get(c, c) for c in lower)
    return out[:1].upper() + out[1:]


# --- Armenian: BGN/PCGN


_ARMENIAN = {
    'ա': 'a', 'բ': 'b', 'գ': 'g', 'դ': 'd', 'զ': 'z', 'է': 'e', 'ը': 'y', 'թ': 't',
    'ժ': 'zh', 'ի': 'i', 'լ': 'l', 'խ': 'kh', 'ծ': 'ts', 'կ': 'k', 'հ': 'h', 'ձ': 'dz',
    'ղ': 'gh', 'ճ': 'ch', 'մ': 'm', 'յ': 'y', 'ն': 'n', 'շ': 'sh', 'չ': 'ch', 'պ': 'p',
    'ջ': 'j', 'ռ': 'r', 'ս': 's', 'վ': 'v', 'տ': 't', 'ր': 'r', 'ց': 'ts', 'փ': 'p',
    'ք': 'k', 'օ': 'o', 'ֆ': 'f',
}
_ARMENIAN_VOWELS = 'աեէըիոօ'


def _armenian_step(lower, i):
    c = lower[i]
    if c == 'ո' and lower.startswith('ու', i):
        return 'u', 2
    if c == 'ո':
        return ('vo' if _at_start(lower, i) else 'o'), 1
    if c == 'ե':
        start = _at_start(lower, i) or lower[i - 1] in _ARMENIAN_VOWELS
        return ('ye' if start else 'e'), 1
    if c == 'և':
        return ('yev' if _at_start(lower, i) else 'ev'), 1
    if c in _ARMENIAN:
        return _ARMENIAN[c], 1
    return None


def _armenian(token):
    return _walk(token, _armenian_step)
