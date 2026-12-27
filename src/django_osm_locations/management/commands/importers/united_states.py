"""
The United States, a state at a time.

The country's extract is 12.2GB, two and a half times France's, which only
just went through on a 30GB machine. Geofabrik also cuts it into its 50
states, the District of Columbia, Puerto Rico and the US Virgin Islands, the
largest of them California at 1.3GB. So each of those is imported, packed and
loaded on its own, and together they are one country: every row's country is
the United States, and loading all 53 packs searches as one.

* A state's importer is named ``us-<extract>`` on the command line --
  ``us-california``, ``us-georgia``, which keeps the state apart from the
  country of Georgia -- and ``united-states`` names all of them.
* Its indexes and its pack carry ``us-<postal code>``: ``locations-streets-
  us-ca-...``, ``us-ca-2026-10-18``. A rebuild of one state replaces only that
  state under the alias.
* Its border filter is the state's own relation, found by its ISO 3166-2
  code: an extract reaches into its neighbours, and the country's border is
  not whole in any one of them.

Read from the extracts of Wyoming and Michigan: states at level 4 and
counties at 6 are divisions. Places are at 7 to 9 -- incorporated cities and
towns at 8, Michigan's townships at 8 with villages inside them at 9, Detroit
at 7 -- and an address takes the smallest one containing it. Most of the
country's unincorporated towns have no administrative boundary at all; the
Census Bureau's designated places are drawn as boundary=census and taken as
places too, so that Arlington, Virginia is somewhere. Neighbourhoods are at 10
and 11.

Not every designated place says ``place``: see _is_census_designated_place.
"""
import functools
import gzip
import math
from collections import defaultdict
from pathlib import Path

from django.contrib.gis.geos import Point

from ....utils.same_place import fold
from .. import Place
from .base import BaseImporter, CoordinateView
from .nordic import PLACE_NODE_TYPES, AdminLevelImporter

#: Geofabrik's name for each part, and its ISO 3166-2 code.
STATES = {
    'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR',
    'california': 'CA', 'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE',
    'district-of-columbia': 'DC', 'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI',
    'idaho': 'ID', 'illinois': 'IL', 'indiana': 'IN', 'iowa': 'IA', 'kansas': 'KS',
    'kentucky': 'KY', 'louisiana': 'LA', 'maine': 'ME', 'maryland': 'MD',
    'massachusetts': 'MA', 'michigan': 'MI', 'minnesota': 'MN', 'mississippi': 'MS',
    'missouri': 'MO', 'montana': 'MT', 'nebraska': 'NE', 'nevada': 'NV',
    'new-hampshire': 'NH', 'new-jersey': 'NJ', 'new-mexico': 'NM', 'new-york': 'NY',
    'north-carolina': 'NC', 'north-dakota': 'ND', 'ohio': 'OH', 'oklahoma': 'OK',
    'oregon': 'OR', 'pennsylvania': 'PA', 'puerto-rico': 'PR', 'rhode-island': 'RI',
    'south-carolina': 'SC', 'south-dakota': 'SD', 'tennessee': 'TN', 'texas': 'TX',
    'us-virgin-islands': 'VI', 'utah': 'UT', 'vermont': 'VT', 'virginia': 'VA',
    'washington': 'WA', 'west-virginia': 'WV', 'wisconsin': 'WI', 'wyoming': 'WY',
}

GROUP = 'united-states'

#: Census-designated places: a town with no government of its own, so no
#: administrative boundary, but a name and an outline everyone uses.
CENSUS = 'census'

#: What a designated place's border_type is, where it has one. Not
#: census_county_division, a share of a county as big as one, nor
#: tribal_census_tract.
CDP_BORDER_TYPES = frozenset({'census_designated_place', 'hamlet;CDP'})

#: What a designated place's name may end with that a town's point does
#: not: a CDP, and Puerto Rico's two kinds of them, folded.
CENSUS_SUFFIXES = (('cdp',), ('comunidad',), ('zona', 'urbana'))

#: How the Census Bureau writes a name and OSM may not, or the other way
#: round: the Hawaiian ʻokina and apostrophes left out (Ewa Beach, St.
#: Marys), Saint, Mount and Fort shortened.
APOSTROPHES = str.maketrans('', '', "'\u2018\u2019\u02bb\u02bc`")
ABBREVIATIONS = {'st': 'saint', 'ste': 'sainte', 'mt': 'mount', 'ft': 'fort'}

#: The Census Bureau's own list of its designated places: written by
#: scripts/us_census_places.py from its Gazetteer, a work of the US
#: government in the public domain.
CENSUS_PLACES = Path(__file__).resolve().parents[3] / 'data' / 'us_census_places.tsv.gz'

#: How much larger than the Census has it an outline in OSM may be and be
#: that CDP: drawn in 2008, redrawn since. A county division named as the
#: CDP in it is the larger area around it.
CENSUS_AREA_TIMES = 3
CENSUS_AREA_SLACK_KM2 = 5

KM_PER_DEGREE = 111.32


def census_name(name):
    """
    A designated place's name, or a town's, as both are matched: folded,
    without " CDP" after it, the ʻokina and apostrophes left out, St. as
    Saint. ʻEwa Beach is the Census Bureau's Ewa Beach, Saint Georges its St.
    Georges, Kāneʻohe its Kaneohe.
    """
    words = fold((name or '').translate(APOSTROPHES)).split()
    for suffix in CENSUS_SUFFIXES:
        if len(words) > len(suffix) and tuple(words[-len(suffix):]) == suffix:
            words = words[:-len(suffix)]
            break
    return ' '.join(ABBREVIATIONS.get(word, word) for word in words)


@functools.lru_cache(maxsize=1)
def census_places():
    """The designated places on the Census Bureau's list, by census_name: ``[(Point, km2)]``."""
    places = defaultdict(list)
    with gzip.open(CENSUS_PLACES, 'rt', encoding='utf-8') as rows:
        for row in rows:
            if row.startswith(('#', 'state\t')):
                continue
            _state, name, lat, lon, km2 = row.rstrip('\n').split('\t')
            places[census_name(name)].append((Point(float(lon), float(lat)), float(km2)))
    return dict(places)

#: A census area tagged as a district is one: see BaseImporter._is_district.
#: Not neighbourhood, which no import takes as an area: a CDP so tagged is a
#: CDP.
DISTRICT_PLACES = BaseImporter.DISTRICT_PLACES


class UnitedStatesImporter(AdminLevelImporter):
    """One state's part of the United States; see the module for the whole."""

    geofabrik_path = 'north-america/us/'
    group = GROUP
    country_name = 'United States'
    country_slug = 'united-states'
    iso2, iso3, un = 'US', 'USA', 840
    # counties: towns and cities leave most of the land unincorporated
    coverage_municipalities = (('countrysubarea', (6,)),)
    #: set per state
    state_code = None

    countrysubarea_levels = ('4', '6')
    place_levels = ('7', '8', '9')
    placesubarea_levels = ('10', '11')

    #: the state relation is found by its ISO 3166-2 code, which the parse
    #: would otherwise drop
    whitelist_tags = AdminLevelImporter.whitelist_tags + ['ISO3166-2', 'border_type']
    #: a designated place drawn as a way may say only boundary=census
    way_keys_of_interest = AdminLevelImporter.way_keys_of_interest + ('boundary',)

    #: The extract the state borders are taken from, whole: a state's own
    #: extract lacks the ways on its state line (Wyoming: 230 of 299), and
    #: the counties along it share them.
    borders_from = 'north-america/us'
    #: The country's extract stops 150 m short of Alaska's border on the
    #: Arctic coast at the Yukon line: one way, and the mainland's ring open
    #: without it.
    borders_fill_from = ('north-america/canada/yukon',)

    @staticmethod
    def is_border_relation(tags):
        """
        What borders_from is read for: the states, and the counties, since a
        county on the state line can lack a way of its own the state's
        relation does not have -- Goshen and Niobrara in Wyoming.
        """
        if tags.get('boundary') != 'administrative':
            return False
        if tags.get('admin_level') == '4':
            return (tags.get('ISO3166-2') or '').startswith('US-')
        return tags.get('admin_level') == '6'

    @classmethod
    def index_token_for(cls):
        return 'us-{}'.format(cls.state_code.lower())

    def _is_country_boundary(self, tags):
        """The state's own relation, not the country's: no state holds that whole."""
        return (
            tags.get('admin_level') == '4'
            and (tags.get('ISO3166-2') or '').upper() == 'US-{}'.format(self.state_code)
        )

    @classmethod
    def _is_relation_place(cls, osm_id, tags, members):
        if tags.get('boundary') == CENSUS and 'place' in tags:
            # a designated place, place=locality; not a census county
            # division, which is a share of a county and as big as one
            return 'name' in tags and tags.get('border_type') != 'census_county_division'
        return (super()._is_relation_place(osm_id, tags, members)
                or cls._is_relation_census_designated_place(tags))

    @classmethod
    def _is_way_place(cls, osm_id, tags, refs):
        return (super()._is_way_place(osm_id, tags, refs)
                or (len(refs) > 2 and cls._is_way_closed(refs) and cls._is_way_census_designated_place(tags)))

    @classmethod
    def _is_census_designated_place(cls, tags):
        """
        What may be a census-designated place that is not tagged as the ones
        always taken, ``boundary=census`` with ``place``: _keeps_place takes
        only those on the Census Bureau's list.

        Of the country's 5,330 boundary=census relations, 1,139 say place;
        the rest were in no pack, and of the towns GeoNames has and the packs
        did not, 219 of 740 were such places, 1.3 million people:
        Florence-Graham (63,000), Marlboro NJ, Kendall West, Security-Widefield
        (the GeoNames review, 2026-12-26). They are drawn:

        * as ``boundary=census``, with a border_type of a designated place
          or none -- not a county division or a tribal tract. Hawaii's
          districts, Hamakua or South Kona, a sixth of the island each, are
          boundary=census with no border_type too: the list leaves them out;
        * as ``boundary=statistical``, with a border_type of a designated
          place (Maryland's, Connecticut's);
        * by the TIGER import of 2008, as ``boundary=administrative`` with no
          admin_level, ``place=locality`` or such a border_type.

        With a name. Not one tagged as a district (suburb, quarter), which is
        imported as one. An administrative one with an admin_level is what its
        level makes it: a place at 8, a neighbourhood at 10.
        """
        if not tags.get('name'):
            return False
        if tags.get('place') in DISTRICT_PLACES:
            return False
        boundary, border_type = tags.get('boundary'), tags.get('border_type')
        if boundary == CENSUS:
            return border_type is None or border_type in CDP_BORDER_TYPES
        if boundary == 'statistical':
            return border_type in CDP_BORDER_TYPES
        if boundary == 'administrative' and 'admin_level' not in tags:
            return border_type in CDP_BORDER_TYPES or tags.get('place') == 'locality'
        return False

    @classmethod
    def _is_relation_census_designated_place(cls, tags):
        return (cls._is_census_designated_place(tags)
                and tags.get('type') in BaseImporter.AREA_RELATION_TYPES
                and not (tags.get('boundary') == CENSUS and 'place' in tags))

    @classmethod
    def _is_way_census_designated_place(cls, tags):
        # a way with a town's place tag is a place whatever its boundary
        return cls._is_census_designated_place(tags) and tags.get('place') not in PLACE_NODE_TYPES

    def _keeps_place(self, kind, osm_id, tags, border):
        """
        A designated place only where the Census Bureau's list has a CDP of
        its name, its point in or by the outline, and the outline not more
        than three times its area -- the user's choice of 2026-12-27, as the
        tags alone took Hawaii's districts, a county division with a GNIS
        id, an outline the TIGER import drew in 2008 of a CDP a city has
        since taken in. Florence-Graham is on the list, Hamakua is not.

        What is left out here and is in the database from an earlier run --
        an update, by locations_update -- is flagged merged with the nodes:
        nothing is deleted, and the town of its name is the place. What is
        taken again is unflagged there (_flag_designated_places).

        And only where OSM has no town of its name there: the
        user's choice of 2026-12-26. Claymont, Delaware is a town's point
        inside the Claymont CDP, and stays the place it was; the CDP is
        left out. A town is what the import takes as a place in the state,
        but a designated place: a point inside the outline or within
        SAME_SPOT of it, as in _merge_places; or an outline -- a town's way,
        an incorporated place's boundary, a census one with a place tag --
        whose inner point is in or by it, or which holds the CDP's. Of the
        same name written any way; a town of another name -- Oxon Hill in
        Oxon Hill-Glassmanor -- does not count.

        And one CDP drawn twice -- the TIGER way of 2008 and a relation, under
        one spelling or two ("Kukuihaele CDP" and "Kukuihaele", a dash and a
        hyphen) -- is taken once: the relation over the way, the first over
        a later one. _merge_places would fold only the same name written the
        same, and only a centre within SAME_SPOT of the other's border.
        """
        if not self._is_designated(kind, tags):
            return True
        kept = self._is_designated_place_kept(kind, osm_id, tags, border)
        if not hasattr(self, '_left_out'):
            self._left_out = {'relation': set(), 'way': set()}
            self._kept = {'relation': set(), 'way': set()}
        (self._kept if kept else self._left_out)[kind].add(osm_id)
        return kept

    def _is_designated_place_kept(self, kind, osm_id, tags, border):
        name = self._town_name(tags.get('name'))
        if not self._on_the_census_list(name, border):
            return False
        inner = border.point_on_surface
        for kind_, geometry in self._towns().get(name, ()):
            if kind_ == 'point':
                if border.distance(geometry) <= self.SAME_SPOT:
                    return False
            elif self._overlap(border, inner, geometry):
                return False
        first = (kind != 'relation', osm_id)
        for key, geometry in self._drawn_twice().get(name, ()):
            if key < first and self._overlap(border, inner, geometry):
                return False
        return True

    def _census_places(self):
        return census_places()

    def _import_nodes(self):
        super()._import_nodes()
        self._flag_designated_places()

    def _flag_designated_places(self):
        """
        The designated places left out this run that an earlier one wrote
        are flagged merged, so the town of their name is the place and
        _merge_places does not fold its point into them. In the import, not
        at the merge: ``--import-only`` and a later ``--merge-only`` are two
        importers, and the second has parsed nothing. And with the nodes,
        not after the addresses: an import that dies in the address pass,
        then merged, has the town's point already.

        And those taken this run that this flagged before are unflagged --
        the outline redrawn to its size, the town's point gone -- unless a
        place of their name is at the spot still: an update deletes nothing,
        so the town's row stays when OSM deletes its point. Only those
        flagged into nothing, as here; one _merge_places folded into a town
        of its name has a row it went into, and stays.
        """
        # by OSM id alone, as the import writes them: a CDP lies in one state
        for kind, osm_ids in getattr(self, '_kept', {}).items():
            if osm_ids:
                for row in Place.objects.filter(is_merged=True, merged_into=None, **{kind + '_osm_id__in': osm_ids}):
                    if not self._has_a_place_of_its_name(row):
                        row.mark_as_not_merged()
        for kind, osm_ids in getattr(self, '_left_out', {}).items():
            if osm_ids:
                Place.objects.filter(is_merged=False, **{kind + '_osm_id__in': osm_ids}).mark_as_merged()

    def _has_a_place_of_its_name(self, row):
        name = self._town_name(row.name)
        near = Place.objects.not_merged().exclude(pk=row.pk).filter(
            center__dwithin=(row.border or row.center, self.SAME_SPOT))
        return any(self._town_name(other) == name for other in near.values_list('name', flat=True))

    def _on_the_census_list(self, name, border):
        km2 = border.area * KM_PER_DEGREE ** 2 * math.cos(math.radians(border.centroid.y))
        return any(border.distance(point) <= self.SAME_SPOT
                   and km2 <= CENSUS_AREA_TIMES * census_km2 + CENSUS_AREA_SLACK_KM2
                   for point, census_km2 in self._census_places().get(name, ()))

    def _overlap(self, border, inner, other):
        return border.distance(other.point_on_surface) <= self.SAME_SPOT or other.intersects(inner)

    def _is_designated(self, kind, tags):
        return (self._is_relation_census_designated_place(tags) if kind == 'relation'
                else self._is_way_census_designated_place(tags))

    def _center_is_this_place(self, tags, center_node_tags):
        """
        A designated place's label is the place only under its own name.
        Oxon Hill, the town, is the label of Oxon Hill-Glassmanor: taken for
        the CDP, as same_place would, it was no place of its own.
        """
        if not self._is_relation_census_designated_place(tags):
            return super()._center_is_this_place(tags, center_node_tags)
        node_name = center_node_tags.get('name')
        return not node_name or self._town_name(node_name) == self._town_name(tags.get('name'))

    @staticmethod
    def _town_name(name):
        return census_name(name)

    def _towns(self):
        """
        The state's towns, by name, as ``('point', Point)`` or ``('outline',
        MultiPolygon)``: what the import takes as places, but designated ones.
        Only of the names a designated place has, as outlines are built
        from their members.

        A town drawn as a relation is its outline, and its label too if it
        lies inside: the place's centre, which _merge_places looks at. And
        its label, if of its name, is no town of its own: never imported.
        Marlboro, the label of Marlboro Township, NJ, is the township's; the
        Marlboro CDP in it is the only Marlboro there is. Not if the
        township is not imported: its members missing, its ring open.
        """
        if getattr(self, '_towns_by_name', None) is not None:
            return self._towns_by_name
        towns = defaultdict(list)
        wanted = {self._town_name(tags.get('name')) for tags, _ in self.relations.values()
                  if self._is_relation_census_designated_place(tags)}
        wanted |= {self._town_name(tags.get('name')) for tags, _ in self.ways.values()
                   if self._is_way_census_designated_place(tags)}
        absorbed = set()
        for osm_id, (tags, members) in self.relations.items():
            if self._is_relation_census_designated_place(tags) or not self._is_relation_place(osm_id, tags, members):
                continue
            name = self._town_name(tags.get('name'))
            center = self._get_center_node_id_from_members(members)
            center = center if center in self.nodes else None
            if name not in wanted and (
                    center is None or self._town_name(self.nodes[center][0].get('name')) not in wanted):
                continue
            if not self._are_all_members_cached(members):
                continue
            border = self._get_border_from_members(members)
            if not border or not self._within_country(border):
                continue
            if center is not None and self._center_is_this_place(tags, self.nodes[center][0]):
                absorbed.add(center)
            if name in wanted:
                towns[name].append(('outline', border))
                if center is not None and border.contains(Point(self.nodes[center][1])):
                    towns[name].append(('point', Point(self.nodes[center][1])))
        for osm_id, (tags, coords) in self.nodes.items():
            name = self._town_name(tags.get('name')) if tags else None
            if name in wanted and osm_id not in absorbed and self._is_node_place(osm_id, tags, coords):
                point = Point(coords)
                if self._within_country(point):
                    towns[name].append(('point', point))
        for osm_id, (tags, coords) in self.ways.items():
            name = self._town_name(tags.get('name'))
            coords = CoordinateView(coords)
            if name in wanted and super(UnitedStatesImporter, self)._is_way_place(osm_id, tags, coords):
                self._add_outline(towns, name, self._get_multipolygon_from_multiline(
                    self._get_multiline_from_coords(coords)))
        self._towns_by_name = towns
        return towns

    def _add_outline(self, towns, name, border):
        if border and self._within_country(border):
            towns[name].append(('outline', border))

    def _drawn_twice(self):
        """
        The designated places of a name drawn more than once, by name:
        ``((is a way, osm id), border)``.
        """
        if getattr(self, '_drawn_twice_by_name', None) is not None:
            return self._drawn_twice_by_name
        found = defaultdict(list)
        for osm_id, (tags, members) in self.relations.items():
            if self._is_relation_census_designated_place(tags):
                found[self._town_name(tags.get('name'))].append(('relation', osm_id, tags, members))
        for osm_id, (tags, coords) in self.ways.items():
            if self._is_way_census_designated_place(tags):
                found[self._town_name(tags.get('name'))].append(('way', osm_id, tags, coords))
        # only those that may be taken: one left out for the list or the
        # state takes no other with it
        drawn = defaultdict(list)
        for name, places in found.items():
            if len(places) < 2:
                continue
            for kind, osm_id, tags, geometry in places:
                if kind == 'relation':
                    border = (self._get_border_from_members(geometry)
                              if self._are_all_members_cached(geometry) else None)
                else:
                    border = self._get_multipolygon_from_multiline(
                        self._get_multiline_from_coords(CoordinateView(geometry)))
                if border and self._within_country(border) and self._on_the_census_list(name, border):
                    drawn[name].append(((kind != 'relation', osm_id), border))
        self._drawn_twice_by_name = drawn
        return drawn

#: What a state measures otherwise than by its counties. The District of
#: Columbia has none: it is one municipality, Washington, the District itself
#: at 4. By counties, us-dc-2026-12-11 had 0.00% of its land in one.
STATE_TIERS = {
    'DC': {'coverage_municipalities': (('countrysubarea', (4,)),)},
}


def _state(extract, code):
    return type(
        'UnitedStates{}Importer'.format(code),
        (UnitedStatesImporter,),
        dict({
            '__module__': __name__,
            '__doc__': 'The United States: {} ({}).'.format(extract.replace('-', ' ').title(), code),
            'geofabrik_name': extract,
            'name': 'us-{}'.format(extract),
            'state_code': code,
        }, **STATE_TIERS.get(code, {})),
    )


for _extract, _code in STATES.items():
    _cls = _state(_extract, _code)
    globals()[_cls.__name__] = _cls
del _extract, _code, _cls
