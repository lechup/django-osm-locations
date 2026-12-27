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
import re
from collections import defaultdict

from django.contrib.gis.geos import Point

from ....utils.same_place import fold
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

#: What a designated place's name may end with that a town's point does not.
CDP_SUFFIX = ' CDP'

#: What the TIGER import of 2008 wrote as the source of a census place, not
#: of a county subdivision.
TIGER_PLACES = 'Place Shapefiles'

#: How a census area that is not a place is named, where its name says so: a
#: county division, a census area or subarea, an unorganized territory.
NOT_A_PLACE = re.compile(
    r'\b(?:CCD|Census County Division|Census Subarea|Census Area|Unorganized Territory)$', re.IGNORECASE)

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
    whitelist_tags = AdminLevelImporter.whitelist_tags + ['ISO3166-2', 'border_type',
                                                          # what says a census area is a place
                                                          'gnis:feature_id', 'source']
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
        A census-designated place that is not tagged as the ones always
        taken, ``boundary=census`` with ``place``.

        Of the country's 5,330 boundary=census relations, 1,139 say place;
        the rest were in no pack, and of the towns GeoNames has and the packs
        did not, 219 of 740 were such places, 1.3 million people:
        Florence-Graham (63,000), Marlboro NJ, Kendall West, Security-Widefield
        (the GeoNames review, 2026-12-26). They are drawn:

        * as ``boundary=census``, with a border_type of a designated place;
          or with none, and a GNIS id or the TIGER import's places as its
          source. Not a county division or a tribal tract: Hawaii's
          districts, Hamakua or South Kona, a sixth of the island each, are
          boundary=census with no border_type and neither, and were places;
        * as ``boundary=statistical``, with a border_type of a designated
          place (Maryland's, Connecticut's);
        * by the TIGER import of 2008, as ``boundary=administrative`` with no
          admin_level, ``place=locality`` or such a border_type.

        With a name that is not a county division's or the like. Not one
        tagged as a district (suburb, quarter), which is imported as one. An administrative one with an admin_level is what its
        level makes it: a place at 8, a neighbourhood at 10.
        """
        if not tags.get('name') or NOT_A_PLACE.search(tags['name']):
            return False
        if tags.get('place') in DISTRICT_PLACES:
            return False
        boundary, border_type = tags.get('boundary'), tags.get('border_type')
        if boundary == CENSUS:
            if border_type is None:
                return 'gnis:feature_id' in tags or TIGER_PLACES in (tags.get('source') or '')
            return border_type in CDP_BORDER_TYPES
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
        A designated place only where OSM has no town of its name there: the
        user's choice of 2026-12-26. Claymont, Delaware is a town's point
        inside the Claymont CDP, and stays the place it was; the CDP is
        left out. A town is what the import takes as a place in the state,
        but a designated place: a point inside the outline or within
        SAME_SPOT of it, as in _merge_places; or an outline -- a town's way,
        an incorporated place's boundary, a census one with a place tag --
        whose inner point is in or by it, or which holds the CDP's. Of the
        same name written any way; a town of another name -- Oxon Hill in
        Oxon Hill-Glassmanor -- does not count.

        And one CDP drawn twice under two spellings -- "Kukuihaele CDP" and
        "Kukuihaele", a dash and a hyphen -- is taken once: _merge_places
        folds only the same name written the same. A relation is taken over
        a way, the first over a later one.
        """
        if not self._is_designated(kind, tags):
            return True
        name = self._town_name(tags.get('name'))
        inner = border.point_on_surface
        for kind_, geometry in self._towns().get(name, ()):
            if kind_ == 'point':
                if border.distance(geometry) <= self.SAME_SPOT:
                    return False
            elif self._overlap(border, inner, geometry):
                return False
        first = (kind != 'relation', osm_id)
        for key, spelling, geometry in self._spellings().get(name, ()):
            if key < first and spelling != tags.get('name') and self._overlap(border, inner, geometry):
                return False
        return True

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
        name = name or ''
        if name.endswith(CDP_SUFFIX):
            name = name[:-len(CDP_SUFFIX)]
        return fold(name)

    def _towns(self):
        """
        The state's towns, by name, as ``('point', Point)`` or ``('outline',
        MultiPolygon)``: what the import takes as places, but designated ones.
        Outlines only of the names a designated place has, as they are built
        from their members.
        """
        if getattr(self, '_towns_by_name', None) is not None:
            return self._towns_by_name
        towns = defaultdict(list)
        absorbed = self._absorbed_node_ids()
        for osm_id, (tags, coords) in self.nodes.items():
            if tags and osm_id not in absorbed and self._is_node_place(osm_id, tags, coords):
                point = Point(coords)
                if self._within_country(point):
                    towns[self._town_name(tags.get('name'))].append(('point', point))
        wanted = {self._town_name(tags.get('name')) for tags, _ in self.relations.values()
                  if self._is_relation_census_designated_place(tags)}
        wanted |= {self._town_name(tags.get('name')) for tags, _ in self.ways.values()
                   if self._is_way_census_designated_place(tags)}
        for osm_id, (tags, members) in self.relations.items():
            name = self._town_name(tags.get('name'))
            if (name in wanted and not self._is_relation_census_designated_place(tags)
                    and self._is_relation_place(osm_id, tags, members) and self._are_all_members_cached(members)):
                self._add_outline(towns, name, self._get_border_from_members(members))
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

    def _absorbed_node_ids(self):
        """
        The town points a place relation takes for itself, as its label or
        admin_centre: never imported, so no town of their own. Marlboro, the
        label of Marlboro Township, NJ, is the township's; the Marlboro CDP
        in it is the only Marlboro there is.
        """
        absorbed = set()
        for osm_id, (tags, members) in self.relations.items():
            if self._is_designated('relation', tags) or not self._is_relation_place(osm_id, tags, members):
                continue
            center = self._get_center_node_id_from_members(members)
            if center is not None and center in self.nodes \
                    and self._center_is_this_place(tags, self.nodes[center][0]):
                absorbed.add(center)
        return absorbed

    def _spellings(self):
        """
        The designated places of a name spelt more than one way, by name:
        ``((is a way, osm id), name as written, border)``.
        """
        if getattr(self, '_spellings_by_name', None) is not None:
            return self._spellings_by_name
        found = defaultdict(list)
        for osm_id, (tags, members) in self.relations.items():
            if self._is_relation_census_designated_place(tags):
                found[self._town_name(tags.get('name'))].append(('relation', osm_id, tags, members))
        for osm_id, (tags, coords) in self.ways.items():
            if self._is_way_census_designated_place(tags):
                found[self._town_name(tags.get('name'))].append(('way', osm_id, tags, coords))
        spellings = defaultdict(list)
        for name, places in found.items():
            if len({tags.get('name') for _, _, tags, _ in places}) < 2:
                continue
            for kind, osm_id, tags, geometry in places:
                if kind == 'relation':
                    border = (self._get_border_from_members(geometry)
                              if self._are_all_members_cached(geometry) else None)
                else:
                    border = self._get_multipolygon_from_multiline(
                        self._get_multiline_from_coords(CoordinateView(geometry)))
                if border:
                    spellings[name].append(((kind != 'relation', osm_id), tags.get('name'), border))
        self._spellings_by_name = spellings
        return spellings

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
