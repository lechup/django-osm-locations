from .nordic import AdminLevelImporter


class BelarusImporter(AdminLevelImporter):
    """
    Belarus.

    Read from the extract: six voblasci and Minsk at level 4, 118 raiony and
    the ten cities under a voblasc' directly -- Homiel, Mahilioŭ, Brest -- at
    6, and at 8 the sel'savety -- rural councils, territory rather than
    settlements -- alongside the councils of small towns. The settlements
    themselves, 22,341 of them, are at 10. Minsk's raiony and the cities' are
    at 9.

    The extract reaches into Poland, Lithuania, Latvia, Russia and Ukraine, which the country boundary filter
    excludes.
    """

    geofabrik_name = 'belarus'
    country_name = 'Беларусь'
    country_slug = 'belarus'
    iso2, iso3, un = 'BY', 'BLR', 112

    countrysubarea_levels = ('4', '6', '8')
    place_levels = ('10',)
    placesubarea_levels = ('9',)

    #: Minsk at 4 and the ten cities at 6 have no boundary at 10, only a
    #: place node: as divisions, their streets and houses took the nearest
    #: node as their place, and at a city's edge that is a village's.
    #: Mahilioŭ's вуліца Бялыніцкага-Бірулі 10 was put in Haradščyna, 199
    #: people, of the raion around the city, in by-2026-12-11. Minsk and nine
    #: of the cities carry place=city, Žodzina place=town.
    city_division_levels = ('4', '6')
    coverage_regions = (('countrysubarea', (4,)), ('place', (4,)))
    coverage_municipalities = (('countrysubarea', (8,)), ('place', (4, 6)))

    @classmethod
    def _is_city_division(cls, tags):
        return cls._is_admin(tags, cls.city_division_levels) and tags.get('place') in ('city', 'town')
