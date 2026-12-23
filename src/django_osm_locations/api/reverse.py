"""
Reverse geocoding: what is at a point.

The nearest address within a radius; where there is none, the nearest
street within it; where there is none of those either, the place the point
is in -- the smallest whose border holds it, or, where no border does, the
nearest place drawn as a point, so long as the point is in a country at
all. A point out at sea is in nothing, and answers with nothing.

Each answer says how far it is from the point, ``distance_m``, and how sure
that is, ``accuracy_m``: for an address the distance itself -- the house
found is that far from where the person stands -- and ``Unknown`` for a
street or a place, which name where the point is and not what is there.

Everything is read from the index, as the rest of the API is: an address and
a place drawn as a point are a ``center`` there, which OpenSearch measures
the distance to; a street is a line, which this measures, from the geometry
its document carries.
"""
import math
import re

from ..utils.twins import TWIN_OF
from .queries import LIST_EXCLUDES, QueryError, parse_point, source_fields

#: How far a house may be and still be the one at the point, when the request
#: does not say. Enough for a house at the back of its plot, and not so far
#: that a point in a field takes the farm across the road for its own.
DEFAULT_RADIUS_M = 100
#: How far one may ask. A street is chosen from those whose line passes
#: within the radius, the ``STREETS_READ`` with their centres nearest; past
#: a kilometre, in a town, a long street running by can be one too many.
MAX_RADIUS_M = 1000
#: The streets read for the one nearest the point: those whose line passes
#: within the radius, by how near their centre is.
STREETS_READ = 100
#: What ``accuracy_m`` is when there is no house to measure it by.
UNKNOWN = 'Unknown'
#: The mean radius of the Earth, the one OpenSearch measures an arc with, so
#: that a street's distance and a house's are measured alike.
EARTH_RADIUS_M = 6371008.7714

_DISTANCE = re.compile(r'^\s*(\d+(?:\.\d+)?)\s*(m|km)?\s*$', re.IGNORECASE)


def parse_radius(value):
    """``?radius=100m`` (or ``0.1km``, or ``100``, in metres) -> metres."""
    if value in (None, ''):
        return float(DEFAULT_RADIUS_M)
    match = _DISTANCE.match(str(value))
    if not match:
        raise QueryError('radius is a distance such as 100m or 0.5km')
    metres = float(match.group(1)) * (1000 if (match.group(2) or '').lower() == 'km' else 1)
    if metres <= 0:
        raise QueryError('radius must be more than 0')
    if metres > MAX_RADIUS_M:
        raise QueryError('radius is at most {}m'.format(MAX_RADIUS_M))
    return metres


def parse_reverse_point(value):
    """``?point=lon,lat`` -> (lon, lat); asked for, as without it there is nothing to look up."""
    if not value:
        raise QueryError('point is required: lon,lat')
    return parse_point(value, 'point')


def source(fields, include_geometry, need_geometry=False):
    """
    What to read of each document: as search reads it -- the ``fields``
    asked for and what makes them, the geometry only when asked for -- and
    the geometry besides where the distance is measured from it.
    """
    if fields is not None:
        includes = [name for name in source_fields(fields) if name != 'geometry' or include_geometry]
        if need_geometry and 'geometry' not in includes:
            includes.append('geometry')
        return {'includes': includes}
    if include_geometry or need_geometry:
        return True
    return {'excludes': LIST_EXCLUDES}


def by_distance(lon, lat):
    """Nearest ``center`` first, in metres along the arc."""
    return {'_geo_distance': {'center': {'lon': lon, 'lat': lat}, 'order': 'asc',
                              'unit': 'm', 'distance_type': 'arc'}}


def box_around(lon, lat, metres):
    """The envelope that holds every point within ``metres`` of (lon, lat)."""
    dlat = math.degrees(metres / EARTH_RADIUS_M)
    dlon = min(180.0, dlat / max(math.cos(math.radians(lat)), 1e-6))
    return {'type': 'envelope',
            'coordinates': [[max(-180.0, lon - dlon), min(90.0, lat + dlat)],
                            [min(180.0, lon + dlon), max(-90.0, lat - dlat)]]}


def address_body(lon, lat, metres, read):
    """The nearest house within ``metres``; of two at one point, the lower number."""
    return {
        'query': {'bool': {'filter': [{'geo_distance': {
            'distance': '{}m'.format(metres), 'center': {'lon': lon, 'lat': lat}}}]}},
        'sort': [by_distance(lon, lat), {'house_number_sort': {'order': 'asc', 'missing': '_last'}},
                 {'slug': 'asc'}],
        'size': 1,
        '_source': read,
    }


def street_body(lon, lat, metres, read):
    """The streets whose line passes within ``metres``, or the corners of the box round it."""
    return {
        'query': {'bool': {'filter': [{'geo_shape': {'geometry': {
            'shape': box_around(lon, lat, metres), 'relation': 'intersects'}}}]}},
        'sort': [by_distance(lon, lat), {'slug': 'asc'}],
        'size': STREETS_READ,
        '_source': read,
    }


def holding_place_body(lon, lat, read):
    """The smallest place whose border holds the point."""
    return {
        'query': {'bool': {
            'filter': [{'geo_shape': {'geometry': {
                'shape': {'type': 'point', 'coordinates': [lon, lat]}, 'relation': 'intersects'}}}],
            # a district's twin is the district: see utils.twins
            'must_not': [{'exists': {'field': TWIN_OF}}],
        }},
        'sort': [{'area': {'order': 'asc', 'missing': '_last'}}, {'slug': 'asc'}],
        'size': 1,
        '_source': read,
    }


def nearest_place_body(lon, lat, read):
    """The place whose centre is nearest the point."""
    return {
        'query': {'bool': {'must_not': [{'exists': {'field': TWIN_OF}}]}},
        'sort': [by_distance(lon, lat), {'slug': 'asc'}],
        'size': 1,
        '_source': read,
    }


def holding_country_body(lon, lat):
    """Any country whose border holds the point: whether it is on land of one at all."""
    return {
        'query': {'bool': {'filter': [{'geo_shape': {'geometry': {
            'shape': {'type': 'point', 'coordinates': [lon, lat]}, 'relation': 'intersects'}}}]}},
        'size': 1,
        '_source': ['slug'],
    }


def lines_of(geometry):
    """The lines of a GeoJSON geometry, as lists of [lon, lat]: an outline is a line, a point a line of one."""
    kind = (geometry or {}).get('type')
    coordinates = (geometry or {}).get('coordinates') or []
    if kind in ('LineString',):
        return [coordinates]
    if kind in ('MultiLineString', 'Polygon'):
        return list(coordinates)
    if kind == 'MultiPolygon':
        return [ring for polygon in coordinates for ring in polygon]
    if kind == 'Point':
        return [[coordinates]]
    if kind == 'MultiPoint':
        return [[point] for point in coordinates]
    if kind == 'GeometryCollection':
        return [line for part in geometry.get('geometries') or [] for line in lines_of(part)]
    return []


def distance_to_lines(lon, lat, lines):
    """
    Metres from (lon, lat) to the nearest point of ``lines``, or None when
    there are none.

    On a plane laid at the point, a degree of longitude as long as it is at
    that latitude: within the kilometre a radius may be, that is the arc to
    a fraction of a metre.
    """
    metres_per_degree = math.radians(1) * EARTH_RADIUS_M
    across = metres_per_degree * math.cos(math.radians(lat))

    def plane(coordinate):
        dlon = (coordinate[0] - lon + 180.0) % 360.0 - 180.0
        return dlon * across, (coordinate[1] - lat) * metres_per_degree

    best = None
    for line in lines:
        points = [plane(coordinate) for coordinate in line if len(coordinate) >= 2]
        if not points:
            continue
        nearest = min(math.hypot(x, y) for x, y in points)
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            dx, dy = bx - ax, by - ay
            length = dx * dx + dy * dy
            if length:
                along = max(0.0, min(1.0, -(ax * dx + ay * dy) / length))
                nearest = min(nearest, math.hypot(ax + along * dx, ay + along * dy))
        best = nearest if best is None else min(best, nearest)
    return best


def _hits(answer):
    if not answer or 'error' in answer:
        return []
    return (answer.get('hits') or {}).get('hits') or []


def look_up(client, aliases, lon, lat, metres, fields=None, include_geometry=False):
    """
    What is at (lon, lat): a list of one ``(hit, distance_m, accuracy_m)``,
    or an empty one. ``aliases``: the index alias of each type, by its name.

    The house first, in a search of its own, as it is the answer nearly
    everywhere people live; the rest only where there is none, in one round
    trip.
    """
    read = source(fields, include_geometry)
    answer = client.search(index=aliases['addresses'], body=address_body(lon, lat, metres, read),
                           ignore_unavailable=True)
    for hit in _hits(answer):
        distance = hit['sort'][0]
        return [(hit, distance, distance)]

    lines = []
    for name, body in [
        ('streets', street_body(lon, lat, metres, source(fields, include_geometry, need_geometry=True))),
        ('places', holding_place_body(lon, lat, read)),
        ('places', nearest_place_body(lon, lat, read)),
        ('countries', holding_country_body(lon, lat)),
    ]:
        lines.extend([{'index': aliases[name], 'ignore_unavailable': True}, body])
    streets, holding, nearest, country = (client.msearch(body=lines).get('responses') or [None] * 4)

    measured = []
    for hit in _hits(streets):
        distance = distance_to_lines(lon, lat, lines_of((hit.get('_source') or {}).get('geometry')))
        if distance is not None and distance <= metres:
            measured.append((distance, len(measured), hit))
    if measured:
        distance, _, hit = min(measured)
        if not include_geometry:
            (hit.get('_source') or {}).pop('geometry', None)
        return [(hit, distance, UNKNOWN)]
    for hit in _hits(holding):
        return [(hit, 0.0, UNKNOWN)]
    if _hits(country):
        for hit in _hits(nearest):
            return [(hit, hit['sort'][0], UNKNOWN)]
    return []
