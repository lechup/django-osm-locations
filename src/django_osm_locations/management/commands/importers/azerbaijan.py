from .nordic import AdminLevelImporter


class AzerbaijanImporter(AdminLevelImporter):
    """
    Azerbaijan.

    Geofabrik files Azerbaijan under Asia.

    Sparsely drawn. Read from the extract: Nakhchivan at level 4 and 78 rayons
    at 6, and Baku's rayons -- Yasamal, Sabunçu, Xəzər -- at 7 and 8, all of
    them divisions. No settlement has a boundary: every place is a place
    node. Level 9 is three electoral districts, which are left out.

    Bakı is a division too, though it is tagged place=city. Its boundary at 6
    is the centre alone, 164.6 km2, and most of Baku's rayons lie outside it:
    Xəzər, Sabunçu, Suraxanı, Binəqədi, Pirallahı. Made a place (#31), it was
    larger than the five rayons inside it, so none of them was its ancestor
    (#39), and every street and house it held took its ancestry from it: 5,899
    addresses, 30% of the country's, were in Bakı and in no rayon, and those
    of Bakıxanov no longer in Bakıxanov. az-2026-12-08 was held on it. As a
    division it is beside its rayons, as in az-2026-11-21, and the streets
    take both by their centre.

    The rayons are its regions and its municipalities alike, Baku's own at 7
    and 8 with them: the outer ones are under no rayon at 6.
    """

    geofabrik_name = 'azerbaijan'
    geofabrik_path = 'asia/'
    country_name = 'Azərbaycan'
    country_slug = 'azerbaycan'
    iso2, iso3, un = 'AZ', 'AZE', 31
    # Nakhchivan alone is at 4, the rayons beside it at 6, and Baku's outer
    # rayons, under none of those, at 7 and 8
    coverage_regions = (('countrysubarea', (4, 6, 7, 8)),)
    coverage_municipalities = (('countrysubarea', (6, 7, 8)),)

    countrysubarea_levels = ('4', '6', '7', '8')
    place_levels = ()
    placesubarea_levels = ()
