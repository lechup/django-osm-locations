"""
Translating request parameters into OpenSearch queries.

Kept apart from the views so the query shape can be tested without a server.
"""
import itertools
import math
import re
from collections import Counter, namedtuple

from django.conf import settings

from ..search.indexes import INDEXES, POSTCODES, PREFIX_LONGEST
from ..utils.twins import TWIN_OF
from .street_words import ABBREVIATIONS, WITHOUT_A_DOT, fold, read_street_words, skipped_street_words

MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 20
#: How far into the results a search pages: OpenSearch's
#: index.max_result_window, which the indexes leave at its default. A page
#: past it is refused by the index, a 500, so it is refused here, a 400.
MAX_RESULT_WINDOW = 10000

# Geometry is in the index, but sending a country border with every hit in a
# list response is wasteful, so it is excluded unless explicitly asked for.
# A town's postcodes are hundreds, a big city's thousands: on the detail
# endpoint, and in a list where ``fields`` asks for them.
LIST_EXCLUDES = ['geometry', 'postcodes']


class QueryError(ValueError):
    """A request parameter that cannot be turned into a query."""


def _type_names(value):
    names = [part.strip() for part in value.split(',') if part.strip()]
    unknown = [name for name in names if name not in INDEXES]
    if unknown:
        raise QueryError(
            'Unknown type(s): {}. Known types: {}'.format(
                ', '.join(unknown), ', '.join(sorted(INDEXES))
            )
        )
    return names


def parse_types(value):
    """``?type=places,streets`` -> index names, defaulting to everything."""
    if not value:
        return list(INDEXES)
    return _type_names(value)


def exclude_types(names, value):
    """
    ``?exclude_type=addresses`` -> ``names`` without those.

    For suggestions as a map offers them: streets and places while a name is
    being typed, and the client asks for addresses once there is a number.
    Listing the five other types does the same, and has to be kept up to date.
    """
    if not value:
        return list(names)
    excluded = set(_type_names(value))
    kept = [name for name in names if name not in excluded]
    if not kept:
        raise QueryError('exclude_type leaves nothing to search')
    return kept


def parse_bbox(value):
    """``?bbox=minlon,minlat,maxlon,maxlat`` -> a geo_bounding_box clause."""
    if not value:
        return None
    parts = [part.strip() for part in value.split(',')]
    if len(parts) != 4:
        raise QueryError('bbox needs 4 comma-separated numbers: minlon,minlat,maxlon,maxlat')
    try:
        min_lon, min_lat, max_lon, max_lat = (float(part) for part in parts)
    except ValueError:
        raise QueryError('bbox values must be numbers')
    return {
        'geo_bounding_box': {
            'center': {
                'top_left': {'lon': min_lon, 'lat': max_lat},
                'bottom_right': {'lon': max_lon, 'lat': min_lat},
            }
        }
    }


def parse_near(value, radius):
    """``?near=lon,lat&radius=5km`` -> a geo_distance clause."""
    if not value:
        return None
    parts = [part.strip() for part in value.split(',')]
    if len(parts) != 2:
        raise QueryError('near needs 2 comma-separated numbers: lon,lat')
    try:
        lon, lat = (float(part) for part in parts)
    except ValueError:
        raise QueryError('near values must be numbers')
    return {
        'geo_distance': {
            'distance': radius or '10km',
            'center': {'lon': lon, 'lat': lat},
        }
    }


def parse_point(value, name):
    """``lon,lat`` -> (lon, lat), or a QueryError naming the parameter."""
    parts = [part.strip() for part in value.split(',')]
    if len(parts) != 2:
        raise QueryError('{} needs 2 comma-separated numbers: lon,lat'.format(name))
    try:
        lon, lat = (float(part) for part in parts)
    except ValueError:
        raise QueryError('{} values must be numbers'.format(name))
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise QueryError('{} is lon,lat: longitude first, within 180 and 90'.format(name))
    return lon, lat


# How ``prefer`` weighs a result by how far it is from the point given.
# Nothing within ``offset`` loses anything; at ``scale`` beyond it half of
# what distance can take is gone; and however far, a result keeps ``floor``
# of its score. So distance decides between results that are otherwise
# alike -- the Floriańska of the city the person is in, among the hundred
# there are -- and cannot bury one that is not: at 0.6 the most it gives is
# two thirds more, and Warszawa typed in Kraków is still Warszawa, not the
# hamlet of that name nearer by.
PREFER = {'scale': '50km', 'offset': '5km', 'floor': 0.6}


def prefer_function(value):
    """``?prefer=lon,lat`` -> a scoring function, or None without it."""
    if not value:
        return None
    lon, lat = parse_point(value, 'prefer')
    return {'script_score': {'script': {
        'source': (
            "doc['center'].size() == 0 ? params.floor : params.floor + (1 - params.floor) * "
            "decayGeoGauss(params.origin, params.scale, params.offset, 0.5, doc['center'].value)"
        ),
        'params': {'origin': '{},{}'.format(lat, lon), 'scale': PREFER['scale'],
                   'offset': PREFER['offset'], 'floor': PREFER['floor']},
    }}}


#: What a suggestion needs of a result: enough to show it, tell it from its
#: namesakes, put it on a map and ask for it again.
SUGGEST_FIELDS = ('type', 'slug', 'name', 'path', 'country', 'center', 'bbox', 'score')
#: Fields made for the response from others, and what each is made from.
MADE_FROM = {'path': ('ancestry', 'name'), 'country': ('ancestry', 'slug', 'type'), 'score': ()}


def parse_fields(value):
    """
    ``?fields=suggest`` or ``?fields=name,slug,center`` -> the fields to answer with.

    None for all of them, as before. A result is a kilobyte and more, most of
    it what a list of suggestions never shows: the ancestry three times over,
    every translation, the OSM ids.
    """
    names = [part.strip() for part in (value or '').split(',') if part.strip()]
    if not names:
        return None
    if names == ['suggest']:
        return list(SUGGEST_FIELDS)
    if 'suggest' in names:
        raise QueryError('fields is suggest, or a list of field names, not both')
    return names


def source_fields(fields):
    """
    What to ask the index for, so that ``fields`` can be answered.

    More than is answered with: the names and the ancestry are what a
    language is applied to, and what the typo stage reads the first hit by
    (``found_as_typed``, which reads ``ancestry_latin`` and ``postal_names``
    too), so the same
    query finds the same whatever fields are asked for.
    """
    wanted = {'name', 'type', 'ancestry', 'names', 'ancestry_latin', 'postal_names'}
    for name in fields:
        wanted.update(MADE_FROM.get(name, (name,)))
    return sorted(wanted)


def parse_page(page, page_size):
    """
    ``?page=`` / ``?page_size=`` -> offset and size.

    Absent means "use the default"; present but zero or negative is a mistake
    worth reporting rather than silently turning into the default.
    """
    if page in (None, ''):
        page = 1
    else:
        try:
            page = int(page)
        except (TypeError, ValueError):
            raise QueryError('page must be a positive integer')
        if page < 1:
            raise QueryError('page must be a positive integer')

    if page_size in (None, ''):
        page_size = DEFAULT_PAGE_SIZE
    else:
        try:
            page_size = int(page_size)
        except (TypeError, ValueError):
            raise QueryError('page_size must be a positive integer')
        if page_size < 1:
            raise QueryError('page_size must be a positive integer')

    page_size = min(page_size, MAX_PAGE_SIZE)
    if page * page_size > MAX_RESULT_WINDOW:
        raise QueryError('page {} of {} reaches past result {:,}, the furthest a search pages; '
                         'narrow the search instead'.format(page, page_size, MAX_RESULT_WINDOW))
    return page, page_size


#: A type, as the API names it, and the level it has in an ancestry.
ANCESTRY_LEVELS = {
    'countries': 'country',
    'country-subareas': 'countrysubarea',
    'places': 'place',
    'place-subareas': 'placesubarea',
    'streets': 'street',
}


def parse_within(value):
    """
    ``?within=douglas,places:antwerpen`` -> one filter for each ancestor.

    A slug is unique per type, not across types: Antwerpen is a city and the
    province around it, both antwerpen, so ``within=antwerpen`` is the whole
    province. In 7 of Belgium's 10 largest cities a province or an
    arrondissement has the city's slug. ``places:antwerpen`` is the city.
    """
    clauses = []
    for part in [part.strip() for part in (value or '').split(',') if part.strip()]:
        kind, typed, slug = part.partition(':')
        if not typed:
            clauses.append({'term': {'ancestry_slugs': part}})
            continue
        if kind not in ANCESTRY_LEVELS:
            raise QueryError('within: {} is not a type an ancestor can be. Those are: {}'.format(
                kind, ', '.join(ANCESTRY_LEVELS)))
        clauses.append({'nested': {'path': 'ancestry', 'query': {'bool': {'filter': [
            {'term': {'ancestry.level': ANCESTRY_LEVELS[kind]}},
            {'term': {'ancestry.slug': slug}},
        ]}}}})
    return clauses


def parse_admin_level(value):
    """``?admin_level=4`` or ``?admin_level=4,6`` -> a terms filter."""
    if not value:
        return None
    try:
        levels = [int(part) for part in str(value).split(',') if part.strip()]
    except ValueError:
        raise QueryError('admin_level must be a number, or several separated by commas')
    if not levels:
        return None
    return {'terms': {'admin_level': levels}}


# A house number as somebody types it -- 14, 12a, 12A, 5/7, 29-30, 4bis: a run
# that starts with a digit, wherever in the query it stands. "Gajcego 14,
# Łódź", "Łódź, Gajcego 14" and "14 Gajcego" all carry one; A4 does not, being
# a road.
HOUSE_NUMBER = re.compile(r'(?<!\w)\d[\w/-]*')
HOUSE_NUMBER_LEADING_DIGITS = re.compile(r'\d+')

# What people in Poland write around an address and no name in OSM carries.
# Against the Poland pack every "ul. ..." of the API check missed, as did
# every query with a postcode, and 93 of 98 with a flat number: each was a
# word no name had, so nothing had every word, and the fallback to any word
# answered with the city.
#
# "ul." is never part of a name: OSM has Floriańska, not ul. Floriańska.
# "ulica" is, in Croatia, so which words are skipped depends on the languages
# a query is asked in: see street_words.SKIPPED_BY_LANGUAGE.
# The words of a street's kind that are abbreviated -- al., os., pl., and
# Str., Rd, Ave, bd, v.le in other languages -- are read by
# street_words.read_street_words: written out for scoring, and not required
# where the name may leave the word out or the abbreviation is not its start.
# 31-019, the Polish form.
POSTCODE = re.compile(r'(?<!\w)\d{2}-\d{3}(?!\w)')
# 22299, the form of Germany, France, Italy, Spain and the United States --
# and a house number there as well, so five digits are a postcode only
# beside another number: see five_digit_postcodes.
FIVE_DIGITS = re.compile(r'(?<![\w/-])\d{5}(?![\w/-])')
# The postcodes of other countries, as their addresses carry them. Read as
# words, each was one that no name had: nothing had every word, and the
# fallback to any word answered with the town. That was 200 of the known
# questions about addresses in Liechtenstein, Luxembourg, Iceland, the Isle of
# Man and Ireland: "Rue Pierre Thinnes 20, 2614 Luxembourg" found nothing.
#
# With the country's letters before it: L-2614, CH-8001, D-22299, S-111 51.
# Spain writes its roads so, A-7052 and N-340, so only where a postcode
# stands: see _where_a_postcode_stands.
LETTERED = re.compile(r'(?<![\w-])[A-Za-z]{1,2}-(?:\d{4,5}|\d{3}(?: \d{2})?)(?![\w/-])')
# Britain's and the Isle of Man's, SW1A 1AA, IM2 4AP: no name is shaped so.
BRITISH = re.compile(r'(?<!\w)[A-Za-z]{1,2}\d[A-Za-z\d]? ?\d[A-Za-z]{2}(?!\w)')
# Ireland's Eircode, X91 F974: its last four with a digit, or in capitals, as
# "A12 Main" is not.
EIRCODE = re.compile(r'(?<!\w)[A-Za-z]\d[\dWw] ?(?:(?=[A-Za-z]*\d)[A-Za-z\d]{4}|[A-Z]{4})(?!\w)')
# The Netherlands', written together, 1012lg, anywhere; and 1012 LG, in
# capitals -- "1012 de" is a number and a word -- where a postcode stands,
# as "1234 SW 8th St" and "1234 NE Main St" are an American house and its
# quarter of the town.
DUTCH = re.compile(r'(?<!\w)\d{4}[A-Za-z]{2}(?!\w)')
DUTCH_SPACED = re.compile(r'(?<!\w)\d{4} [A-Z]{2}(?!\w)')
# Sweden's, 111 51, and four digits or three -- Austria, Switzerland,
# Liechtenstein, Luxembourg, Belgium, Denmark, Norway, Iceland -- where an
# address puts its postcode.
SWEDISH = re.compile(r'(?<!\w)\d{3} \d{2}(?!\w)')
SHORT = re.compile(r'(?<![\w/-])\d{3,4}(?![\w/-])')
#: What follows a postcode: the town, in words, and nothing else.
THE_TOWN = re.compile(r'\s+[^\W\d_][^\d,]*')
#: Words that say what follows is a street, not a town: "Suite 200, 1234
#: Main Street". The abbreviations read without a dot, and what each of them
#: stands for.
STREET_KINDS = frozenset(WITHOUT_A_DOT) | frozenset(
    fold(word) for words in ABBREVIATIONS.values() for word in words) | {
    'street', 'drive', 'dr', 'way', 'close', 'rue', 'calle', 'via'}
#: Words that say a number is a flat, a suite or a floor, not the house:
#: "Apt 4, 123 Main St" has its house in the part after them.
UNIT_WORDS = frozenset({'apt', 'apartment', 'suite', 'ste', 'unit', 'flat', 'floor', 'fl', 'bldg', 'building',
                        'tower', 'room', 'rm', 'lgh', 'whg', 'wohnung', 'app', 'appartement', 'piso'})
#: An English ordinal, 2nd and 4th: not the end of a British postcode, typed
#: so, as "A1 2nd" and "W42nd" are not one.
ORDINAL_END = re.compile(r'\d(?:st|nd|rd|th)$', re.IGNORECASE)
#: The country's letters before a postcode, PL-31-019, NL-1012 LG: they go
#: with it.
COUNTRY_LETTERS = re.compile(r'(?<![\w-])[A-Za-z]{1,2}-$')
# The flat after the house, "14 m. 3", "14 m 3", "14 lok. 3": dropped, since
# no address goes down to the flat.
FLAT = re.compile(r'(?<!\w)(\d[\w/-]*)\s+(?:m|lok|lokal|mieszk)\.?\s*\d[\w/-]*(?!\w)', re.IGNORECASE)
# And as other countries write it, dropped alike; each was words no name had,
# and nothing had every word:
# Denmark's floor and side, "95, 2. th.", "95 st. tv.", "1. mf.", "3. sal" --
# the dot after the floor is what tells it from "5th Avenue", and the house
# before it from a street being typed, "Douglas, St. Th", or a Portuguese
# travessa, "1. Tv. do Carmo";
FLOOR_AND_SIDE = re.compile(
    r'(?<!\w)(\d[\w/-]*\s*,?\s*)(?:\d{1,2}\.|st\.|kl\.)\s*(?:th|tv|mf|sal)(?!\w)\.?', re.IGNORECASE)
# Sweden's flat, "5 lgh 1101";
SWEDISH_FLAT = re.compile(r'(?<!\w)lgh\.?\s*\d{3,4}(?!\w)', re.IGNORECASE)
# Finland's stairway and flat, "5 A 12": a capital alone, and a number, after
# the house and before a comma or the end. "12 A" alone is house 12A. Only in
# Finland's languages, as the street words of a language are skipped: in
# Utah "350 S 400" is a house on 400 South.
STAIRWAY_AND_FLAT = re.compile(r'(?<!\w)(\d+)\s+[A-Z]\s+\d{1,3}(?=\s*(?:,|$))')
STAIRWAY_LANGUAGES = frozenset({'fi', 'sv'})
# "14/3" is house 14, flat 3, as often as it is a house numbered 14/3 -- or
# 31/33, a corner of two -- so the house alone is required and the whole
# number scores. Only digits after the slash: in Italy "15/a" is the house,
# and taking it for house 15 put 15 before it.
HOUSE_PART = re.compile(r'(?<!\w)(\d+[^\W\d_]?)/\d[\w/-]*')

#: ``q`` read for what each part of the query should do with it.
#:
#: ``required`` -- the words that all have to be found
#: ``scored`` -- what ranks: the abbreviations written out, the number whole
#: ``numbers`` -- the house numbers, as typed
#: ``postcodes`` -- 31-019
#: ``variants`` -- ``scored`` and the other ways its abbreviations read:
#:     "Pariser Pl." is Pariser plac, Pariser Platz and Pariser Place
#: ``also`` -- words that score beside ``scored``: those of the other
#:     variants, and an abbreviation typed without a dot, which may be the
#:     start of a name instead -- "Rd" of Rdzawa
#: ``relaxed`` -- ``required`` without the words a name may leave out,
#:     Osiedle, Aleja and Plac, abbreviated or whole; None where it has none
QueryReading = namedtuple('QueryReading',
                          'required scored numbers postcodes variants also relaxed',
                          defaults=((), (), None))


def _squash(text):
    return re.sub(r'\s+,', ',', ' '.join(text.split())).strip(' ,')


def five_digit_postcodes(text):
    """
    The five-digit numbers of ``text`` that are postcodes, as matches.

    "Sierichstraße 183, 22299 Hamburg" has a house and a postcode, and read
    as two house numbers it required a house numbered 22299: nothing had
    every word, and the answer was whatever had any. Alone, five digits stay
    a house number -- "12345 Main Street" -- and where every number has five,
    the last is the postcode, as an American address ends.
    """
    numbers = list(HOUSE_NUMBER.finditer(text))
    five = list(FIVE_DIGITS.finditer(text))
    if len(numbers) < 2 or not five:
        return []
    return five if len(five) < len(numbers) else five[-1:]


def other_postcodes(text):
    """
    The postcodes of ``text`` in the forms of other countries than Poland, as
    matches, in the order they stand; see LETTERED, BRITISH, EIRCODE, DUTCH,
    SWEDISH and SHORT.
    """
    found = []

    def free(match):
        return not any(match.start() < other.end() and other.start() < match.end() for other in found)

    for pattern, wanted in (
            # in capitals 2ND is a postcode's end; typed 2nd, an ordinal
            (BRITISH, lambda m: not ORDINAL_END.search(m.group()) or m.group()[-2:].isupper()),
            # its last four in letters alone only at the end: "N11 MAIN ST" is a road and a street
            (EIRCODE, lambda m: any(c.isdigit() for c in m.group()[-4:]) or not text[m.end():].strip()),
            (DUTCH, lambda m: True),
            # before LETTERED, which would take NL-1012 of NL-1012 LG
            (DUTCH_SPACED, lambda m: _where_a_postcode_stands(text, m)),
            (LETTERED, lambda m: _where_a_postcode_stands(text, m, after_a_comma=False)),
            (SWEDISH, lambda m: _where_a_postcode_stands(text, m)),
            (SHORT, lambda m: _where_a_postcode_stands(text, m))):
        found.extend(m for m in pattern.finditer(text) if free(m) and wanted(m))
    return sorted(found, key=lambda m: m.start())


def _where_a_postcode_stands(text, match, after_a_comma=True):
    """
    Where an address puts its postcode: in its last part, with the town after
    it and nothing else, and the house at an end of the part before it --
    "Víðimelur 51, 107 Reykjavíkurborg", "20 Rue Pierre Thinnes, L-2614
    Luxembourg". With the country's letters it stands out without a comma
    too, right after the house: "Rue Pierre Thinnes 20 L-2614 Luxembourg".

    Not wherever there is another number: in "Empire State Building, 350
    Fifth Avenue, New York, NY 10118" the house is 350, in "Via 25 Aprile,
    123 Milano" 123, in "Flat 3, 221 Baker Street, London" 221.
    """
    after = text[match.end():]
    if not THE_TOWN.fullmatch(after) or any(fold(word.strip('.')) in STREET_KINDS for word in after.split()):
        return False
    before = text[:match.start()]
    letters = COUNTRY_LETTERS.search(before)
    head, comma, part = before[:letters.start() if letters else len(before)].rpartition(',')
    if part.strip():
        words = part.split()
        return not after_a_comma and len(words) > 1 and HOUSE_NUMBER.fullmatch(words[-1]) is not None
    previous = head.rpartition(',')[2].split()
    return (bool(comma and previous) and fold(previous[0].strip('.')) not in UNIT_WORDS
            and any(HOUSE_NUMBER.fullmatch(word) for word in (previous[0], previous[-1])))


def _cut_postcode(text, start, end):
    """``text`` without the postcode at ``start``-``end``, and the country's letters before it."""
    letters = COUNTRY_LETTERS.search(text, 0, start)
    return text[:letters.start() if letters else start] + ' ' + text[end:]


def postcode_forms(postcodes, other_readings=True):
    """
    Each of ``postcodes`` as an address may carry it: in capitals, with its
    space and without, and without the country's letters -- Luxembourg's
    addresses have 2614 where L-2614 was typed.

    Five digits typed with the letters of a country that does not write
    them bare are read as it writes them, and only so: PL-10115 is Olsztyn's
    10-115 and not Berlin's 10115, CZ-11000 Prague's 110 00. Typed bare,
    they are read as each of those countries writes them as well
    (``other_readings``); typed as one of them writes them, 111 51 or
    31-019, as that alone.
    """
    forms = set()
    for typed in postcodes:
        for code in {typed, typed.upper()}:
            letters = COUNTRY_PREFIX.match(code)
            country = letters.group(1).upper() if letters else None
            bare = code[letters.end():] if letters else code
            # typed as five digits: 111 51 and 31-019 are each one country's already
            five = bool(re.fullmatch(r'\d{5}', bare))
            # its country's own way of writing it, where that is not bare
            own = FIVE_DIGIT_READINGS.get(country) if five else None
            # and bare as well where the country's addresses are tagged both ways
            for form in (code,) if own and country not in WRITTEN_BARE_TOO else (code, bare):
                forms.update({form, form.replace(' ', '')})
                squeezed = form.replace(' ', '')
                if BRITISH.fullmatch(squeezed) or EIRCODE.fullmatch(squeezed):
                    # the space before the last three of Britain's, the last four of Ireland's
                    cut = 3 if BRITISH.fullmatch(squeezed) else 4
                    forms.add('{} {}'.format(squeezed[:-cut], squeezed[-cut:]))
                if re.fullmatch(r'\d{4}[A-Z]{2}', squeezed):
                    forms.add('{} {}'.format(squeezed[:4], squeezed[4:]))
            if own:
                forms.add(own(bare.replace(' ', '')))
            elif five and country is None and other_readings:
                forms.update(reading(bare.replace(' ', '')) for reading in set(FIVE_DIGIT_READINGS.values()))
    return sorted(forms)


def _spaced(code):
    return '{} {}'.format(code[:3], code[3:])


def _dashed(code):
    return '{}-{}'.format(code[:2], code[2:])


#: How a country writes five digits where it does not write them bare: Poland
#: 31-019; Sweden, Czechia, Slovakia and Greece 111 51.
FIVE_DIGIT_READINGS = {'PL': _dashed, 'S': _spaced, 'SE': _spaced, 'CZ': _spaced, 'SK': _spaced,
                       'GR': _spaced}

#: Those whose addresses carry them bare too: Czechia's imported from RÚIAN
#: have 11000, Sweden's 11151 beside 111 51. Poland's have the dash, and
#: PL-10115 is not Berlin's 10115.
WRITTEN_BARE_TOO = frozenset({'S', 'SE', 'CZ', 'SK', 'GR'})


#: The country's letters a postcode may be typed with: D-10115, L-2614,
#: PL-31-019, CH-8001.
COUNTRY_PREFIX = re.compile(r'^([A-Za-z]{1,2})-(?=\d)')

#: The letters a postcode typed alone may have before it: Europe's ISO codes
#: and the older letters of its number plates, A for Austria and D for
#: Germany. No other: BV-1468 is a road of Barcelona, and not Copenhagen's
#: 1468.
POSTCODE_COUNTRY_LETTERS = frozenset(
    'AD AL AT BA BE BG BY CH CY CZ DE DK EE ES FI FL FO FR GB GG GI GR HR HU IE IM IS IT JE '
    'LI LT LU LV MC MD ME MK MT NL NO PL PT RO RS RU SE SI SK SM UA VA XK '
    'A B D E F H I L M N P S V'.split())

#: Two letters a Dutch postcode may end in that are also a quarter of an
#: American town, typed after a house number: "1234 NE" is not Leeuwarden's.
COMPASS_QUARTERS = frozenset({'NE', 'NW', 'SE', 'SW'})

#: The forms a postcode typed alone is read in, each with what else it has
#: to be, as ``other_postcodes`` reads them beside an address. Not three
#: digits: Iceland's are, and so are the house numbers asked of a street,
#: ``within`` it -- Laugavegur 101 is in Reykjavík 101.
ALONE = (
    (POSTCODE, None),
    (FIVE_DIGITS, None),
    (re.compile(r'\d{4}'), None),
    # in capitals 2ND is a postcode's end; typed 2nd, an ordinal: W42nd
    (BRITISH, lambda text: not ORDINAL_END.search(text) or text[-2:].isupper()),
    (EIRCODE, None),
    (DUTCH, None),
    (DUTCH_SPACED, lambda text: text[-2:] not in COMPASS_QUARTERS),
    (SWEDISH, None),
)


def postcode_alone(q):
    """
    ``[q]`` where it is a postcode and nothing else -- "31-019", "PL-31-019",
    "10115", "8001", "SW1A 1AA", "1012 LG" -- and ``[]`` otherwise.

    Typed beside an address, a postcode ranks the houses that carry it (see
    ``read_query``); typed alone it was looked for in names and found
    nothing, or whatever had a word like it. Alone it is asked for as a
    postcode: see ``SearchView``, which asks for digits alone by name as
    well -- "1905" is a year, a house number and the start of an address
    as often.
    """
    text = ' '.join((q or '').replace(',', ' ').split())
    letters = COUNTRY_PREFIX.match(text)
    if letters and letters.group(1).upper() not in POSTCODE_COUNTRY_LETTERS:
        return []
    bare = text[letters.end():] if letters else text
    found = any(pattern.fullmatch(bare) and (wanted is None or wanted(bare)) for pattern, wanted in ALONE)
    return [text] if found else []


def postcode_clause(postcodes, other_readings=True):
    """What carries any of ``postcodes``: a house as its own, a street, a place or a district as one of its houses'."""
    forms = postcode_forms(postcodes, other_readings)
    return {'bool': {'should': [{'terms': {'postcode': forms}}, {'terms': {POSTCODES: forms}}],
                     'minimum_should_match': 1}}


def parse_postcode(value):
    """``?postcode=31-019,31-006`` -> a filter clause, or None."""
    postcodes = [' '.join(part.split()) for part in (value or '').split(',')]
    postcodes = [code for code in postcodes if code]
    return postcode_clause(postcodes) if postcodes else None


#: What a hit carrying a postcode alone as typed is worth over one carrying
#: another country's reading of it: 10115 is Berlin's, before Olsztyn's
#: 10-115 and Stockholm's 101 15. More than what its type and its size can
#: make of any: at 2, with the packs of three countries together, Stockholm
#: and Olsztyn, places, came before Berlin's streets, and Olsztyn's
#: districts before its houses -- a place's 4 over a house's 0.5, times a
#: capital's size over a hamlet's, is some 200.
AS_TYPED_POSTCODE_BOOST = 1000.0


def typed_whole(q, source):
    """
    Whether a hit has each word of ``q`` whole, as typed, the last of several
    as the start of one: the road A-7052 has A-7052, and "45th Street 123"
    the 123 45 being typed of it; house 14201 has no 1420, and Main Street
    10115 in Dallas no D-10115.
    """
    words = re.findall(r'\w+', fold(q or ''))
    texts = [source.get('name'), source.get('house_number')] + list((source.get('names') or {}).values())
    have = {word for text in texts if text for word in re.findall(r'\w+', fold(str(text)))}
    if not words:
        return False
    whole, last = (words[:-1], words[-1]) if len(words) > 1 else (words, None)
    if any(word not in have for word in whole):
        return False
    return last is None or any(word.startswith(last) for word in have)


#: What of a hit typed_whole reads.
TYPED_WHOLE_SOURCE = ['name', 'house_number', 'names']


def postcode_or_name(q):
    """
    Whether a postcode alone may as well be a name, and is asked for as both:
    digits (a house number, a year, an address being typed: "1600"), letters
    and digits (a road: A-7052 is Andalusia's, GI-6421 Girona's), three
    digits and two ("123 45th Street" being typed).
    """
    return bool(AMBIGUOUS_POSTCODE.fullmatch(' '.join((q or '').replace(',', ' ').split())))


AMBIGUOUS_POSTCODE = re.compile(r'(?:[A-Za-z]{1,2}-)?\d+|\d{3} \d{2}')


def postcode_alone_clause(postcodes):
    """The query for a postcode alone: every hit that carries it, as typed above another reading."""
    exact, read = postcode_clause(postcodes, other_readings=False), postcode_clause(postcodes)
    if exact == read:
        return {'constant_score': {'filter': read}}
    return {'bool': {'should': [{'constant_score': {'filter': exact, 'boost': AS_TYPED_POSTCODE_BOOST}},
                                {'constant_score': {'filter': read}}],
                     'minimum_should_match': 1}}


def read_query(q, languages=None):
    """
    Split ``q`` into what has to be found, what ranks, and what is not a word of any name.

    ``languages``, as ``street_words.asked_languages`` gives them, choose the
    street words skipped; None skips those of every language.
    """
    text = q or ''
    # the floor and the flat first: the postcode stands after the house, and
    # in "Vesterbrogade 12, 2. th., 1620 København V" the floor is between
    text = SWEDISH_FLAT.sub(' ', FLOOR_AND_SIDE.sub(r'\1 ', text))
    if languages is None or STAIRWAY_LANGUAGES.intersection(languages):
        text = STAIRWAY_AND_FLAT.sub(r'\1', text)
    # what stood between two commas is gone, and one of them with it
    text = re.sub(r',(\s*,)+', ',', text)
    postcodes = POSTCODE.findall(text)
    for match in reversed(list(POSTCODE.finditer(text))):
        text = _cut_postcode(text, match.start(), match.end())
    for match in reversed(other_postcodes(text)):
        postcodes.append(match.group())
        text = _cut_postcode(text, match.start(), match.end())
    for match in reversed(five_digit_postcodes(text)):
        postcodes.append(match.group())
        text = text[:match.start()] + ' ' + text[match.end():]
    text = FLAT.sub(r'\1', text)
    text = skipped_street_words(languages).sub(' ', text)
    kept, relaxed, variants, typed = read_street_words(text)
    variants = [_squash(variant) for variant in variants]
    scored = variants[0]
    required = _squash(HOUSE_PART.sub(r'\1', kept))
    relaxed = _squash(HOUSE_PART.sub(r'\1', relaxed))
    if not required:
        # "ul." or a postcode alone: nothing of a name is left to require,
        # and the query as typed is a better answer than none
        required = scored = _squash(q or '')
        variants, typed = [scored], []
    if not relaxed or relaxed == required or not any(c.isalpha() for c in relaxed):
        relaxed = None
    known = set(_words(scored))
    also = []
    for word in [w for variant in variants[1:] for w in _words(variant)] + typed:
        if word not in known:
            known.add(word)
            also.append(word)
    return QueryReading(required, scored, HOUSE_NUMBER.findall(scored), postcodes,
                        tuple(variants), tuple(also), relaxed)


def _words(text):
    return [word for word in re.split(r'[\s,]+', text or '') if word]


# What a word found whole adds, against the same word found as a prefix.
# Above 1, because a prefix counts in two clauses: the city typed whole is
# also the start of a street named after it elsewhere, and at 1.0 "Ulica 4
# Karlovac" was Karlovačka 4 in Pula. Measured on nine packs, 1.25 to 1.5
# changed nothing else; 2.0 began to move other results, both ways.
WHOLE_WORD_BOOST = 1.5
# A word found whole in the name of the place a location is in, against the
# same word in the rest of its ancestry.
PLACE_NAME_BOOST = 2
# A word found whole among the settlements a street's houses name, which its
# ancestry does not: Buffalo for a road in Cheektowaga. Below the ancestry, so
# that a street in Buffalo comes before one addressed to it.
POSTAL_NAME_BOOST = 0.5
# The longest run of words tried as a whole name: see exact_name_functions.
# Portugal's merged parishes are named after the ones merged, "São Martinho do
# Bispo e Ribeira de Frades", and Toulouse's quarters after their parts; at
# six words neither was ever typed whole, and the part was.
EXACT_RUN_WORDS = 12
# The most runs tried, the shortest first: each is a clause for each name
# field, and a query has a limit of them.
EXACT_RUNS_MOST = 200
# A word of a query, as runs are made of them: what is between spaces and commas.
RUN_WORD = re.compile(r'[^\s,]+')
# One that is only a mark -- the slashes of "Rangueil / Sauzelong /
# Jules-Julien" -- is in a run but neither starts nor ends one, nor counts.
RUN_MARK = re.compile(r'[^\w]+')


def whole_run(q):
    """All the words of ``q`` as one run, as word_runs writes runs."""
    return ' '.join(word for word in re.split(r'[\s,]+', read_query(q).scored) if word)


def word_runs(text, longest=EXACT_RUN_WORDS):
    """
    Every run of up to ``longest`` words of ``text``, but a number alone.

    Each with its words a space apart, and as typed where that is otherwise:
    a name is matched whole, its commas too, and "Porto, Aldoar, Foz do Douro
    e Nevogilde" is the parish of Aldoar, Foz do Douro e Nevogilde typed.
    """
    text = text or ''
    words = list(RUN_WORD.finditer(text))
    runs = {}
    for start, first in enumerate(words):
        if RUN_MARK.fullmatch(first.group()):
            continue
        counted = 0
        for end in range(start, len(words)):
            if RUN_MARK.fullmatch(words[end].group()):
                continue
            counted += 1
            if counted > longest:
                break
            spaced = ' '.join(word.group() for word in words[start:end + 1])
            typed = ' '.join(text[first.start():words[end].end()].split())
            for run in (spaced, typed):
                if not HOUSE_NUMBER.fullmatch(run):
                    runs.setdefault(run)
    return list(runs)


# How far a word may be from the one meant, in the stage for typos: one
# letter in a word of three to five, two in a longer one, none in a shorter.
# The first letter is taken as typed, which is what keeps the stage quick --
# without it every word of the index is a candidate -- and people get it
# right.
FUZZINESS = 'AUTO'
FUZZY_PREFIX_LENGTH = 1
# What a misspelt match is worth against one as typed, both in one query.
FUZZY_BOOST = 0.5


def fuzzy_words(q, languages=None):
    """The words of ``q`` the typo stage looks for: all but the house numbers."""
    reading = read_query(q, languages)
    return [word for word in _words(reading.relaxed or reading.required)
            if not HOUSE_NUMBER.fullmatch(word)]


def fuzzy_clause(word):
    """``word`` as the start of a word, as every stage finds it, or misspelt whole."""
    return {'bool': {'minimum_should_match': 1, 'should': [
        {'multi_match': {
            'query': word,
            'fields': ['name', 'ancestry_names', 'ancestry_latin', 'names_all', 'postal_names'],
            'type': 'best_fields',
        }},
        {'multi_match': {
            'query': word,
            'fields': ['name.words^2', 'ancestry_names.words', 'ancestry_latin.words',
                       'names_all.words^0.5', 'postal_names.words^{}'.format(POSTAL_NAME_BOOST)],
            'type': 'best_fields',
            'fuzziness': FUZZINESS,
            'prefix_length': FUZZY_PREFIX_LENGTH,
        }},
    ]}}


def found_as_typed(q, source, languages=None):
    """
    Whether ``source``, a hit, has the words of ``q`` whole, so none is a typo.

    The last of several words may be the start of one, still being typed. A
    single word may not: "Szczecn" is the start of Szczecno, and that is how
    a misspelt Szczecin found a village.
    """
    words = [fold(word) for word in fuzzy_words(q, languages)]
    if not words:
        return True
    texts = [source.get('name')] + [entry.get('name') for entry in source.get('ancestry') or []]
    texts.extend((source.get('names') or {}).values())
    texts.extend(source.get('ancestry_latin') or [])
    texts.extend(source.get('postal_names') or [])
    have = {word for text in texts if text for word in re.findall(r'\w+', fold(text))}
    whole, last = (words[:-1], words[-1]) if len(words) > 1 else (words, None)
    if any(word not in have for part in whole for word in re.findall(r'\w+', part)):
        return False
    if last is None:
        return True
    # read as ``have`` is, in pieces: d'alene is d and the start of alene
    pieces = re.findall(r'\w+', last)
    if any(piece not in have for piece in pieces[:-1]):
        return False
    return not pieces or any(word.startswith(pieces[-1]) for word in have)


#: A word as the standard tokenizer cuts one, near enough. Chinese and
#: Japanese characters are each a word of their own there, and never cut.
WORD = re.compile(r'[^\W_\u3040-\u309f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+')


def _indexed_length(char):
    """
    How many letters ``char`` is to the index: ß two, as asciifolding makes
    it, ð one, an accent alone none, and one a letter asciifolding leaves as
    it is -- Hangul, which ``fold`` would take apart into its jamo, Cyrillic.
    """
    folded = fold(char)
    return len(folded) if folded.isascii() else 1


def within_the_prefixes(text):
    """
    ``text`` with every word cut to the longest start of a word the index
    holds (PREFIX_LONGEST letters, as the index counts them).

    The name fields are indexed as the starts of their words, up to twenty
    letters, and a query is not cut: "Hafnarfjarðarkaupstaður", typed whole,
    was twenty-three letters no start of a word had. Every house of
    Hafnarfjörður asked for by its municipality's name went unfound, and the
    fallback to any word answered with the street -- 21 of Iceland's checked
    addresses. Long compounds are as common in German, Dutch and Finnish.

    One pass over each word: a query is typed by anyone, at any length.
    """
    def cut(match):
        word, letters = match.group(), 0
        for at, char in enumerate(word):
            letters += _indexed_length(char)
            if letters > PREFIX_LONGEST:
                return word[:at]
        return word
    return WORD.sub(cut, text)


#: A house number as a word of its own: 14, 12a. Not 1000-lecia, which is a name.
WHOLE_NUMBER = re.compile(r'\d+[^\W\d_]{0,2}')


def whole_numbers(text):
    """
    The numbers of ``text`` to be found whole, and ``text`` without them.

    Names are indexed as the starts of their words, so a number typed was
    found as the start of another: in "1 Shop Street, Galway" the 1 was the
    1 of "Townparks 1st Division", and Shop Street in Tuam, under it, had
    every word and came before the house in Galway. A number before other
    words is finished; the last word may still be being typed, and "Shop
    Street 1" goes on finding 12 as before.
    """
    words = list(RUN_WORD.finditer(text or ''))
    numbers = [word for word in words[:-1] if WHOLE_NUMBER.fullmatch(word.group())]
    rest = text or ''
    for word in reversed(numbers):
        rest = rest[:word.start()] + ' ' + rest[word.end():]
    return [word.group() for word in numbers], _squash(rest)


# Letters typed as two where a keyboard has no key for them: ae, oe and ue
# for ä, ö and ü, oe and aa for ø and å. The index folds ä to a and ø to o,
# so "Aeulestrasse" was a word no name had -- Äulestrasse is aulestrasse
# there -- nor was "Aalekistevej". Where nothing has the words as typed, the
# search asks again with them folded as the index folds the letter (see
# SearchView): only then, as in Dutch, French or Finnish the same pairs are
# letters of their own, Groen, Coeur, Aalto, and the folded form would be
# the start of other names, Groningen, Courbevoie, Altona.
# Not the ue of au, eu and qu, which no ü is typed as: Bauer, Neue, Quelle;
# nor one that ends a word, as Avenue and Montague do.
TYPED_AS_TWO = re.compile(
    r'(?P<ae>[Aa])[Ee]|(?P<oe>[Oo])[Ee]|(?<![AaEeQq])(?P<ue>[Uu])[Ee](?=[^\W\d_])|(?P<aa>[Aa])[Aa]')
# A word as the index's tokenizer keeps one: "dell'Aeroporto" and "Queen's"
# whole, as street_words.WORD reads them.
LETTERS = re.compile(r"[^\W\d_]+(?:['’ʼ][^\W\d_]+)*")
# No form shorter: "Haag" as Hag, "Aach" as Ach, "Goes" as Gos would each be
# the start of every name so spelt, and found where the town as typed was not.
FOLDED_SHORTEST = 4


def _folded(text, kept=None):
    """``text`` with its pairs folded, but those of the kind ``kept``, in each word long enough after."""
    def word(match):
        form = TYPED_AS_TWO.sub(lambda pair: pair.group() if pair.lastgroup == kept else pair.group(pair.lastgroup),
                                match.group())
        return form if len(form) >= FOLDED_SHORTEST else match.group()
    return LETTERS.sub(word, text or '')


def _word_forms(word):
    """
    ``word`` with its letters typed as two folded: every pair, and every pair
    but those of one kind, as a word may have a pair spelt so and one typed
    for a letter -- "Saarbruecken" is Saarbrücken, "Laesoe" Læsø, whose æ the
    index keeps as ae. The fewest folded first.
    """
    kinds = sorted({pair.lastgroup for pair in TYPED_AS_TWO.finditer(word)})
    forms = []
    for kept in (kinds if len(kinds) > 1 else []) + [None]:
        form = _folded(word, kept)
        if form != word and form not in forms:
            forms.append(form)
    return sorted(forms, key=len, reverse=True)


# The most forms of a query asked: each is a search, if all in one request.
FOLDED_FORMS_MOST = 8


def folded_forms(text, most=FOLDED_FORMS_MOST):
    """
    ``text`` with the letters typed as two of some of its words folded, each
    word as typed or as one of its forms: in "Aaboulevarden 5, Aarhus" the
    street's aa is an å, and the city's is spelt so. Those with the fewest
    words folded first, at most ``most``; none the text as typed.
    """
    words = [(match, _word_forms(match.group())) for match in LETTERS.finditer(text or '')]
    words = [(match, forms) for match, forms in words if forms]
    found = []
    for count in range(1, len(words) + 1):
        for chosen in itertools.combinations(words, count):
            for picks in itertools.product(*(forms for _, forms in chosen)):
                form = text
                # from the end, so the places of the words before stay
                for (match, _), pick in sorted(zip(chosen, picks), key=lambda one: -one[0][0].start()):
                    form = form[:match.start()] + pick + form[match.end():]
                if form not in found:
                    found.append(form)
                if len(found) >= most:
                    return found
    return found


def strict_clauses(reading):
    """
    Every word required, each in whichever of the name fields holds it; a
    number before other words whole (see ``whole_numbers``).
    """
    numbers, rest = whole_numbers(reading.required)
    clauses = [{
        'multi_match': {
            'query': within_the_prefixes(rest),
            # one analyzer across them, so each word may be found in
            # whichever of them holds it; a street's postal town too, see
            # POSTAL_NAME_BOOST
            'fields': ['name', 'ancestry_names', 'ancestry_latin', 'names_all', 'postal_names'],
            'type': 'cross_fields',
            'operator': 'and',
        }
    }] if rest or not numbers else []
    clauses.extend(whole_number_clause(number) for number in numbers)
    return clauses


#: Where a number is looked for whole: the words of the name fields.
WHOLE_WORD_FIELDS = ['name.words', 'ancestry_names.words', 'ancestry_latin.words', 'names_all.words',
                     'postal_names.words']

#: Those of them that hold the location's own name, in any language.
OWN_NAME_WORDS = ('name.words', 'names_all.words')

#: What follows a house number written as one word and is still that house:
#: 14a, 14bis.
HOUSE_SUFFIX = '[a-z]|bis|ter|quater'

#: What follows a number in a name: West 34th Street, Rue du 1er Mai, typed
#: "34" and "1". Only in the location's own name: in its ancestry the 1st of
#: "Townparks 1st Division" took the 1 of "1 Shop Street, Galway".
ORDINAL_SUFFIX = 'st|nd|rd|th|er|re|eme'


def whole_number_clause(number):
    """
    ``number`` as a word of its own, or as the house it is with a letter or
    bis after it -- asked for "Floriańska 14 Kraków", 14a is the house after
    14 -- or, in the location's own name, as the ordinal it is written as;
    while "140", or the 1st of an ancestor, is another number.
    """
    whole = {'multi_match': {'query': number, 'fields': WHOLE_WORD_FIELDS, 'type': 'best_fields'}}
    if not number.isdigit():
        return whole
    written = [{'regexp': {field: {'value': '{}({}{})'.format(
        number, HOUSE_SUFFIX, '|' + ORDINAL_SUFFIX if field in OWN_NAME_WORDS else '')}}}
        for field in WHOLE_WORD_FIELDS]
    return {'bool': {'minimum_should_match': 1, 'should': [whole] + written}}


def build_query(q=None, within=None, bbox=None, near=None, radius=None,
                admin_level=None, strict=True, fuzzy=False, relaxed=False, languages=None,
                postcode=None, by_postcode=False):
    """
    Assemble the bool query.

    ``q`` scores; everything else filters, so filters stay out of the scoring
    path and get cached by OpenSearch.

    ``strict``: every word of ``q`` has to be found, in the name or in the
    ancestry. Matching any one of them was enough before, so "krakow,
    kazimierz" was answered with powiat krakowski, the city of Kraków and every
    Kazimierz in Poland -- and the Kazimierz in Kraków, the one that has both
    words, came 337th, since an ancestor and a name in two different fields
    earned no more than one of them. The view drops back to ``strict=False``
    when nothing has every word, so a typo still finds something.

    What is required and what scores are read from ``q`` by ``read_query``:
    "ul. Floriańska 14/3, 31-019 Kraków" requires Floriańska, 14 and Kraków.

    ``relaxed``: a strict stage without the words a name may leave out. "os.
    Urocze 5" is first asked as Osiedle Urocze, found as the start of the
    word, and only when nothing has that as Urocze: required from the start
    it was not, and "Plac Nowy, Kraków" found the village Nowy Kraków.

    ``fuzzy``: the stage for typos, between the two. Every word still has to
    be found, but misspelt will do -- "Warszwa", "Marszałkowska Warszwa".
    What the strict stage finds is found here too and scored as there, with
    the misspelt matches among it at half their score, so one answer is
    ranked rather than two put end to end: "Hambrug" is Hamburg before the
    street Hambrüggeweg. Not for addresses: a misspelt street is found as a
    street, and its houses would be a hundred more of the same. See
    ``SearchView``.

    ``languages``: those the query is asked in, which choose the street words
    it skips (see ``read_query``).

    ``postcode``: ``?postcode=``, what carries one of them (see
    ``postcode_clause``). ``by_postcode``: ``q`` is a postcode alone, and is
    asked for as one, not looked for in names: see ``postcode_alone``.
    """
    must, should, filters = [], [], []
    if q and by_postcode:
        # every hit carries it alike: what it is and how big rank them
        must.append(postcode_alone_clause(postcode_alone(q) or [q]))
        q = None
    reading = read_query(q, languages) if q else None
    if reading and relaxed and reading.relaxed:
        # Osiedle, Aleja and Plac, however typed, are no longer required:
        # nothing had them, and the name is as often written without
        reading = reading._replace(required=reading.relaxed)

    if q and strict:
        must.extend(strict_clauses(reading))

    if q:
        (should if strict else must).append({
            'multi_match': {
                # relaxed, any word of what is required will do: a flat
                # number would find every house numbered 3
                'query': ' '.join((reading.scored,) + reading.also) if strict else reading.required,
                # the name matters most, its unfolded form more than the
                # n-grammed one, and ancestry lets "krakow florianska" work.
                # names_all sits below both so a native-name match still wins:
                # searching "polska" should not be outranked by somewhere whose
                # Polish translation happens to match. A whole translation
                # typed -- "Warsaw" -- is the native name's whole name typed.
                'fields': ['name.exact^4', 'names_all.exact^3', 'name^2', 'ancestry_names',
                           'ancestry_latin', 'names_all^0.5'],
                'type': 'best_fields',
            }
        })

    if q and strict:
        should.append({
            'multi_match': {
                'query': reading.required,
                # each word typed that is found whole, in whichever field;
                # see WORDS in the index definitions. A place's name above
                # the rest of the ancestry, which also has the regions named
                # after their cities: see place_names.
                'fields': ['name.words^2', 'place_names^{}'.format(PLACE_NAME_BOOST),
                           'ancestry_names.words', 'ancestry_latin.words', 'names_all.words^0.5',
                           'postal_names.words^{}'.format(POSTAL_NAME_BOOST)],
                'type': 'cross_fields',
                'boost': WHOLE_WORD_BOOST,
            }
        })

    if q and fuzzy and fuzzy_words(q, languages):
        as_typed = {'bool': {'must': must, 'should': should}}
        misspelt = {'bool': {
            'must': [fuzzy_clause(word) for word in fuzzy_words(q, languages)],
            'must_not': [{'term': {'type': 'addresses'}}],
            'boost': FUZZY_BOOST,
        }}
        must = [{'bool': {'should': [as_typed, misspelt], 'minimum_should_match': 1}}]
        should = []

    filters.extend(parse_within(within))

    bbox_clause = parse_bbox(bbox)
    if bbox_clause:
        filters.append(bbox_clause)

    near_clause = parse_near(near, radius)
    if near_clause:
        filters.append(near_clause)

    level_clause = parse_admin_level(admin_level)
    if level_clause:
        filters.append(level_clause)

    postcode_filter = parse_postcode(postcode)
    if postcode_filter:
        filters.append(postcode_filter)

    if not must and not filters:
        return {'match_all': {}}

    query = {'bool': {}}
    if must:
        query['bool']['must'] = must
    if should:
        query['bool']['should'] = should
    if filters:
        query['bool']['filter'] = filters
    return query


# A search can span indexes with different mappings -- places have `area`,
# streets have `length` -- and sorting on a field an index does not define is an
# error unless `unmapped_type` says how to treat it.
SIZE_SORT = [
    {'area': {'order': 'desc', 'missing': '_last', 'unmapped_type': 'double'}},
    {'length': {'order': 'desc', 'missing': '_last', 'unmapped_type': 'double'}},
]


# How much each type is worth relative to the others on an equal text match.
# Without this, searching "warszawa" over a country's worth of data returns the
# three districts named Warszawa before the city of 1.8 million people, because
# nothing in a text score knows that a place matters more than a subdivision of
# one. Override with LOCATIONS_TYPE_BOOSTS.
DEFAULT_TYPE_BOOSTS = {
    'countries': 8.0,
    # Divisions rank above the settlements inside them, so that searching a
    # region's name reaches the region: "ireland" should offer Northern
    # Ireland before Belfast, and "yorkshire" the county before any town in
    # it.
    #
    # A division whose whole name was typed loses that edge over places: see
    # DIVISION_NAMED_WEIGHT. Override with LOCATIONS_TYPE_BOOSTS.
    'country-subareas': 5.0,
    'places': 4.0,
    'place-subareas': 2.0,
    'streets': 1.0,
    # Below streets on purpose. There are 8.5 million addresses for Poland
    # against 1.9 million streets, so a search for "Lakowa" would otherwise
    # bury the street under every house on it.
    'addresses': 0.5,
}


def type_boosts():
    configured = getattr(settings, 'LOCATIONS_TYPE_BOOSTS', None)
    return dict(configured) if configured else dict(DEFAULT_TYPE_BOOSTS)


# house_number_sort is a 32-bit integer, and a term beyond it is an error
# rather than a miss: a phone number typed into the search box must not 400.
HOUSE_NUMBER_SORT_MAX = 2 ** 31 - 1

# What an address is worth when its number is the one typed, multiplied in as
# the type weights are. Both apply to 14 when 14 is typed, only the second to
# 14a and 14/16, and neither to 142.
#
# Together they stay below what a street is worth over an address, 2.0: the
# number decides between addresses, and does not lift one over a street that
# matched as well. At 2.0 and 1.5, "3 Maja Kraków" found Księdza Franciszka
# Maja 3 before any street called 3 Maja.
#
# A number typed twice is the exception, and the third weight is for it:
# "3 Maja 3" can only be house 3, and the street 3 Maja has every word of it.
#
# The fourth is for 14/3 typed and a house numbered 14/3 there, over house 14.
# Times the first two it is still below 2.0.
HOUSE_NUMBER_WEIGHTS = {
    'house_number': 1.25,
    'house_number_sort': 1.2,
    'typed_twice': 2.0,
    'whole_number': 1.3,
}

# What a street is worth when a number was typed and its name has none of
# them: it matched the number in its ancestry. Düsseldorf's districts are
# Stadtbezirk 1 to 10, so "Hagener Straße 7, Düsseldorf" found the street, in
# Stadtbezirk 7, with every word of the query, and before house 7 -- as
# 3 Maja is found before 3 Maja 3, which is meant for a number the street is
# named with. Half is below what a street has over an address.
NUMBER_NOT_THE_STREETS_WEIGHT = 0.5


# What a location is worth when its whole name is some of the words typed,
# one after another. Multiplied in, as the type weights are, which an amount
# added to the text score could not outweigh: at any amount "Skopje, Butel"
# kept Opština Butel, a country subarea, before the district Butel. Measured
# on nine packs at 1, 2 and 3, the district check went 89.4, 90.6, 91.6% and
# districts found first 87.7, 90.1, 93.0%; streets and addresses held.
EXACT_NAME_WEIGHT = 3.0

# What a division is worth when the whole query is its name or one of its
# translations. Divisions rank above places so that a region's name reaches
# the region -- "ireland", "yorkshire" -- where a town matches by its ancestry
# or in part. Where the whole name of both was typed, the place is what is
# searched for more often (decided 2026-12-09): "Santa Fe" was Santa Fe
# County, which two of its translations call Santa Fe, before the city, and
# "Gdańsk" the county before the city. Halved, a division is 2.5 to a place's
# 4, still above a district's 2: a place raised instead went above the
# district of its name too, and "Nowa Huta" was a village, not Kraków's. A
# region's size still tells against a hamlet's: "Kent" is the county.
DIVISION_NAMED_WEIGHT = 0.5


# How many people a place or a district counts as at least: by its people,
# else its place's, else its area in km2. Nothing else sized a place with no
# population in OSM and no border: a point weighed log10(2) = 0.3 against a
# street's 3 to 6 from its town, so Malbun and Schaanwald, villages with no
# population in OSM, came under their own streets, and Dublin's Ballsbridge
# and Rathmines under streets named for them.
#
# Measured on 8 small packs, pl and de (7,900 checks, 2026-12-19): failures
# 65 -> 58 at 30, 100 and 300 alike. On random samples of 120 at 300 a
# district asked by its name alone lost to a hamlet of the name, pl 11 of the
# districts of towns under 91,000, dk 24; at 30 pl 1, dk 0. At any floor a
# division with no population typed whole loses to a place of its name where
# that place's name is a run of the words: "County Louth" is the village
# Louth, 6 of ie's 120 sampled divisions (halved by DIVISION_NAMED_WEIGHT,
# while the village takes EXACT_NAME_WEIGHT), and so do 3 of pl's 120 gminas
# with people: "gmina Lubartów" is a hamlet Lubartów in lubuskie. 30 was
# chosen.
SIZELESS_PEOPLE = 30
# A country too: Monaco's has no population in OSM and 2 km2, and Vatican
# City's 0.49 km2 weighed 8 x 0.40 against a place's 4 x 1.5 at the floor.
SIZELESS_TYPES = ['countries', 'places', 'place-subareas']
# How much a size under the floor still counts: ln(2 + slope x size), scaled
# to log10(2 + SIZELESS_PEOPLE) at the floor, so it rises from 0.98 of the
# floor at nothing to the floor itself, where log10(2 + size) goes on. Equal
# at the floor, two namesakes were ordered by the text alone, or by the
# order of the index: a village of 25 km2 and a point.
SIZELESS_SLOPE = 0.001


def small_size_function(field):
    """The size of a hit under SIZELESS_PEOPLE by ``field``: see SIZELESS_SLOPE."""
    return {
        'field_value_factor': {'field': field, 'modifier': 'ln2p', 'factor': SIZELESS_SLOPE, 'missing': 0},
        'weight': math.log10(2 + SIZELESS_PEOPLE) / math.log(2 + SIZELESS_SLOPE * SIZELESS_PEOPLE),
    }


def small_size(size):
    """What small_size_function makes of ``size``: for api_check.weighed and the tests."""
    return (math.log10(2 + SIZELESS_PEOPLE) * math.log(2 + SIZELESS_SLOPE * size)
            / math.log(2 + SIZELESS_SLOPE * SIZELESS_PEOPLE))


# What an address is worth when it has the postcode typed, and a street, a
# place or a district when one of its houses has. A help and not a
# requirement: 9.8% of Poland's addresses carry none, and one typed wrong
# should not lose the house. With the house number it
# may lift an address over a street, which is right -- whoever types both
# means the house.
POSTCODE_WEIGHT = 1.5

#: And a street, a place or a district by its houses' postcode: less than a
#: house by its own, so that the house of the number typed, which has none,
#: still comes before its street, which has its neighbours' -- at 1.5 they
#: tied, 0.75 each.
POSTCODE_HELD_WEIGHT = 1.2


def house_number_functions(q):
    """
    Scoring functions that put the address with the typed number first.

    The number is matched as a word of the name, and names are indexed as
    prefixes, so "6" is found in Heiterwanger Straße 69 as much as in 6 and
    the two score the same. Which came first was the order they had been
    indexed in: in München 6 came sixth, behind 60-69, and in Łódź Gajcego 14
    seventh, behind 140-148 and 146A. That was 11 of the 13 address queries
    to miss the top five in the search check of the rebuilt packs.

    Matched on the keyword as typed and as upper and lower case, since OSM
    has both 12a and 12A, and on the leading integer, so a typed 14 still
    prefers 14a to 142.

    A number can be the street's rather than the house's. Every Polish town
    has a 3 Maja, an 11 Listopada, an Osiedle 1 Maja, and "3 Maja Kraków"
    asks for the street; weighting house 3 put 3 Maja 3 above it, and
    "1 Maja Łódź" got Osiedle 1 Maja 1 before the osiedle. So a number counts
    only on an address whose street does not have it already -- unless it is
    typed twice, which is "3 Maja 3": house 3 on 3 Maja, and before the
    street.

    "14/3" is matched whole and as house 14, the flat it more often means; a
    postcode or "m. 3" is not a house number at all (see ``read_query``).
    Where a house is numbered 14/3 it comes before house 14: in Estonia,
    Hungary and Moldova that is how houses are numbered, and in the repaired
    packs "Väike-Paala 4/2" in Tallinn found house 4 first. In Poland there is
    rarely a 14/3 to find, and house 14 is found as before.
    """
    found = read_query(q).numbers if q else []
    if not found:
        return []
    digits = {number: HOUSE_NUMBER_LEADING_DIGITS.match(number).group() for number in found}
    typed_twice = {lead for lead, count in Counter(digits[n] for n in found).items() if count > 1}
    numbers = sorted(digits)

    def unless_the_streets(lead, clause):
        if lead in typed_twice:
            return clause
        # the whole street name, with the number as a word of it: 3 in
        # "Aleja 3 Maja" or "3/5 Maja", not in "Aleja 30-lecia"
        in_street = {'regexp': {'street_name': '(.*[^0-9])?{}([^0-9].*)?'.format(lead)}}
        return {'bool': {'filter': [clause], 'must_not': [in_street]}}

    functions = []
    for number in numbers:
        house = HOUSE_PART.sub(r'\1', number)
        forms = sorted({number, number.lower(), number.upper(), house, house.lower(), house.upper()})
        functions.append({
            'filter': unless_the_streets(digits[number], {'terms': {'house_number': forms}}),
            'weight': HOUSE_NUMBER_WEIGHTS['house_number'],
        })
        if house != number:
            whole = sorted({number, number.lower(), number.upper()})
            functions.append({
                'filter': unless_the_streets(digits[number], {'terms': {'house_number': whole}}),
                'weight': HOUSE_NUMBER_WEIGHTS['whole_number'],
            })
        if digits[number] in typed_twice:
            functions.append({
                'filter': {'terms': {'house_number': forms}},
                'weight': HOUSE_NUMBER_WEIGHTS['typed_twice'],
            })
    for lead in sorted(set(digits.values()), key=int):
        if int(lead) > HOUSE_NUMBER_SORT_MAX:
            continue
        functions.append({
            'filter': unless_the_streets(lead, {'term': {'house_number_sort': int(lead)}}),
            'weight': HOUSE_NUMBER_WEIGHTS['house_number_sort'],
        })
    return functions


def number_not_the_streets_functions(q):
    """
    A scoring function for the streets a typed number found by their ancestry.

    Every word typed has to be found, in the name or above it, and a district
    can be numbered: see ``NUMBER_NOT_THE_STREETS_WEIGHT``. A street named
    with one of the numbers -- 3 Maja, 11 Listopada -- is left as it was.
    """
    found = read_query(q).numbers if q else []
    if not found:
        return []
    leads = sorted({HOUSE_NUMBER_LEADING_DIGITS.match(number).group() for number in found}, key=int)
    named_with_one = [{'regexp': {'name.keyword': '(.*[^0-9])?{}([^0-9].*)?'.format(lead)}} for lead in leads]
    return [{
        'filter': {'bool': {'filter': [{'term': {'type': 'streets'}}], 'must_not': named_with_one}},
        'weight': NUMBER_NOT_THE_STREETS_WEIGHT,
    }]


def exact_name_functions(q, languages=None):
    """
    A scoring function for the locations whose whole name was typed, among other words.

    name.exact is matched against the whole query, and the city is in the
    query: "Berlin, Friedrichshain" found Friedrichshain-Kreuzberg first and
    Friedrichshain second, as a quarter of the districts the API check missed
    were found -- Krzyki-Partynice before Krzyki, Sendling-Westpark before
    Sendling. Each run of words typed is tried as a whole name -- but the
    whole query, which name.exact weighs already: typed whole, "Vila" is as
    likely the start of Vila Nova de Gaia as the village called Vila.

    A street word the query skips is tried both ways, since a name may carry
    it: "Ulica Stjepana Radića 16, Zadar" is tried as Stjepana Radića 16, a
    house in Sukošan, and as Ulica Stjepana Radića 16, the one in Zadar. Only
    the whole query read without the word is left to name.exact, which is
    matched against that.
    """
    if not q:
        return []
    runs, whole = {}, set()
    skipped = read_query(q, languages).variants
    for variant in skipped:
        whole.update({' '.join(_words(variant)), ' '.join(variant.split())})
    as_typed = read_query(q, ()).variants
    for variant in skipped + tuple(v for v in as_typed if v not in skipped):
        # "Berliner Str. Potsdam" is tried as Berliner Straße, and "Pariser
        # Pl." as Pariser plac, Platz and Place
        runs.update((run, None) for run in word_runs(variant) if run not in whole)
    if not runs:
        return []
    runs = sorted(runs, key=lambda run: len(_words(run)))[:EXACT_RUNS_MOST]
    return [{
        'filter': {'bool': {'should': [
            {'match': {field: run}} for run in runs for field in ('name.exact', 'names_all.exact')
        ]}},
        'weight': EXACT_NAME_WEIGHT,
    }]


def division_named_functions(q):
    """A scoring function for the divisions whose whole name, or a translation of it, is ``q``."""
    whole = ' '.join((q or '').split())
    if not whole:
        return []
    return [{
        'filter': {'bool': {
            'filter': [{'term': {'type': 'country-subareas'}}],
            'should': [{'match': {'name.exact': whole}}, {'match': {'names_all.exact': whole}}],
            'minimum_should_match': 1,
        }},
        'weight': DIVISION_NAMED_WEIGHT,
    }]


def apply_scoring(query, q=None, prefer=None, languages=None):
    """
    Scale each hit's score by what kind of location it is, and by its size.

    Both are multiplicative rather than additive: an additive boost competes
    with the text score and its effect depends on how well the text matched,
    while a weight multiplies whatever the text scored, so the ordering between
    types holds for a strong match and a weak one alike.

    The size factor is what separates hits that match the text equally well. A
    prefix search for "krak" matches Kraków, Krakowiany and Krakuszowice
    identically -- nothing in the text says which one anybody meant -- so the
    city of 800,000 should come first. Population is sparse in OSM, hence the
    fallback to area, and both are damped by a logarithm so that size nudges
    the order rather than dictating it.

    Addresses have no size to tell them apart, and ``q``'s house number does
    it instead: see ``house_number_functions``.

    ``prefer`` is a point the results nearer to are worth more: see ``PREFER``.
    """
    functions = [
        {'filter': {'term': {'type': name}}, 'weight': weight}
        for name, weight in sorted(type_boosts().items())
    ]
    # Population where there is one, area otherwise -- the two filters are
    # complementary, and function_score skips a function whose filter does not
    # match, so exactly one of them applies to any hit. Appending both
    # unfiltered instead made them compound, and a hit carrying both signals
    # beat one carrying a single larger signal: Belfast, a node with 333,000
    # people and no polygon, scored 8.3 against 72.0 for Fermanagh and Omagh,
    # a district of 13,757 whose only advantage was having an area at all.
    # Most places are nodes -- 97.9% of the imported UK ones have no border --
    # so this was the common case rather than an edge one.
    has_population = {'range': {'population': {'gt': 0}}}
    has_place_population = {'range': {'place_population': {'gt': 0}}}
    # A street has neither, and few districts have people of their own, so
    # they take their place's: see PLACE_POPULATION in the index definitions.
    # A district is as big as its place even when it has people of its own:
    # sized by them, Düsseldorf's Holthausen (12,000) came after Mülheim's,
    # a point with none, sized by its city (167,000) -- for "Düsseldorf,
    # Holthausen". Its people are always fewer than its place's.
    a_district_in_a_place = {'bool': {'filter': [{'term': {'type': 'place-subareas'}}, has_place_population]}}
    by_its_people = {'bool': {'filter': [has_population], 'must_not': [a_district_in_a_place]}}
    in_a_place_with_one = {'bool': {'filter': [has_place_population], 'must_not': [by_its_people]}}
    by_its_area = {'bool': {'must_not': [has_population, has_place_population]}}
    # A place, a district or a country counts as SIZELESS_PEOPLE people at
    # least, by whichever of the three sizes it has: a known 15 is not worth
    # less than nothing known. Under that the size still orders, within a
    # few hundredths: see small_size_function.
    for kind, field in ((by_its_people, 'population'), (in_a_place_with_one, 'place_population'),
                        (by_its_area, 'area')):
        small = {'bool': {'filter': [kind, {'terms': {'type': SIZELESS_TYPES}}],
                          'must_not': [{'range': {field: {'gte': SIZELESS_PEOPLE}}}]}}
        functions.append({
            'filter': {'bool': {'filter': [kind], 'must_not': [small]}},
            'field_value_factor': {
                'field': field,
                'modifier': 'log2p',
                'factor': 1.0,
                'missing': 0,
            }
        })
        functions.append(dict(small_size_function(field), filter=small))
    functions.extend(exact_name_functions(q, languages))
    functions.extend(division_named_functions(q))
    functions.extend(house_number_functions(q))
    functions.extend(number_not_the_streets_functions(q))
    postcodes = read_query(q).postcodes if q else []
    if postcodes:
        # the house, and its street, town and district: Floriańska in Kraków,
        # not the one in Łódź, for "Floriańska, 31-019"
        forms = postcode_forms(postcodes)
        functions.append({'filter': {'terms': {'postcode': forms}}, 'weight': POSTCODE_WEIGHT})
        functions.append({'filter': {'terms': {POSTCODES: forms}}, 'weight': POSTCODE_HELD_WEIGHT})
    nearer = prefer_function(prefer)
    if nearer:
        functions.append(nearer)
    return {
        'function_score': {
            'query': query,
            'functions': functions,
            'score_mode': 'multiply',
            'boost_mode': 'multiply',
        }
    }


# Along a street, in the order a person walks it: 1, 2, 3, 3 B, 5/7, 10, 12,
# 12a. The leading integer does the ordering and the raw keyword breaks the
# tie between 12 and 12a; anything with no digit to lead with -- "Unit 10",
# "Inside WH Smith", 0.2% at most in any country -- goes last. unmapped_type
# is needed for the same reason it is in SIZE_SORT: the same request can
# span the streets index, which has neither field.
NUMBER_SORT = [
    {'house_number_sort': {'order': 'asc', 'missing': '_last', 'unmapped_type': 'integer'}},
    {'house_number': {'order': 'asc', 'unmapped_type': 'keyword'}},
]


def build_sort(order, has_query, types=None):
    """
    ``?order=`` -> a sort clause.

    Relevance is the default when there is a query. Without one it would be
    meaningless, so size takes over: largest area, longest street -- except
    for a request that is only addresses, which have no size worth the name
    and whose natural order is the house number.
    """
    if order == 'name':
        return [{'name.keyword': {'order': 'asc', 'unmapped_type': 'keyword'}}]
    if order == 'number':
        return list(NUMBER_SORT)
    if order == 'size':
        return list(SIZE_SORT)
    if order == 'relevance' or (order is None and has_query):
        return ['_score']
    if order is None and types is not None and list(types) == ['addresses']:
        return list(NUMBER_SORT)
    return list(SIZE_SORT)


# Below this many letters, and with no digit, a query is the start of a
# name and no address is meant yet: "Ma" is the first two letters of some
# 400,000 house names in Poland and Germany, and finding five of them took a
# second -- the median with addresses was 990 ms, against 65 ms without.
ADDRESS_MIN_LETTERS = 3


def without_addresses_too_early(names, q):
    """
    ``names`` without addresses while ``q`` is too short to mean one.

    Only where something else is searched as well: a request for addresses
    alone is answered, whatever it costs.
    """
    if not q or 'addresses' not in names or len(names) == 1:
        return list(names)
    if any(c.isdigit() for c in q) or sum(c.isalpha() for c in q) >= ADDRESS_MIN_LETTERS:
        return list(names)
    return [name for name in names if name != 'addresses']


# What a search may take before OpenSearch answers with what it has. A
# suggestion that arrives after the next letter was typed is of no use.
# Override with LOCATIONS_SEARCH_TIMEOUT; None for no limit.
DEFAULT_SEARCH_TIMEOUT = '2s'


def search_timeout():
    return getattr(settings, 'LOCATIONS_SEARCH_TIMEOUT', DEFAULT_SEARCH_TIMEOUT)


#: After the score, for a postcode alone: the houses of one street together,
#: in the order it is walked, and the rest by name.
POSTCODE_TIES = [
    {'street_name': {'order': 'asc', 'missing': '_last', 'unmapped_type': 'keyword'}},
] + NUMBER_SORT + [
    {'name.keyword': {'order': 'asc', 'unmapped_type': 'keyword'}},
]


def build_body(params, types=None, strict=True, fuzzy=False, relaxed=False, languages=None,
               by_postcode=False):
    """
    Turn a request's query parameters into a full search body.

    ``types`` is the resolved list the view is searching, passed in rather
    than re-parsed from ``?type=`` because a view pinned to one type -- the
    ``/api/addresses/`` endpoint -- carries no such parameter. ``languages``
    are those the query is asked in, from the request: see
    ``street_words.asked_languages``. ``by_postcode``: ``q`` is asked for as
    the postcode it is, alone (see ``postcode_alone``).
    """
    q = params.get('q') or None
    page, page_size = parse_page(params.get('page'), params.get('page_size'))
    include_geometry = str(params.get('geometry', '')).lower() in ('1', 'true', 'yes')

    query = build_query(
        q=q,
        within=params.get('within'),
        bbox=params.get('bbox'),
        near=params.get('near'),
        radius=params.get('radius'),
        admin_level=params.get('admin_level'),
        strict=strict,
        fuzzy=fuzzy,
        relaxed=relaxed,
        languages=languages,
        postcode=params.get('postcode'),
        by_postcode=by_postcode,
    )
    if q and (types is None or 'place-subareas' in types):
        # a place drawn as a point inside the district of its name is that
        # district, which answers for both: see utils.twins
        query['bool'].setdefault('must_not', []).append({'exists': {'field': TWIN_OF}})
    if q:
        # only meaningful when something is being scored; without a query the
        # results are sorted by size anyway. A postcode alone is no name: it
        # is what a hit is and how big that ranks, not the words of the query.
        query = apply_scoring(query, None if by_postcode else q, params.get('prefer'), languages)
    else:
        # read all the same, so that a mistake in it is reported
        prefer_function(params.get('prefer'))

    sort = build_sort(params.get('order'), bool(q), types)
    if by_postcode and sort == ['_score']:
        sort += POSTCODE_TIES
    body = {
        'query': query,
        'sort': sort,
        'from': (page - 1) * page_size,
        'size': page_size,
        'track_total_hits': True,
    }
    if search_timeout():
        body['timeout'] = search_timeout()
    fields = parse_fields(params.get('fields'))
    if fields is not None:
        includes = source_fields(fields)
        if not include_geometry:
            includes = [name for name in includes if name != 'geometry']
        body['_source'] = {'includes': includes}
    elif not include_geometry:
        body['_source'] = {'excludes': LIST_EXCLUDES}
    else:
        body['_source'] = {'excludes': [name for name in LIST_EXCLUDES if name != 'geometry']}
    return body, page, page_size
