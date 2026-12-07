from .nordic import AdminLevelImporter


class BosniaHerzegovinaImporter(AdminLevelImporter):
    """
    Bosnia and Herzegovina.

    Read from the extract: the Federation, Republika Srpska and Brčko
    District at level 4, the Federation's ten cantons at 5, the cities at 6
    and the municipalities at 7 -- all divisions. The settlements, 3,604
    naselja, are at 9. Mjesne zajednice, local communities, are at 8, 10 and
    11; in a city they are its quarters, Bistrik and Logavina in Sarajevo.

    The extract reaches into Croatia, Serbia and Montenegro, which the country boundary filter
    excludes.
    """

    geofabrik_name = 'bosnia-herzegovina'
    country_name = 'Bosna i Hercegovina / Босна и Херцеговина'
    country_slug = 'bosna-i-hercegovina-bosna-i-khertsegovina'
    iso2, iso3, un = 'BA', 'BIH', 70
    # the cities and the municipalities, as divisions
    coverage_municipalities = (('countrysubarea', (6, 7)),)
    # Brčko District, under neither entity and a municipality of its own: no
    # city or municipality is mapped under it, and its 493 km2 held
    # ba-2026-12-07 at 99.02%
    coverage_outside = (2528143,)

    countrysubarea_levels = ('4', '5', '6', '7')
    place_levels = ('9',)
    placesubarea_levels = ('8', '10', '11')
