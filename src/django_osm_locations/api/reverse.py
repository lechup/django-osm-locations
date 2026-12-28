"""
Reverse geocoding: what is at a point.

The nearest address within a radius; where there is none, the nearest
street within it; where there is none of those either, the place the point
is in -- the smallest whose border holds it, unless a place drawn as a point
inside that border is within a kilometre: a village of a municipality drawn
as one place, Bagenkop in Langeland. Where no border holds the point, the
nearest place, by its border or, drawn as a point, by that point -- so long
as the point is in a country, or in a division of one, at all. A point out
at sea is in nothing, and answers with nothing.

Each answer says how far it is from the point, ``distance_m``, and how sure
that is, ``accuracy_m``: for an address the distance itself -- the house
found is that far from where the person stands -- and ``Unknown`` for a
street or a place, which name where the point is and not what is there.

Everything is read from the index, as the rest of the API is: an address and
a place drawn as a point are a ``center`` there, which OpenSearch measures
the distance to; a street is a line, and a place with a border is its
outline, which this measures, from the geometry the document carries.

A document whose geometry the index refused (``Reindexer._index_without_
geometry``) has only its centre: a street of those is measured by its
centre, and a place by its centre too -- no border of it can hold the
point, which is a gap this cannot close.
"""
import math
import re

from .queries import LIST_EXCLUDES, QueryError, parse_point, search_timeout, source_fields

#: How far a house may be and still be the one at the point, when the request
#: does not say. Enough for a house at the back of its plot, and not so far
#: that a point in a field takes the farm across the road for its own.
DEFAULT_RADIUS_M = 100
#: How far one may ask.
MAX_RADIUS_M = 1000
#: The streets read in one page. The index sorts a street by its centre
#: only, which says little of a long one running by; so every street whose
#: line passes through a box round the point is read, a page at a time, and
#: measured. The boxes grow a step at a time -- 100 m, 300 m, then the
#: radius -- and the first step with a street within it has the nearest of
#: them all: a street not in a step's box is farther than the step. Within
#: 100 m there is one page; within a kilometre of a town's centre there are
#: several.
STREETS_READ = 100
STREET_STEPS_M = (100, 300)
#: The most read from one box, streets or places: a bound on one request,
#: not a size a box is expected to reach. A box of streets is at most 2 km
#: across; a box of places is as wide as the nearest place is far, which is
#: wide only where places are few.
MOST_READ = 2000
#: The places read by their centre, where no border holds the point: the
#: nearest of them measured -- a border by its outline, a point by itself --
#: says how far to look for a border nearer still. A place's centre is
#: inside its border, so its border is no farther than its centre.
PLACES_READ = 10
#: The places read whose border holds the point, for the smallest: a town,
#: the village in it, a quarter of it drawn as a place -- a few at most.
HOLDING_READ = 20
#: A place drawn as a point this near, inside the border that holds the
#: point, is the answer before that border: a village of a municipality
#: drawn as one place, Bagenkop in Langeland, or a quarter drawn as a point
#: in a town. A kilometre, as the maintainer chose.
VILLAGE_NEAR_M = 1000
#: The places drawn as points read within it.
VILLAGES_READ = 20
#: How far the nearest places are looked for, a step at a time, the last
#: without a bound: a distance the index answers from its tree, where a sort
#: alone measures every place of every country loaded. The first step with
#: any has the nearest by centre: a place not within it is farther.
PLACE_STEPS_M = (5000, 50000, 500000, None)
#: What ``accuracy_m`` is when there is no house to measure it by.
UNKNOWN = 'Unknown'
#: The mean radius of the Earth, the one OpenSearch measures an arc with, so
#: that a street's distance and a house's are measured alike.
EARTH_RADIUS_M = 6371008.7714

#: Read from the value stripped, with one run of spaces: two runs on either
#: side of an optional unit backtrack in the square of their length, and a
#: radius of "1", 16,000 spaces and an "x" took seconds to refuse.
_DISTANCE = re.compile(r'^(\d+(?:\.\d+)?)\s*(m|km)?$', re.IGNORECASE)
#: Longer than any distance written: refused before it is read.
_LONGEST_DISTANCE = 32


class IndexFailed(RuntimeError):
    """
    The index answered part of a look-up with an error, or with less than
    all it holds: a search rejected under load, a shard that failed, the
    time running out. No answer is better than one that reads the failed
    part as nothing there -- a point in a town as one at sea.
    """


class TooMuchToRead(IndexFailed):
    """
    More in one box than ``MOST_READ``: what was left unread is what has its
    centre farthest, the long road or the large border running by, which is
    what the box is read for. Said, rather than answered from part of it.
    """


def _ask(call, **kwargs):
    """``call(**kwargs)`` of the client, with its failure an IndexFailed."""
    from opensearchpy.exceptions import TransportError

    try:
        return call(**kwargs)
    except TransportError as exc:
        raise IndexFailed(str(exc)) from exc


def parse_radius(value):
    """``?radius=100m`` (or ``0.1km``, or ``100``, in metres) -> metres."""
    if value in (None, ''):
        return float(DEFAULT_RADIUS_M)
    value = str(value)
    match = _DISTANCE.match(value.strip()) if len(value) <= _LONGEST_DISTANCE else None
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
        return {'excludes': [name for name in LIST_EXCLUDES if name != 'geometry']}
    return {'excludes': LIST_EXCLUDES}


def timed(body):
    """``body`` with the time a search is given, as search gives it: see LOCATIONS_SEARCH_TIMEOUT."""
    if search_timeout():
        body['timeout'] = search_timeout()
    return body


def by_distance(lon, lat):
    """Nearest ``center`` first, in metres along the arc."""
    return {'_geo_distance': {'center': {'lon': lon, 'lat': lat}, 'order': 'asc',
                              'unit': 'm', 'distance_type': 'arc'}}


def street_steps(metres):
    """How far to look for a street, a step at a time, to ``metres``."""
    return [step for step in STREET_STEPS_M if step < metres] + [metres]


def boxes_around(lon, lat, metres):
    """
    The envelopes that hold every point within ``metres`` of (lon, lat): one,
    or two where it crosses the 180th meridian, one each side of it.

    The circle reaches its farthest east and west poleward of the point, and
    as far as asin(sin d / cos lat) in longitude, not d / cos lat: 64° and
    not 52° for a kilometre at 89.99°N. One that holds a pole holds every
    longitude.
    """
    angle = metres / EARTH_RADIUS_M
    dlat = math.degrees(angle)
    north, south = min(90.0, lat + dlat), max(-90.0, lat - dlat)
    reach = math.sin(angle) / max(math.cos(math.radians(lat)), 1e-12)
    dlon = 180.0 if north >= 90.0 or south <= -90.0 or reach >= 1.0 else math.degrees(math.asin(reach))
    west, east = lon - dlon, lon + dlon
    if dlon >= 180.0:
        spans = [(-180.0, 180.0)]
    elif west < -180.0:
        spans = [(west + 360.0, 180.0), (-180.0, east)]
    elif east > 180.0:
        spans = [(west, 180.0), (-180.0, east - 360.0)]
    else:
        spans = [(west, east)]
    return [{'type': 'envelope', 'coordinates': [[w, north], [e, south]]} for w, e in spans]


def address_body(lon, lat, metres, read):
    """The nearest house within ``metres``; of two at one point, the lower number."""
    return timed({
        'query': {'bool': {'filter': [{'geo_distance': {
            'distance': '{}m'.format(metres), 'center': {'lon': lon, 'lat': lat}}}]}},
        'sort': [by_distance(lon, lat), {'house_number_sort': {'order': 'asc', 'missing': '_last'}},
                 {'slug': 'asc'}],
        'size': 1,
        '_source': read,
    })


def street_body(lon, lat, metres, read):
    """
    The streets whose line passes within ``metres``, or the corners of the
    box round it; and those the index holds no line of, whose centre is
    within ``metres``.
    """
    return timed({
        'query': {'bool': {'filter': [{'bool': {'should': [
            {'geo_shape': {'geometry': {'shape': box, 'relation': 'intersects'}}}
            for box in boxes_around(lon, lat, metres)] + [
            {'bool': {'must_not': [{'exists': {'field': 'geometry'}}],
                      'filter': [{'geo_distance': {'distance': '{}m'.format(metres),
                                                   'center': {'lon': lon, 'lat': lat}}}]}}],
            'minimum_should_match': 1}}]}},
        'sort': [by_distance(lon, lat), {'slug': 'asc'}, {'id': 'asc'}],
        'size': STREETS_READ,
        '_source': read,
    })


def holding_place_body(lon, lat, read):
    """
    The smallest place whose border holds the point.

    A place that is the twin of a district (utils.twins) is a place here:
    search leaves it out for the district, which answers for both, and no
    district is asked here.
    """
    return timed({
        'query': {'bool': {'filter': [{'geo_shape': {'geometry': {
            'shape': {'type': 'point', 'coordinates': [lon, lat]}, 'relation': 'intersects'}}}]}},
        'sort': [{'area': {'order': 'asc', 'missing': '_last'}}, {'slug': 'asc'}],
        'size': HOLDING_READ,
        '_source': read,
    })


def nearest_places_body(lon, lat, read, within=None):
    """The places whose centres are nearest the point, within ``within`` metres if given, to be measured."""
    # one without a centre sorts at an infinite distance
    filters = [{'exists': {'field': 'center'}}]
    if within is not None:
        filters.append({'geo_distance': {'distance': '{}m'.format(within), 'center': {'lon': lon, 'lat': lat}}})
    return timed({
        'query': {'bool': {'filter': filters}},
        'sort': [by_distance(lon, lat), {'slug': 'asc'}, {'id': 'asc'}],
        'size': PLACES_READ,
        '_source': read,
    })


def bordered_places_body(lon, lat, metres, read):
    """The places whose border passes within ``metres``, or the corners of the box round it."""
    return timed({
        'query': {'bool': {'filter': [{'bool': {'should': [
            {'geo_shape': {'geometry': {'shape': box, 'relation': 'intersects'}}}
            for box in boxes_around(lon, lat, metres)], 'minimum_should_match': 1}}]}},
        'sort': [by_distance(lon, lat), {'slug': 'asc'}, {'id': 'asc'}],
        'size': STREETS_READ,
        '_source': read,
    })


def villages_body(lon, lat, read):
    """The places drawn as points within ``VILLAGE_NEAR_M``, nearest first."""
    return timed({
        'query': {'bool': {
            'filter': [{'exists': {'field': 'center'}},
                       {'geo_distance': {'distance': '{}m'.format(VILLAGE_NEAR_M),
                                         'center': {'lon': lon, 'lat': lat}}}],
            'must_not': [{'exists': {'field': 'geometry'}}],
        }},
        'sort': [by_distance(lon, lat), {'slug': 'asc'}, {'id': 'asc'}],
        'size': VILLAGES_READ,
        '_source': read,
    })


def on_land_body(lon, lat):
    """
    Any country or division of one whose border holds the point: whether it
    is on land of one at all. The divisions too, as a state of the United
    States is packed without its country, and a country whose border the
    index refused has none.
    """
    return timed({
        'query': {'bool': {'filter': [{'geo_shape': {'geometry': {
            'shape': {'type': 'point', 'coordinates': [lon, lat]}, 'relation': 'intersects'}}}]}},
        'size': 1,
        '_source': ['slug'],
    })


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


def _relative(ring, lon, lat):
    """``ring`` as degrees east and north of (lon, lat), each vertex wound from the one before."""
    points = []
    for coordinate in ring:
        if len(coordinate) < 2:
            continue
        if points:
            x = points[-1][0] + (coordinate[0] - previous + 180.0) % 360.0 - 180.0
        else:
            x = (coordinate[0] - lon + 180.0) % 360.0 - 180.0
        previous = coordinate[0]
        points.append((x, coordinate[1] - lat))
    return points


def rings_of(geometry):
    """The rings of the polygons of a GeoJSON geometry: none of a line or a point."""
    kind = (geometry or {}).get('type')
    coordinates = (geometry or {}).get('coordinates') or []
    if kind == 'Polygon':
        return list(coordinates)
    if kind == 'MultiPolygon':
        return [ring for polygon in coordinates for ring in polygon]
    if kind == 'GeometryCollection':
        return [ring for part in geometry.get('geometries') or [] for ring in rings_of(part)]
    return []


def inside(lon, lat, geometry):
    """
    Whether (lon, lat) is inside the polygons of a GeoJSON geometry: a ray
    east from it crosses their rings, holes and all, an odd number of times.
    """
    crossings = 0
    for ring in rings_of(geometry):
        points = _relative(ring, lon, lat)
        for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1]):
            if (ay > 0) != (by > 0) and ax + (0 - ay) * (bx - ax) / (by - ay) > 0:
                crossings += 1
    return crossings % 2 == 1


def arc(lat1, lat2, dlon):
    """Metres along the arc between two points ``dlon`` degrees apart: haversine, as OpenSearch measures."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(dlon) / 2) ** 2)
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def distance_to_lines(lon, lat, lines):
    """
    Metres from (lon, lat) to the nearest point of ``lines``, or None when
    there are none.

    A segment is straight in longitude and latitude, as OSM draws it and the
    index holds it. Its point nearest (lon, lat) is found on a plane laid
    there, a degree of longitude as long as it is at that latitude, and the
    distance to that point is measured along the arc, as OpenSearch measures
    the one to a centre. A border tens of kilometres off is as far as it is,
    then, and the two compare alike; the plane only chooses which point of a
    segment is nearest, and an error there moves the distance by its square.
    """
    across = math.cos(math.radians(lat))
    best = None
    for line in lines:
        # each vertex from the one before, so a segment is as long as it is
        # wherever it lies: from the point, one across the meridian opposite
        # it was 360° long and ran by the point
        points = _relative(line, lon, lat)
        feet = points[:1]
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            dx, dy = bx - ax, by - ay
            length = (dx * across) ** 2 + dy * dy
            along = 0.0
            if length:
                along = max(0.0, min(1.0, -(ax * dx * across * across + ay * dy) / length))
            feet.append((ax + along * dx, ay + along * dy))
        for fx, fy in feet:
            distance = arc(lat, lat + fy, fx)
            best = distance if best is None else min(best, distance)
    return best


def _hits(answer, partial=None):
    """
    The hits of ``answer``. One with an error, out of time, or from shards
    every one of which failed is IndexFailed. One from shards some of which
    failed is what the others found: said in ``partial``, where a list is
    given to say it in, and IndexFailed where none is -- one shard of one
    country of a hundred under an alias should not take every country's
    answer with it.
    """
    if not answer:
        return []
    if 'error' in answer:
        raise IndexFailed(answer['error'])
    # a shard that failed or ran out of time answers 200, with what the others found
    # A search out of time is short wherever it was looking -- the cluster is
    # slow, not one country -- and so is one that every shard failed.
    if answer.get('timed_out'):
        raise IndexFailed('timed out')
    shards = answer.get('_shards') or {}
    failed = shards.get('failed') or 0
    if failed:
        reason = '{} of {} shards failed'.format(failed, shards.get('total') or '?')
        if partial is None or failed >= (shards.get('total') or failed):
            raise IndexFailed(reason)
        partial.append(reason)
    return (answer.get('hits') or {}).get('hits') or []


def read_all(client, alias, body, most, first=None, partial=None):
    """
    The hits of ``body``, a page at a time, to ``most``. ``first``: the
    answer for its first page, where that was asked already; ``partial`` as
    for _hits.
    """
    hits = []
    answer = first if first is not None else _ask(client.search, index=alias, body=body,
                                                  ignore_unavailable=True)
    while True:
        page = _hits(answer, partial)
        hits.extend(page)
        if len(page) < body['size']:
            return hits
        if len(hits) >= most:
            raise TooMuchToRead('more than {} in the box round the point'.format(most))
        answer = _ask(client.search, index=alias, body=dict(body, search_after=page[-1]['sort']),
                      ignore_unavailable=True)


def distance_to(lon, lat, hit):
    """
    Metres from (lon, lat) to ``hit``: to its geometry, its line or its
    outline, where it has one, and to its ``center`` as the index sorted it
    where it has not.
    """
    geometry = (hit.get('_source') or {}).get('geometry')
    if geometry:
        return distance_to_lines(lon, lat, lines_of(geometry))
    distance = (hit.get('sort') or [None])[0]
    # a document with no centre sorts at "Infinity", which is no distance
    if isinstance(distance, (int, float)) and not isinstance(distance, bool) and math.isfinite(distance):
        return distance
    return None


def smallest(hits):
    """
    Of the places that hold the point, the smallest by the ``area`` they
    were sorted by. An area of 0 is one the border would not project to,
    not a place of no size: those, and any with no area, come after every
    place whose area is known.
    """
    def size(item):
        order, hit = item
        area = (hit.get('sort') or [None])[0]
        known = (isinstance(area, (int, float)) and not isinstance(area, bool)
                 and math.isfinite(area) and area > 0)
        return (0, area, order) if known else (1, 0.0, order)
    return min(enumerate(hits), key=size)[1] if hits else None


def nearest(lon, lat, hits, within=None, include_geometry=False):
    """
    ``(hit, distance)`` of ``hits`` nearest (lon, lat), and within ``within``
    metres where that is given; None when there is none. Of two as near, the
    first. The geometry it was measured by is dropped unless asked for.
    """
    measured = []
    for order, hit in enumerate(hits):
        distance = distance_to(lon, lat, hit)
        if distance is not None and (within is None or distance <= within):
            measured.append((distance, order, hit))
    if not measured:
        return None
    distance, _, hit = min(measured)
    if not include_geometry:
        (hit.get('_source') or {}).pop('geometry', None)
    return hit, distance


def village_in(client, aliases, lon, lat, held, read, partial=None):
    """
    ``(hit, distance)`` of the place drawn as a point nearest (lon, lat),
    within ``VILLAGE_NEAR_M`` and inside the border of ``held``, and in no
    border that the point is not in: a hamlet of the town next door is the
    town's, not an answer for the fields round it. None where there is none.

    The borders are those within the kilometre -- any that holds a place
    within it reaches it -- read only where there is a place to test.
    """
    if '_id' not in held:
        return None
    if isinstance(read, dict) and 'includes' in read and 'center' not in read['includes']:
        read = {'includes': read['includes'] + ['center']}
    near = _hits(_ask(client.search, index=aliases['places'], body=villages_body(lon, lat, read),
                      ignore_unavailable=True), partial)
    if not near:
        return None
    borders = read_all(client, aliases['places'], bordered_places_body(lon, lat, VILLAGE_NEAR_M, ['geometry']),
                       MOST_READ, partial=partial)
    shape, others = None, []
    for hit in borders:
        geometry = (hit.get('_source') or {}).get('geometry')
        if (hit.get('_id'), hit.get('_index')) == (held['_id'], held.get('_index', hit.get('_index'))):
            shape = geometry
        elif not inside(lon, lat, geometry):
            others.append(geometry)
    within = []
    for hit in near:
        center = (hit.get('_source') or {}).get('center')
        if (center and inside(center['lon'], center['lat'], shape)
                and not any(inside(center['lon'], center['lat'], other) for other in others)):
            within.append(hit)
    return nearest(lon, lat, within)


def look_up(client, aliases, lon, lat, metres, fields=None, include_geometry=False, partial=None):
    """
    What is at (lon, lat): a list of one ``(hit, distance_m, accuracy_m)``,
    or an empty one. ``aliases``: the index alias of each type, by its name.
    IndexFailed where a part of it failed; where some shards of a part
    failed, the same unless ``partial`` is a list, which is then told so.

    The house first, in a search of its own, as it is the answer nearly
    everywhere people live; where there is none, the street, the place that
    holds the point and whether it is on land in one round trip, and one
    more for each further step a street is looked for in; the nearest
    places last, only where none of those answered.
    """
    read = source(fields, include_geometry)
    measured = source(fields, include_geometry, need_geometry=True)
    answer = _ask(client.search, index=aliases['addresses'], body=address_body(lon, lat, metres, read),
                  ignore_unavailable=True)
    for hit in _hits(answer, partial):
        distance = hit['sort'][0]
        return [(hit, distance, distance)]

    steps = street_steps(metres)
    lines = []
    for index, body in [
        (aliases['streets'], street_body(lon, lat, steps[0], measured)),
        (aliases['places'], holding_place_body(lon, lat, read)),
        (','.join([aliases['countries'], aliases['country-subareas']]), on_land_body(lon, lat)),
    ]:
        lines.extend([{'index': index, 'ignore_unavailable': True}, body])
    responses = _ask(client.msearch, body=lines).get('responses') or []
    if len(responses) != 3:
        raise IndexFailed('{} answers to 3 searches'.format(len(responses)))
    # each read as it is needed, so a part that failed fails only an answer
    # it could have changed: a street found is the answer, whatever the
    # rest did
    streets, holding, land = responses

    for number, step in enumerate(steps):
        hits = read_all(client, aliases['streets'], street_body(lon, lat, step, measured), MOST_READ,
                        first=streets if number == 0 else None, partial=partial)
        found = nearest(lon, lat, hits, step, include_geometry)
        if found:
            return [found + (UNKNOWN,)]
    held = smallest(_hits(holding, partial))
    if held:
        village = village_in(client, aliases, lon, lat, held, read, partial)
        if village:
            return [village + (UNKNOWN,)]
        return [(held, 0.0, UNKNOWN)]
    if not _hits(land, partial):
        return []
    for within in PLACE_STEPS_M:
        places = _hits(_ask(client.search, index=aliases['places'],
                            body=nearest_places_body(lon, lat, measured, within), ignore_unavailable=True),
                       partial)
        if places:
            break
    found = nearest(lon, lat, places, include_geometry=True)
    if not found:
        return []
    # a border nearer than the nearest measured passes through the box of it
    bordered = read_all(client, aliases['places'], bordered_places_body(lon, lat, found[1], measured),
                        MOST_READ, partial=partial)
    found = nearest(lon, lat, [found[0]] + bordered, include_geometry=include_geometry)
    return [found + (UNKNOWN,)]
