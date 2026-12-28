"""
Index definitions: what each location type looks like in OpenSearch.

One index per location type, each behind an alias. Readers only ever talk to the
alias, so a rebuild can swap the whole dataset atomically.
"""
import json
import re

from django.contrib.gis.geos import GEOSGeometry

from ..models import Address, Country, CountrySubarea, Place, PlaceSubarea, Street
from ..utils.romanize import LATIN, romanize
from ..utils.same_place import fold
from ..utils.shared_slugs import SHARED_SLUG
from ..utils.twins import TWIN_OF, twins_of

#: The longest start of a word that is indexed. A word typed whole and longer
#: than this is the start of nothing: see queries.within_the_prefixes. Every
#: pack keeps the value it was built with in its index settings, so a change
#: here holds only for packs built after it.
PREFIX_LONGEST = 20

# Prefix matching without a wildcard query: index the name as edge n-grams at
# write time so "krak" hits "krakow" through an ordinary term lookup. This is
# what replaces the Postgres search_vector columns.
#
# A dot between two letters ends a word. To the standard tokenizer it does
# not -- it keeps "a.d.Saale" whole, as it does a domain name -- and Bavaria
# writes its towns so: Schwarzenbach a.d.Saale, Weidhausen b.Coburg. "Saale"
# then found neither, nor did "Schwarzenbach a.d. Saale" typed with a space.
#
# A saint is written short or in full, and the data has both: Hamburg's
# St. Pauli is typed Sankt Pauli, Sankt Peter-Ording St. Peter-Ording, St
# Albans Saint Albans. The words of a query are read as any of them, and so
# are a name's whole words; "st" after a name stays a street -- it just also
# finds a saint, which costs nothing where there is none.
ANALYSIS = {
    'char_filter': {
        'dot_between_letters': {
            'type': 'pattern_replace',
            'pattern': '(?<=\\p{L})\\.(?=\\p{L})',
            'replacement': '. ',
        },
    },
    'analyzer': {
        'location_prefix': {
            'type': 'custom',
            'char_filter': ['dot_between_letters'],
            'tokenizer': 'standard',
            'filter': ['lowercase', 'asciifolding', 'location_edge_ngram'],
        },
        # queries must not be n-grammed, only the indexed side
        'location_prefix_search': {
            'type': 'custom',
            'char_filter': ['dot_between_letters'],
            'tokenizer': 'standard',
            'filter': ['lowercase', 'asciifolding', 'location_saints'],
        },
        'location_exact': {
            'type': 'custom',
            'char_filter': ['dot_between_letters'],
            'tokenizer': 'keyword',
            'filter': ['lowercase', 'asciifolding'],
        },
    },
    'filter': {
        'location_saints': {
            'type': 'synonym',
            'synonyms': ['st, sankt, saint, sint'],
        },
        'location_edge_ngram': {
            'type': 'edge_ngram',
            'min_gram': 1,
            'max_gram': PREFIX_LONGEST,
        },
    },
}

SETTINGS = {
    'index': {
        'number_of_shards': 1,
        'number_of_replicas': 0,
        # edge n-grams make for long token streams on long street names
        'max_ngram_diff': 20,
    },
    'analysis': ANALYSIS,
}

# Whole words beside the prefixes. Prefixes are what let "krak" find Kraków,
# and also what let "Kraków" find powiat krakowski, "Lublin" Lubliniec and
# "Berlin" Berliner Straße: the city typed in full was a prefix of an
# adjective in the wrong place's ancestry or name, and that place came first --
# "Świdnicka Wrocław" in Kąty Wrocławskie, "Jesionowa Szczecin" in Szczecinek.
# A word found whole here outscores one found only as the start of another.
WORDS = {'type': 'text', 'analyzer': 'location_prefix_search'}

# Fields every location has.
BASE_PROPERTIES = {
    'id': {'type': 'long'},
    'type': {'type': 'keyword'},
    'name': {
        'type': 'text',
        'analyzer': 'location_prefix',
        'search_analyzer': 'location_prefix_search',
        'fields': {
            'exact': {'type': 'text', 'analyzer': 'location_exact'},
            'keyword': {'type': 'keyword'},
            'words': dict(WORDS),
        },
    },
    'slug': {'type': 'keyword'},
    # what earlier packs called the same location: see search.former_slugs
    'former_slugs': {'type': 'keyword'},
    'center': {'type': 'geo_point'},
    # Translations, for display. `enabled: false` stores and returns them
    # without indexing: a country carries 200-270 of them, and neither 270
    # mapping fields nor 270 inverted-index entries per country would earn
    # their keep when nothing queries them by language.
    'names': {'type': 'object', 'enabled': False},
    # Every translation as one searchable field, so "niemcy" finds
    # Deutschland without a per-language mapping. One value per translation:
    # joined into one string, "Warsaw" was a word of Warszawa's 200 names and
    # of powiat warszawski zachodni's few, and the shorter field won. ``exact``
    # is a whole translation, and without norms, so the number of them a place
    # has does not count against it.
    'names_all': {
        'type': 'text',
        'analyzer': 'location_prefix',
        'search_analyzer': 'location_prefix_search',
        'fields': {
            'exact': {'type': 'text', 'analyzer': 'location_exact', 'norms': False},
            'words': dict(WORDS, norms=False),
        },
    },
    'bbox': {'type': 'double'},
    'osm': {
        'properties': {
            'node_id': {'type': 'long'},
            'way_id': {'type': 'long'},
            'relation_id': {'type': 'long'},
            # those of the rows merged into this one, which the index leaves
            # out: an old slug ending in one of them is this location's
            'merged_node_ids': {'type': 'long'},
            'merged_way_ids': {'type': 'long'},
            'merged_relation_ids': {'type': 'long'},
            # and the register's ids of its houses merged into this one: an
            # old link to one is this house's (search.former_slugs)
            'merged_registry_ids': {'type': 'keyword', 'doc_values': False},
        }
    },
    # Which OSM admin_level this came from. Without it a constituent country, a
    # county and a gmina are indistinguishable once several countries share an
    # index, since they all land in country-subareas.
    'admin_level': {'type': 'short'},
    # denormalised ancestry, searchable and filterable by slug
    'ancestry': {
        'type': 'nested',
        'properties': {
            'level': {'type': 'keyword'},
            'slug': {'type': 'keyword'},
            'name': {
                'type': 'text',
                'analyzer': 'location_prefix',
                'search_analyzer': 'location_prefix_search',
            },
        },
    },
    # flattened copies so a plain term filter can be used without a nested query
    'ancestry_slugs': {'type': 'keyword'},
    'ancestry_names': {
        'type': 'text',
        'analyzer': 'location_prefix',
        'search_analyzer': 'location_prefix_search',
        'fields': {'words': dict(WORDS)},
    },
    # The ancestors' names in Latin letters, where they are written in another
    # script -- Θεσσαλονίκη as Thessaloniki -- so a street is found by its
    # town typed so. Apart from ancestry_names, which is kept in step with the
    # ancestry it is shown as; see latin_names.
    'ancestry_latin': {
        'type': 'text',
        'analyzer': 'location_prefix',
        'search_analyzer': 'location_prefix_search',
        'fields': {'words': dict(WORDS)},
    },
    # The places among the ancestors, in whole words. A city is often called
    # what the region round it is -- Comunidad de Madrid, the province of
    # Palermo -- so in ancestry_names a suburb's house had the city's name as
    # much as the city's did, and its shorter ancestry won: "Calle de Granada
    # 28, Madrid" was the one in Leganés. Here only the city's houses have it.
    'place_names': dict(WORDS),
}

BORDER_PROPERTIES = {
    'area': {'type': 'double'},
    # Where the administration sits, which for a ring-shaped county is
    # outside the county. Distinct from `center`, which is always inside.
    'seat': {'type': 'geo_point'},
    'seat_name': {'type': 'keyword'},
    'population': {'type': 'long'},
    'geometry': {'type': 'geo_shape'},
}

#: The population of the place a street, a district or an address is in.
#: None has a size of its own to rank by -- a street has no people, and few
#: districts are tagged with theirs -- so every Marszałkowska scored alike and
#: the one in Warszawa came 13th, and Nowa Huta, a district of Kraków, came
#: after eight villages of the name. Its place's size is what tells them
#: apart. An address has it so that it keeps its footing beside its street:
#: with the street alone lifted, "Köln, Henri-Dunant-Straße 26" was the
#: street and five others before the house.
PLACE_POPULATION = 'place_population'

#: The settlements a street's houses, or a house, name and its ancestry does
#: not: Buffalo for a road in Cheektowaga, as America addresses by post
#: office. Searched as the ancestry is, below it; see postal_names.
POSTAL_NAMES = 'postal_names'

#: The postcodes the houses of a street, a place or a district carry, as an
#: address carries its own as ``postcode``: what a postcode typed alone, or
#: asked for by ``?postcode=``, finds besides the houses. See
#: RecalculateDenormalizedFields.update_postcodes.
POSTCODES = 'postcodes'
POSTAL_NAMES_PROPERTY = {
    'type': 'text',
    'analyzer': 'location_prefix',
    'search_analyzer': 'location_prefix_search',
    'fields': {'words': dict(WORDS)},
}

ADDRESS_PROPERTIES = {
    # A point, and no extent: an address carries no geometry beyond where it
    # is, which is what makes 8.5 million of them affordable next to 1.9
    # million streets.
    'house_number': {'type': 'keyword'},
    # The leading integer, for ordering: a keyword sorts 1, 10, 11, 2 and an
    # integer cannot hold 12a. Kept beside the keyword, which breaks the tie
    # between 12 and 12a and is what gets displayed.
    'house_number_sort': {'type': 'integer'},
    'street_name': {'type': 'keyword'},
    'settlement_name': {'type': 'keyword'},
    'postcode': {'type': 'keyword'},
    # the register that added it, OSM having none: see registries
    'registry': {'type': 'keyword'},
    # and its id there, which it is the same house by from pack to pack, as
    # an OSM address is by its object: the judge finds a house drawn from
    # one pack in the other by it (quality.samples)
    'registry_id': {'type': 'keyword', 'doc_values': False},
    PLACE_POPULATION: {'type': 'long'},
    # The slug the house shared with others, where it did: see
    # utils.shared_slugs. The detail endpoint names them all when asked for it.
    SHARED_SLUG: {'type': 'keyword'},
    POSTAL_NAMES: POSTAL_NAMES_PROPERTY,
}

SUBAREA_PROPERTIES = dict(BORDER_PROPERTIES, **{
    PLACE_POPULATION: {'type': 'long'},
    POSTCODES: {'type': 'keyword'},
})

PLACE_PROPERTIES = dict(BORDER_PROPERTIES, **{
    # The district a place drawn as a point is the twin of: see utils.twins.
    TWIN_OF: {'type': 'keyword'},
    POSTCODES: {'type': 'keyword'},
})

MULTILINE_PROPERTIES = {
    'length': {'type': 'double'},
    PLACE_POPULATION: {'type': 'long'},
    'geometry': {'type': 'geo_shape'},
    POSTAL_NAMES: POSTAL_NAMES_PROPERTY,
    POSTCODES: {'type': 'keyword'},
}



def clean_ancestry(entries, own_level=None, own_slug=None):
    """
    An ancestry without repeats and without the location itself.

    The recalculation used to list a district as its own ancestor, and every
    merged duplicate of an ancestor as a second one: "Kraków > Stare Miasto >
    Kazimierz > Stare Miasto > Kazimierz" for Kazimierz itself, and a fifth of
    Poland's streets with a district twice. It no longer does; this keeps a
    document right whatever the rows say, and is what repairs the packs built
    before. Order is kept: the first of a level is the one a slug was built
    from.
    """
    seen, kept = set(), []
    for entry in entries:
        key = (entry.get('level'), entry.get('slug'))
        if key in seen or (own_slug and key == (own_level, own_slug)):
            continue
        seen.add(key)
        kept.append(entry)
    return kept


#: The ``osm`` keys for what was merged into a location, as node, way, relation.
MERGED_OSM_IDS = ('merged_node_ids', 'merged_way_ids', 'merged_relation_ids')
#: And the register's ids of those a register added, where it has any.
MERGED_REGISTRY_IDS = 'merged_registry_ids'


def names_all(names):
    """Every translation once, in a stable order, or None when there is none."""
    return sorted(set(value for value in (names or {}).values() if value)) or None


def latin_names(doc, country=None):
    """
    ``doc`` with its names in Latin letters as well, where they are written in
    another script (utils.romanize): its own under ``names['und-Latn']``, and
    so in ``names_all``, its ancestors' in ``ancestry_latin``. A Latin name a
    mapper gave, ``name:el-Latn``, stands. ``country``: ISO 3166-1 alpha-2,
    which says what language a Cyrillic name is in.
    """
    names = doc.get('names') or {}
    latin = romanize(doc.get('name'), country)
    if latin and not any(key.endswith('-Latn') for key in names):
        names = dict(names, **{LATIN: latin})
        doc['names'] = names
        doc['names_all'] = names_all(names)
    ancestors = (romanize(name, country) for name in doc.get('ancestry_names') or [])
    doc['ancestry_latin'] = list(dict.fromkeys(name for name in ancestors if name)) or None
    return doc


def postal_names(names, known):
    """
    The settlements of ``names`` that ``known`` -- a location's own name and
    its ancestors' -- does not have, or None. A street in Buffalo whose houses
    say Buffalo has nothing to add; one in Cheektowaga whose houses say
    Buffalo has Buffalo. Compared folded, as typed: "Bialystok" is Białystok.
    """
    have = {fold(name) for name in known if name}
    found = [name for name in dict.fromkeys(names or []) if name and fold(name) not in have]
    return found or None


def place_names(entries):
    """The names of the places in an ancestry, or None when it has none."""
    return [e['name'] for e in entries if e.get('level') == 'place' and e.get('name')] or None


#: What is left between two words when a name is taken out of another.
_JOIN = r'[\s,/–-]*'


def without_own_name(name, own):
    """
    ``name`` without ``own`` where it is a part of it: "Menden-Holthausen"
    without Holthausen is Menden. A name that is ``own`` and nothing more, or
    does not have it, is left as it is.
    """
    if not own or not name:
        return name
    rest = re.sub(r'{join}(?<!\w){own}(?!\w){join}'.format(join=_JOIN, own=re.escape(own)), ' ', name,
                  flags=re.IGNORECASE).strip(' ,/–-')
    return rest or name


def flatten_ancestry(entries, own_name=None):
    """
    ``(entries, slugs, names)``: the entries, and what is searched of them.

    ``own_name``, for a district: the districts above it are searched
    without it. Mülheim's Holthausen lies in Menden-Holthausen, so its
    ancestry had Holthausen as much as its name did and, under
    Regierungsbezirk Düsseldorf, one field had every word of "Düsseldorf,
    Holthausen" -- the rare word scoring high where it is rare -- and it came
    before Düsseldorf's own Holthausen. "Menden Holthausen" still finds it,
    each word where it is. ``entries``, what the path shows, are kept whole.
    """
    slugs = [e['slug'] for e in entries if e.get('slug')]
    names = [without_own_name(e['name'], own_name) if e.get('level') == 'placesubarea' else e['name']
             for e in entries if e.get('name')]
    return entries, slugs, names


class LocationIndex:
    """
    One location type's index: its mapping, its alias, and how to build a
    document from a model instance.
    """

    def __init__(self, name, model, geometry_field, extra_properties):
        self.name = name
        self.model = model
        self.geometry_field = geometry_field
        self.properties = dict(BASE_PROPERTIES)
        self.properties.update(extra_properties)

    def alias(self, prefix):
        return '{}-{}'.format(prefix, self.name)

    def index_name(self, prefix, suffix, country=None):
        """
        The concrete index behind the alias.

        A country token keeps one country's index apart from another's, so
        both can sit under the same alias and be searched together while
        still being built, published and replaced on their own.
        """
        if country:
            return '{}-{}-{}-{}'.format(prefix, self.name, country, suffix)
        return '{}-{}-{}'.format(prefix, self.name, suffix)

    def body(self):
        return {'settings': SETTINGS, 'mappings': {'properties': self.properties}}

    def queryset(self):
        """
        Rows to index.

        Merged rows are duplicates that the import resolved, so they are left
        out of the index. They stay in the database.
        """
        queryset = self.model.objects.all()
        if hasattr(self.model.objects, 'not_merged'):
            queryset = self.model.objects.not_merged()
        return queryset.order_by('id')

    @staticmethod
    def _geojson(geometry):
        if geometry is None:
            return None
        if not isinstance(geometry, GEOSGeometry):  # pragma: no cover - defensive
            return None
        return json.loads(geometry.geojson)

    def _ancestry(self, obj):
        """
        Denormalised ancestry as ``[[name, slug], ...]`` per level, flattened
        into something OpenSearch can filter and search.
        """
        entries = []
        for level in getattr(self.model, 'denorm_fields', ()):
            for pair in getattr(obj, level, None) or []:
                if not pair:
                    continue
                name = pair[0] if len(pair) > 0 else ''
                slug = pair[1] if len(pair) > 1 else ''
                entries.append({'level': level, 'slug': slug, 'name': name})
        own_level = self.model.__name__.lower()
        return flatten_ancestry(clean_ancestry(entries, own_level, getattr(obj, 'slug', None)),
                                own_name=obj.name if own_level == 'placesubarea' else None)

    def merged_osm_ids(self, ids):
        """
        ``{id: {'merged_node_ids': [...], ...}}`` for the rows among ``ids``
        that others were merged into: one query for a batch of documents.
        """
        if not hasattr(self.model, 'merged_into'):
            return {}
        found = {}
        registered = hasattr(self.model, 'registry_id')
        fields = ['merged_into', 'node_osm_id', 'way_osm_id', 'relation_osm_id']
        rows = self.model.objects.filter(is_merged=True, merged_into__in=ids).values_list(
            *fields + (['registry_id'] if registered else []))
        for into, node, way, relation, *registry_id in rows:
            ids_ = found.setdefault(into, {key: [] for key in MERGED_OSM_IDS + (MERGED_REGISTRY_IDS,)})
            for key, value in zip(MERGED_OSM_IDS, (node, way, relation)):
                if value is not None:
                    ids_[key].append(value)
            if registry_id and registry_id[0]:
                ids_[MERGED_REGISTRY_IDS].append(registry_id[0])
        return {into: {key: sorted(set(values)) for key, values in ids_.items()
                       if values or key != MERGED_REGISTRY_IDS}
                for into, ids_ in found.items()}

    def place_populations(self, batch, known=None):
        """
        ``{slug: population}`` for the places the rows of ``batch`` are in:
        one query for a batch of documents, and none for the places already
        in ``known``, which is added to and returned -- a town's streets come
        thousands to a batch and one after another. Empty for a type that
        carries no ``place_population``.
        """
        known = {} if known is None else known
        if PLACE_POPULATION not in self.properties:
            return known
        slugs = {pair[1] for obj in batch for pair in (getattr(obj, 'place', None) or [])
                 if pair and len(pair) > 1 and pair[1]}
        missing = slugs - set(known)
        if missing:
            known.update(dict.fromkeys(missing))
            known.update(Place.objects.not_merged().filter(
                slug__in=missing, population__gt=0).values_list('slug', 'population'))
        return known

    def twin_fields(self, ids):
        """
        ``{id: fields}`` for the rows among ``ids`` that are, or have, a
        district's twin: one query for a batch of documents.
        """
        return twins_of(self.model.__name__.lower(), ids)

    def document(self, obj, merged=None, twin=None, populations=None, country=None, former=None):
        """
        Build the OpenSearch document for one model instance.

        ``merged``: what ``merged_osm_ids`` found for it; ``twin``: what
        ``twin_fields`` did; ``populations``: what ``place_populations`` did;
        ``country``: the ISO 3166-1 alpha-2 of the country being built, which
        says how its names read in Latin letters; ``former``: the slugs earlier
        packs gave it (search.former_slugs).
        """
        entries, slugs, names = self._ancestry(obj)
        doc = {
            'id': obj.id,
            'type': self.name,
            'name': obj.name,
            'names': obj.names or None,
            'names_all': names_all(obj.names),
            'slug': obj.slug,
            'former_slugs': former or None,
            'center': (
                {'lon': obj.center[0], 'lat': obj.center[1]} if obj.center else None
            ),
            'bbox': list(obj.bbox or []),
            'osm': dict({
                'node_id': getattr(obj, 'node_osm_id', None),
                'way_id': getattr(obj, 'way_osm_id', None),
                'relation_id': getattr(obj, 'relation_osm_id', None),
            }, **(merged or {})),
            'admin_level': getattr(obj, 'admin_level', None),
            'ancestry': entries,
            'ancestry_slugs': slugs,
            'ancestry_names': names,
            'place_names': place_names(entries),
            # An address has no geometry field: its position is `center`, and
            # that is all there is of it.
            'geometry': self._geojson(
                getattr(obj, self.geometry_field, None) if self.geometry_field else None
            ),
        }
        if 'area' in self.properties:
            doc['area'] = obj.area
            doc['population'] = obj.population
            doc['seat'] = (
                {'lon': obj.seat[0], 'lat': obj.seat[1]} if obj.seat else None
            )
            doc['seat_name'] = obj.seat_name or None
            twin = twin or {}
            if TWIN_OF in self.properties:
                doc[TWIN_OF] = twin.get(TWIN_OF)
            if twin.get('population') and not obj.population:
                # the district answers for its twin, and ranks by its people
                doc['population'] = twin['population']
        if 'length' in self.properties:
            doc['length'] = obj.length
        if POSTAL_NAMES in self.properties:
            given = obj.postal_names if hasattr(obj, 'postal_names') else [obj.settlement_name]
            doc[POSTAL_NAMES] = postal_names(given, [obj.name] + (names or []))
        if POSTCODES in self.properties:
            doc[POSTCODES] = list(getattr(obj, POSTCODES, None) or []) or None
        if PLACE_POPULATION in self.properties:
            # the largest, where a place lies within another
            found = [(populations or {}).get(pair[1]) for pair in (getattr(obj, 'place', None) or [])
                     if pair and len(pair) > 1]
            doc[PLACE_POPULATION] = max([p for p in found if p], default=None)
        if 'house_number' in self.properties:
            doc['house_number'] = obj.house_number
            doc['house_number_sort'] = obj.house_number_sort
            doc['street_name'] = obj.street_name or None
            doc['settlement_name'] = obj.settlement_name or None
            doc['postcode'] = obj.postcode or None
            doc['registry'] = (getattr(obj, 'registry_id', '') or '').partition(':')[0] or None
            doc['registry_id'] = getattr(obj, 'registry_id', '') or None
            # told apart from others that had it: see utils.shared_slugs
            derived = obj.slugify[:255]
            doc[SHARED_SLUG] = derived if obj.slug != derived else None
        return latin_names(doc, country)


INDEXES = {
    index.name: index
    for index in [
        LocationIndex('countries', Country, 'border', BORDER_PROPERTIES),
        LocationIndex('country-subareas', CountrySubarea, 'border', BORDER_PROPERTIES),
        LocationIndex('places', Place, 'border', PLACE_PROPERTIES),
        LocationIndex('place-subareas', PlaceSubarea, 'border', SUBAREA_PROPERTIES),
        LocationIndex('streets', Street, 'lines', MULTILINE_PROPERTIES),
        # No geometry field: `center` is on every document already, and an
        # address has nothing else worth indexing.
        LocationIndex('addresses', Address, None, ADDRESS_PROPERTIES),
    ]
}
