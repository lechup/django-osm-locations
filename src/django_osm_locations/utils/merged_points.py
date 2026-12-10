"""
What a place's point knew, for the border it was merged into.

A town is often mapped twice: a border, and a point of the same name inside
it. The import keeps the border and folds the point into it
(``BaseImporter._merge_places``), and the border kept only its own tags.
Where the point had the population and the Wikidata item and the border had
neither, both were lost: Mullingar's border gives no population, its point
22,667, and the town ranked among its namesakes by its area alone. Of
Ireland's bordered places with no population, 29 have such a point; 8 of the
points give a population, and 21 an item.

So a bordered place with no population of OSM's own takes the largest its
merged points give, and one with no item takes theirs when they name only
one. The figure is OSM's, so ``population_source`` stays empty, and one
taken from Wikidata on an earlier run gives way to it. Only points: a border
merged into a larger one of its name is a place of its own size.

It runs before the Wikidata step, so a place that gets only an item here can
still take the item's population there.
"""
from collections import defaultdict

from django.db.models import Q


def fill_from_merged_points(report=None):
    """
    Give each bordered place what its merged points say and it does not.

    Returns ``(populations, items)``: how many places took each. Scoped like
    the rest of a recalculation.
    """
    from ..models import Place
    from .recalc_scope import RecalcScope
    from .wikidata import SOURCE

    say = report or (lambda line: None)
    wanting = RecalcScope.filter(Place.objects.filter(is_merged=False, border__isnull=False)).filter(
        Q(population=0) | Q(population_source=SOURCE) | Q(wikidata=''))
    points = (Place.objects.filter(is_merged=True, border__isnull=True, merged_into__in=wanting.values('pk'))
              .exclude(population=0, wikidata=''))
    given = defaultdict(list)
    for into, population, item in points.values_list('merged_into', 'population', 'wikidata'):
        given[into].append((population, item))

    changed, populations, items = [], 0, 0
    for place in Place.objects.filter(pk__in=list(given)).only('population', 'population_source', 'wikidata'):
        figures = [population for population, _ in given[place.pk] if population]
        named = {item for _, item in given[place.pk] if item}
        took = False
        if figures and (not place.population or place.population_source == SOURCE):
            place.population, place.population_source = max(figures), ''
            populations += 1
            took = True
        if not place.wikidata and len(named) == 1:
            place.wikidata = named.pop()
            items += 1
            took = True
        if took:
            changed.append(place)
    Place.objects.bulk_update(changed, ['population', 'population_source', 'wikidata'], batch_size=1000)
    say('  {:,} of {:,} bordered places took a population from a point merged into them, '
        '{:,} a Wikidata item'.format(populations, len(given), items))
    return populations, items
