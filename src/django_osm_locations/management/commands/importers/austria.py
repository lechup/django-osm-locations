from ....registries.bev import Bev
from .nordic import AdminLevelImporter


class AustriaImporter(AdminLevelImporter):
    """
    Austria.

    Read from the extract: the Länder at level 4, Bezirke at 6 and Gemeinden at
    8, with the districts of the larger cities -- Graz's Innere Stadt, Geidorf,
    Liebenau -- at 9.

    Level 10 is left out although it is the largest tier by far: 5,196
    relations, nearly all Katastralgemeinden, the cadastral units of the land
    register. They are real boundaries and nobody searches for one. Level 7 is
    the handful of Politische Expositur, branch offices of a Bezirk.

    The extract reaches into all eight neighbours, which the country boundary
    filter excludes.

    The houses OSM has not come from BEV's address register (registries.bev).
    """

    geofabrik_name = 'austria'
    country_name = 'Österreich'
    country_slug = 'osterreich'
    iso2, iso3, un = 'AT', 'AUT', 40

    countrysubarea_levels = ('4', '6')
    place_levels = ('8',)
    placesubarea_levels = ('9',)

    #: Wien is a Land at 4 and the fourteen Statutarstädte -- Graz, Linz,
    #: Salzburg -- Bezirke at 6, each a Gemeinde as well, with no boundary at
    #: 8: their 1,552 km2 were in no Gemeinde, and their streets in no place.
    #: They carry no place=city but a Gemeinde's five-digit ref:at:gkz (Wien
    #: 90001, Graz 60101), where a Land's has one digit and a Bezirk's three.
    city_division_levels = ('4', '6')
    whitelist_tags = AdminLevelImporter.whitelist_tags + ['ref:at:gkz']
    coverage_regions = (('countrysubarea', (4,)), ('place', (4,)))
    coverage_municipalities = (('place', (4, 6, 8)),)
    registries = (Bev,)

    @classmethod
    def _is_city_division(cls, tags):
        code = tags.get('ref:at:gkz') or ''
        return cls._is_admin(tags, cls.city_division_levels) and len(code) == 5 and code.isdigit()
