"""
Population from Wikidata, for the places OSM gives none.

OSM leaves population out more often than not where a municipality is the
place: Tielt's border and its town point both lack it, so does Sint-Niklaas,
a third of Belgium's municipalities, 234 of Britain's 564 towns of 20,000 and
174 of Germany's 671. Ranked by area alone, Tielt (20,500 people) came after
Tielt-Winge (11,568) when "Tielt" was typed. Both points name the Wikidata
item, ``wikidata=Q651811``, and the item has the figure.

So a place or district with no population of its own in OSM takes its
item's, and says so in ``population_source``. OSM's figure is never
replaced. Divisions are left as they are: their size weighs against a
place's, and that balance was set without this.

An item named by more than one row is trusted only for the one bordered
place among them -- the municipality, when its village or district carries
the municipality's item too. Otherwise a hamlet tagged with its commune's
item would take the whole commune's people.

The figure is the item's preferred one, or else its latest. Wikidata is
asked once per batch of items over its query service, and the answers are
kept a month in ``wikidata-population.json`` under ``LOCATIONS_CACHE_DIR``.
With no answer -- offline, or the service down -- the step leaves everything
as OSM has it. ``LOCATIONS_WIKIDATA_POPULATION = False`` turns it off.

Wikidata is CC0, so the figures carry no attribution of their own.
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict, namedtuple
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings

#: An item id as OSM should carry it. ``Q12;Q13`` and the like are left out:
#: two items say nothing about which one is the place.
ITEM = re.compile(r'^Q[1-9][0-9]*$')

ENDPOINT = 'https://query.wikidata.org/sparql'

#: Items per query: well inside what the service answers in its 60 seconds.
BATCH = 400

#: Larger than any one place, so a figure above it is a mistake.
MOST = 40_000_000

#: How long a cached answer is good for.
CACHE_DAYS = 30

#: Tries per batch, the waits between them doubling from WAIT seconds.
TRIES = 4
WAIT = 5

SOURCE = 'wikidata'
CACHE_FILE = 'wikidata-population.json'

QUERY = """SELECT ?item ?population ?rank ?date WHERE {{
  VALUES ?item {{ {items} }}
  ?item p:P1082 ?statement .
  ?statement ps:P1082 ?population ; wikibase:rank ?rank .
  OPTIONAL {{ ?statement pq:P585 ?date }}
}}"""

#: Deprecated statements are left out altogether.
RANKS = {
    'http://wikiba.se/ontology#PreferredRank': 2,
    'http://wikiba.se/ontology#NormalRank': 1,
}


class WikidataUnavailable(Exception):
    """The query service gave no answer after every try."""


def item_id(value):
    """``value`` if it is one Wikidata item id, else ''."""
    value = (value or '').strip()
    return value if ITEM.match(value) else ''


def enabled():
    return bool(getattr(settings, 'LOCATIONS_WIKIDATA_POPULATION', True))


def user_agent():
    from .. import __version__
    return 'django-osm-locations/{} (https://github.com/lechup/django-osm-locations)'.format(__version__)


def best(statements):
    """
    The population to take from an item's statements, ``(rank, date, value)``
    each: the preferred over the normal, then the latest, then the largest
    -- the last only so that the same answers always give the same figure.
    """
    usable = [s for s in statements if s[0] > 0 and 0 < s[2] <= MOST]
    if not usable:
        return None
    return max(usable, key=lambda s: (s[0], s[1] or '', s[2]))[2]


def ask(query, post=None):
    """The rows of a SPARQL answer, tried TRIES times before giving up."""
    post = post or _post
    for attempt in range(TRIES):
        try:
            return post(query)['results']['bindings']
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == TRIES - 1:
                raise WikidataUnavailable('HTTP {}'.format(exc.code)) from exc
            retry_after = (exc.headers or {}).get('Retry-After')
            wait = int(retry_after) if (retry_after or '').isdigit() else WAIT * 2 ** attempt
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
            if attempt == TRIES - 1:
                raise WikidataUnavailable(str(exc)) from exc
            wait = WAIT * 2 ** attempt
        time.sleep(wait)
    raise WikidataUnavailable('no answer')


def _post(query):
    data = urllib.parse.urlencode({'query': query, 'format': 'json'}).encode()
    request = urllib.request.Request(ENDPOINT, data=data, headers={
        'User-Agent': user_agent(),
        'Accept': 'application/sparql-results+json',
    })
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.load(response)


def fetch(items, post=None):
    """``{item: population or None}`` for each of ``items``, BATCH at a time."""
    items = sorted(items)
    found = {}
    for start in range(0, len(items), BATCH):
        part = items[start:start + BATCH]
        statements = defaultdict(list)
        for row in ask(QUERY.format(items=' '.join('wd:' + i for i in part)), post):
            try:
                value = int(Decimal(row['population']['value']))
            except (InvalidOperation, ValueError, KeyError):
                continue
            statements[row['item']['value'].rsplit('/', 1)[-1]].append((
                RANKS.get(row.get('rank', {}).get('value'), 0),
                row.get('date', {}).get('value'),
                value,
            ))
        for item in part:
            found[item] = best(statements.get(item, []))
    return found


def cache_path():
    from ..conf import get_cache_dir
    return os.path.join(get_cache_dir(), CACHE_FILE)


def read_cache(path, today=None):
    """The answers younger than CACHE_DAYS: ``{item: population or None}``."""
    today = today or date.today()
    try:
        with open(path, encoding='utf-8') as f:
            kept = json.load(f)
    except (OSError, ValueError):
        return {}
    oldest = (today - timedelta(days=CACHE_DAYS)).isoformat()
    return {item: value for item, (value, asked) in kept.items() if asked >= oldest}


def write_cache(path, answers, today=None):
    """Add ``answers`` to the cache, asked ``today``; written whole or not at all."""
    today = (today or date.today()).isoformat()
    try:
        with open(path, encoding='utf-8') as f:
            kept = json.load(f)
    except (OSError, ValueError):
        kept = {}
    kept.update({item: [value, today] for item, value in answers.items()})
    try:
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(kept, f, sort_keys=True)
        os.replace(path + '.tmp', path)
    except OSError:
        pass


Row = namedtuple('Row', 'model pk population bordered')


def wanted(rows):
    """
    ``{(model, pk): item}``: the places and districts with no population that
    may take their item's.

    ``rows`` is every live row naming an item, divisions included, so an item
    shared with one is seen to be shared.
    """
    from ..models import CountrySubarea, Place

    users = defaultdict(list)
    for item, row in rows:
        users[item].append(row)
    found = {}
    for item, named in users.items():
        if len(named) == 1:
            take = [r for r in named if r.model is not CountrySubarea and not r.population]
        else:
            bordered = [r for r in named if r.model is Place and r.bordered]
            take = bordered if len(bordered) == 1 and not bordered[0].population else []
        for r in take:
            found[(r.model, r.pk)] = item
    return found


def fill_population(report=None, post=None, path=None):
    """
    Give each place and district with no population its Wikidata item's.

    Returns how many took one. Scoped like the rest of a recalculation.
    """
    from ..models import CountrySubarea, Place, PlaceSubarea
    from .recalc_scope import RecalcScope

    say = report or (lambda line: None)
    if not enabled():
        say('  off: LOCATIONS_WIKIDATA_POPULATION is False')
        return 0
    rows = []
    for model in (CountrySubarea, Place, PlaceSubarea):
        live = RecalcScope.filter(model.objects.filter(is_merged=False).exclude(wikidata=''))
        for bordered in (True, False):
            for pk, item, population in live.filter(border__isnull=not bordered).values_list(
                    'pk', 'wikidata', 'population'):
                rows.append((item, Row(model, pk, population or 0, bordered)))
    targets = wanted(rows)
    if not targets:
        say('  nothing without population names a Wikidata item')
        return 0

    path = path or cache_path()
    items = set(targets.values())
    known = {item: value for item, value in read_cache(path).items() if item in items}
    try:
        asked = fetch(items - set(known), post)
    except WikidataUnavailable as exc:
        say('  Wikidata did not answer ({}); population left as OSM has it'.format(exc))
        return 0
    write_cache(path, asked)
    known.update(asked)

    by_model = defaultdict(list)
    for (model, pk), item in targets.items():
        if known.get(item):
            by_model[model].append(model(pk=pk, population=known[item], population_source=SOURCE))
    for model, objects in by_model.items():
        model.objects.bulk_update(objects, ['population', 'population_source'], batch_size=1000)
    took = sum(len(objects) for objects in by_model.values())
    say('  {:,} of {:,} places and districts without population took it from Wikidata '
        '({:,} items asked, {:,} from the cache)'.format(took, len(targets), len(asked), len(known) - len(asked)))
    return took
