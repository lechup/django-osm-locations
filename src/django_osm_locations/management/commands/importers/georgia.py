from .nordic import AdminLevelImporter


class GeorgiaImporter(AdminLevelImporter):
    """
    Georgia.

    The whole country as OSM's border for Georgia draws it. Abkhazia and South
    Ossetia are drawn at level 3 and kept as divisions, as Transnistria is in
    Moldova.

    Read from the extract: twelve regions and autonomous republics at level 4
    and 77 municipalities at 6, then 69 towns and cities at 8. Villages are
    place nodes. The districts of Tbilisi and Batumi -- Saburtalo,
    Mtatsminda, Old Batumi -- are at 10.
    """

    geofabrik_name = 'georgia'
    country_name = 'საქართველო'
    country_slug = 'sakartvelo'
    iso2, iso3, un = 'GE', 'GEO', 268
    # Abkhazia and South Ossetia at 3, the rest at 4: South Ossetia is under
    # no region at 4, and level 3 alone covered 18.09% of ge-2026-12-10
    coverage_regions = (('countrysubarea', (3, 4)),)
    # the municipalities, as divisions; the towns at 8 covered 4.39%
    coverage_municipalities = (('countrysubarea', (6,)),)
    # Tbilisi, a region at 4 and a municipality of its own: no municipality
    # is mapped under it, and its 504.7 km2 held the municipalities at 99.27%
    coverage_outside = (1996871,)

    countrysubarea_levels = ('3', '4', '6')
    place_levels = ('8',)
    placesubarea_levels = ('10',)
