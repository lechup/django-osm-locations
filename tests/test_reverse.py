"""
Reverse geocoding without OpenSearch: the radius, the distance to a street's
line, and the order the answers are tried in -- the house, the street, the
place that holds the point, the place nearest it.
"""
import math

import pytest

from django_osm_locations.api.queries import QueryError
from django_osm_locations.api.reverse import (
    DEFAULT_RADIUS_M, EARTH_RADIUS_M, HOLDING_READ, MAX_RADIUS_M, PLACES_READ, STREETS_READ, UNKNOWN, IndexFailed,
    TooMuchToRead, VILLAGE_NEAR_M, inside,
    boxes_around, distance_to_lines, lines_of, look_up, parse_radius, parse_reverse_point, source,
    street_steps,
)

#: Metres in a degree of latitude, and in one of longitude at 50°N.
NORTH = math.radians(1) * EARTH_RADIUS_M
EAST_AT_50 = NORTH * math.cos(math.radians(50))

ALIASES = {name: 'test-{}'.format(name)
           for name in ('countries', 'country-subareas', 'places', 'place-subareas', 'streets', 'addresses')}


class TestRadius:
    @pytest.mark.parametrize('value, metres', [
        (None, DEFAULT_RADIUS_M), ('', DEFAULT_RADIUS_M), ('50m', 50), ('50', 50), ('0.5km', 500),
        (' 1KM ', 1000), ('12.5 m', 12.5),
    ])
    def test_read_in_metres(self, value, metres):
        assert parse_radius(value) == metres

    @pytest.mark.parametrize('value', ['far', '-5m', '5 miles', '1e3', '0', '0m', '1.5km', '1001',
                                       '1' + ' ' * 40 + 'm'])
    def test_a_mistake_is_said(self, value):
        with pytest.raises(QueryError):
            parse_radius(value)

    def test_a_long_one_is_refused_at_once(self):
        import time
        start = time.monotonic()
        with pytest.raises(QueryError):
            parse_radius('1' + ' ' * 16000 + 'x')
        with pytest.raises(QueryError):
            parse_radius('1' + ' ' * 20 + 'x')
        assert time.monotonic() - start < 0.05

    def test_at_most_a_kilometre(self):
        assert parse_radius('{}m'.format(MAX_RADIUS_M)) == MAX_RADIUS_M


class TestPoint:
    def test_lon_lat(self):
        assert parse_reverse_point('19.94, 50.06') == (19.94, 50.06)

    @pytest.mark.parametrize('value', [None, '', '19.94', 'a,b', '200,50', '19.94,95'])
    def test_a_mistake_is_said(self, value):
        with pytest.raises(QueryError):
            parse_reverse_point(value)


class TestDistanceToLines:
    def test_square_to_a_segment(self):
        # 0.001° north of a street running east at 50°N
        line = [[19.0, 50.0], [19.01, 50.0]]
        assert distance_to_lines(19.005, 50.001, [line]) == pytest.approx(0.001 * NORTH, rel=1e-6)

    def test_past_its_end_to_the_end(self):
        line = [[19.0, 50.0], [19.01, 50.0]]
        assert distance_to_lines(19.012, 50.0, [line]) == pytest.approx(0.002 * EAST_AT_50, rel=1e-6)

    def test_the_nearest_of_several(self):
        far = [[19.0, 50.01], [19.01, 50.01]]
        near = [[19.0, 50.0], [19.01, 50.0]]
        assert distance_to_lines(19.005, 50.001, [far, near]) == pytest.approx(0.001 * NORTH, rel=1e-6)

    def test_a_point_is_a_line_of_one(self):
        assert distance_to_lines(19.0, 50.0, [[[19.001, 50.0]]]) == pytest.approx(0.001 * EAST_AT_50, rel=1e-6)

    def test_the_arc_within_a_kilometre(self):
        # haversine from (19, 50) to (19.01, 50.005), against the plane's
        lon1, lat1, lon2, lat2 = map(math.radians, (19.0, 50.0, 19.01, 50.005))
        a = (math.sin((lat2 - lat1) / 2) ** 2
             + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
        arc = 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))
        assert distance_to_lines(19.0, 50.0, [[[19.01, 50.005]]]) == pytest.approx(arc, abs=0.5)

    def test_across_the_antimeridian(self):
        line = [[179.999, -16.0], [-179.999, -16.0]]
        assert distance_to_lines(-179.9995, -16.001, [line]) == pytest.approx(0.001 * NORTH, rel=1e-3)

    def test_far_along_the_arc(self):
        # a border 0.5° north and east at 68°N: as far as the arc, not the
        # plane laid at the point, which is 2% out there
        lon1, lat1, lon2, lat2 = map(math.radians, (20.0, 68.0, 20.5, 68.5))
        a = (math.sin((lat2 - lat1) / 2) ** 2
             + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
        arc = 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))
        assert distance_to_lines(20.0, 68.0, [[[20.5, 68.5]]]) == pytest.approx(arc, abs=0.01)

    def test_far_to_a_meridian(self):
        # 0.5° west of a border along a meridian at 68°N: the cross-track
        # distance, to within the square of the plane's error
        expected = EARTH_RADIUS_M * math.asin(math.cos(math.radians(68)) * math.sin(math.radians(0.5)))
        assert distance_to_lines(20.0, 68.0, [[[20.5, 60.0], [20.5, 75.0]]]) == pytest.approx(expected, abs=1.0)

    def test_across_the_meridian_opposite_far(self):
        # the meridian opposite 19.94 is -160.06: a segment across it is 0.02°
        # long there, and over the pole, 40° and then 30°, from the point --
        # not the 10° between their latitudes
        assert distance_to_lines(19.94, 50.0, [[[-160.07, 60.0], [-160.05, 60.0]]]) == pytest.approx(
            math.radians(70) * EARTH_RADIUS_M, rel=1e-4)

    def test_a_line_wound_across_the_180th_meridian(self):
        line = [[179.9990, -16.801], [-179.9990, -16.801], [-179.9980, -16.801]]
        assert distance_to_lines(179.9995, -16.8, [line]) == pytest.approx(0.001 * NORTH, rel=1e-3)

    def test_nothing_to_measure(self):
        assert distance_to_lines(19.0, 50.0, []) is None
        assert distance_to_lines(19.0, 50.0, [[]]) is None


class TestLinesOf:
    def test_kinds(self):
        assert lines_of({'type': 'LineString', 'coordinates': [[0, 0], [1, 1]]}) == [[[0, 0], [1, 1]]]
        assert lines_of({'type': 'MultiLineString', 'coordinates': [[[0, 0], [1, 1]], [[2, 2], [3, 3]]]}) \
            == [[[0, 0], [1, 1]], [[2, 2], [3, 3]]]
        ring = [[0, 0], [1, 0], [1, 1], [0, 0]]
        assert lines_of({'type': 'Polygon', 'coordinates': [ring]}) == [ring]
        assert lines_of({'type': 'MultiPolygon', 'coordinates': [[ring], [ring]]}) == [ring, ring]
        assert lines_of({'type': 'Point', 'coordinates': [5, 5]}) == [[[5, 5]]]
        assert lines_of({'type': 'GeometryCollection', 'geometries': [
            {'type': 'Point', 'coordinates': [5, 5]}, {'type': 'LineString', 'coordinates': [[0, 0], [1, 1]]},
        ]}) == [[[5, 5]], [[0, 0], [1, 1]]]

    def test_none(self):
        assert lines_of(None) == []
        assert lines_of({}) == []


class TestBox:
    def test_holds_the_circle(self):
        [box] = boxes_around(19.0, 50.0, 100)
        (west, north), (east, south) = box['coordinates']
        assert box['type'] == 'envelope'
        assert (north - 50.0) * NORTH == pytest.approx(100, rel=1e-6)
        assert (east - 19.0) * EAST_AT_50 == pytest.approx(100, rel=1e-6)
        assert west < 19.0 < east and south < 50.0 < north

    @pytest.mark.parametrize('lat, metres', [(60.0, 1000), (70.0, 300000), (82.0, 400000), (89.0, 1000)])
    def test_as_wide_as_the_circle_reaches(self, lat, metres):
        # the farthest east the circle reaches, found by walking its edge
        angle = metres / EARTH_RADIUS_M
        phi = math.radians(lat)
        farthest = 0.0
        for step in range(3600):
            bearing = math.radians(step / 10)
            phi2 = math.asin(math.sin(phi) * math.cos(angle) + math.cos(phi) * math.sin(angle) * math.cos(bearing))
            dlon = math.atan2(math.sin(bearing) * math.sin(angle) * math.cos(phi),
                              math.cos(angle) - math.sin(phi) * math.sin(phi2))
            farthest = max(farthest, math.degrees(dlon))
        [box] = boxes_around(10.0, lat, metres)
        (west, _), (east, _) = box['coordinates']
        assert east - 10.0 >= farthest - 1e-9
        assert east - 10.0 == pytest.approx(farthest, rel=1e-4)
        assert 10.0 - west == pytest.approx(east - 10.0)

    def test_a_pole_inside_every_longitude(self):
        [box] = boxes_around(19.0, 89.995, 1000)
        (west, north), (east, _) = box['coordinates']
        assert (west, east, north) == (-180.0, 180.0, 90.0)

    def test_within_the_poles(self):
        [box] = boxes_around(19.0, 89.9999, 1000)
        (west, north), (east, south) = box['coordinates']
        assert (west, east) == (-180.0, 180.0) and north == 90.0

    def test_across_the_180th_meridian_one_each_side(self):
        # Taveuni, Fiji: a road 30 m east of the point is at -179.9998
        east_side, west_side = [box['coordinates'] for box in boxes_around(179.9995, -16.8, 100)]
        assert east_side[0][0] < 179.9995 and east_side[1][0] == 180.0
        assert west_side[0][0] == -180.0 and -180.0 < west_side[1][0] < -179.9990
        west_side, east_side = [box['coordinates'] for box in boxes_around(-179.9995, -16.8, 100)]
        assert west_side[0][0] < 180.0 and west_side[1][0] == 180.0
        assert east_side[0][0] == -180.0 and east_side[1][0] > -179.9995


class TestSteps:
    @pytest.mark.parametrize('metres, steps', [
        (50, [50]), (100, [100]), (250, [100, 250]), (300, [100, 300]), (1000, [100, 300, 1000]),
    ])
    def test_a_step_at_a_time_to_the_radius(self, metres, steps):
        assert street_steps(metres) == steps


class TestSource:
    def test_without_geometry_by_default(self):
        assert source(None, False) == {'excludes': ['geometry', 'postcodes']}

    def test_everything_with_geometry(self):
        """but a town's postcodes, thousands of them"""
        assert source(None, True) == {'excludes': ['postcodes']}
        assert source(None, False, need_geometry=True) == {'excludes': ['postcodes']}

    def test_fields_and_what_makes_them(self):
        read = source(['name', 'path'], False)
        assert 'ancestry' in read['includes'] and 'geometry' not in read['includes']
        assert 'geometry' in source(['name'], False, need_geometry=True)['includes']


def hit(name, sort=None, **source_fields):
    found = {'_source': dict(name=name, **source_fields), '_score': None}
    if sort is not None:
        found['sort'] = [sort]
    return found


def answer(*hits):
    return {'hits': {'total': {'value': len(hits)}, 'hits': list(hits)}}


class FakeClient:
    """
    An index that answers the house search, the msearch after it (streets,
    the place holding the point, land), the nearest places -- ``places``,
    found by every step farther than ``places_beyond`` metres -- and each
    search besides with the next of ``later``: a page of streets, a further
    step, or the places with a border.
    """

    def __init__(self, house=None, streets=(), holding=None, places=(), land=True, later=(), places_beyond=0,
                 villages=(), border=None, other_borders=()):
        self.house = house
        self.villages = list(villages)
        self.border = border
        self.other_borders = list(other_borders)
        self.places = list(places)
        self.places_beyond = places_beyond
        self.later = list(later)
        self.responses = [answer(*streets), answer(*([holding] if holding else [])),
                          answer(*([hit('Polska')] if land else []))]
        self.searched = []
        self.msearched = None

    def search(self, index, body, ignore_unavailable):
        self.searched.append((index, body))
        if index == ALIASES['addresses']:
            return answer(*([self.house] if self.house else []))
        if body.get('_source') == ['geometry']:
            # the borders round a village: the holding place's, then the rest
            held = [{'_id': '17', '_index': 'test-places-dk-1', '_source': {'geometry': self.border}}]
            return answer(*((held if self.border else []) + [
                {'_id': str(100 + n), '_index': 'test-places-dk-1', '_source': {'geometry': geometry}}
                for n, geometry in enumerate(self.other_borders)]))
        if body['query'].get('bool', {}).get('must_not') == [{'exists': {'field': 'geometry'}}] \
                and index == ALIASES['places']:
            return answer(*self.villages)
        if index == ALIASES['places'] and nearest_within(body) is not False:
            within = nearest_within(body)
            return answer(*(self.places if within is None or within > self.places_beyond else []))
        return answer(*(self.later.pop(0) if self.later else []))

    def msearch(self, body):
        self.msearched = body
        return {'responses': self.responses}


def nearest_within(body):
    """The metres a nearest-places body looks within, None for no bound, False for another body."""
    filters = body['query'].get('bool', {}).get('filter', [])
    if {'exists': {'field': 'center'}} not in filters or body['query']['bool'].get('must_not'):
        return False
    for clause in filters:
        if 'geo_distance' in clause:
            return int(clause['geo_distance']['distance'].rstrip('m'))
    return None


def nearest_bodies(client):
    return [body for index, body in client.searched
            if index == ALIASES['places'] and nearest_within(body) is not False]


def line(*coordinates):
    return {'type': 'MultiLineString', 'coordinates': [list(coordinates)]}


def street(name, *coordinates):
    return hit(name, sort=0.0, type='streets', geometry=line(*coordinates))


def bordered(name, sort, west, south, east, north):
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    return hit(name, sort=sort, type='places', geometry={'type': 'MultiPolygon', 'coordinates': [[ring]]})


def envelopes(body):
    return [clause['geo_shape']['geometry']['shape']
            for clause in body['query']['bool']['filter'][0]['bool']['should'] if 'geo_shape' in clause]


class TestLookUp:
    def test_the_house_and_its_distance(self):
        client = FakeClient(house=hit('Długa 1', sort=12.34))
        [(found, distance, accuracy)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Długa 1'
        assert distance == accuracy == 12.34
        assert client.msearched is None

    def test_the_house_within_the_radius_nearest_first(self):
        client = FakeClient()
        look_up(client, ALIASES, 19.0, 50.0, 40)
        index, body = client.searched[0]
        assert index == 'test-addresses'
        assert body['query']['bool']['filter'][0]['geo_distance']['distance'] == '40m'
        assert body['sort'][0]['_geo_distance']['center'] == {'lon': 19.0, 'lat': 50.0}
        assert body['size'] == 1

    def test_no_house_the_nearest_street_by_its_line(self):
        # the first is nearer by its centre, which is how the index sorts;
        # the second passes nearer the point
        client = FakeClient(streets=[
            street('Daleka', [18.999, 50.0006], [19.001, 50.0006]),
            street('Bliska', [18.990, 50.0002], [19.010, 50.0002]),
        ])
        [(found, distance, accuracy)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Bliska'
        assert distance == pytest.approx(0.0002 * NORTH, rel=1e-6)
        assert accuracy == UNKNOWN
        assert 'geometry' not in found['_source']

    def test_the_street_keeps_its_geometry_when_asked(self):
        client = FakeClient(streets=[street('Bliska', [18.99, 50.0002], [19.01, 50.0002])])
        [(found, _, _)] = look_up(client, ALIASES, 19.0, 50.0, 100, include_geometry=True)
        assert 'geometry' in found['_source']

    def test_the_streets_are_read_with_their_lines(self):
        client = FakeClient()
        look_up(client, ALIASES, 19.0, 50.0, 100, fields=['name'])
        header, body = client.msearched[0], client.msearched[1]
        assert header['index'] == 'test-streets'
        assert 'geometry' in body['_source']['includes']
        assert body['size'] == STREETS_READ
        assert [box['type'] for box in envelopes(body)] == ['envelope']

    def test_across_the_180th_meridian_both_sides_are_asked(self):
        client = FakeClient()
        look_up(client, ALIASES, 179.9995, -16.8, 100)
        assert len(envelopes(client.msearched[1])) == 2

    def test_a_street_in_the_corner_of_the_box_is_too_far(self):
        # within the envelope, 0.0012° east and 0.0008° north: 86 m across and
        # 89 m up, 124 m away
        client = FakeClient(streets=[street('Narożna', [19.0012, 50.0008], [19.0012, 50.00085])],
                            holding=hit('Testowo', type='places'))
        [(found, distance, accuracy)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Testowo'

    def test_a_step_at_a_time(self):
        # nothing within 100 m; within 300 m an avenue 110 m north, out of
        # the 100 m box, and a lane in that box's corner, 124 m off
        avenue = street('Aleja', [18.9, 50.00099], [19.1, 50.00099])
        lane = street('Zaułek', [19.0012, 50.0008], [19.0012, 50.00085])
        client = FakeClient(streets=[lane], later=[[lane, avenue]])
        [(found, distance, accuracy)] = look_up(client, ALIASES, 19.0, 50.0, 1000)
        assert found['_source']['name'] == 'Aleja'
        assert distance == pytest.approx(0.00099 * NORTH, rel=1e-6)
        [(index, body)] = client.searched[1:]
        assert index == 'test-streets'
        assert envelopes(body) == boxes_around(19.0, 50.0, 300)
        assert envelopes(client.msearched[1]) == boxes_around(19.0, 50.0, 100)

    def test_no_street_in_any_step_the_place(self):
        client = FakeClient(holding=hit('Testowo', type='places'), later=[[], []])
        [(found, _, _)] = look_up(client, ALIASES, 19.0, 50.0, 1000)
        assert found['_source']['name'] == 'Testowo'
        assert [body['query']['bool']['filter'][0]['bool']['should'][0]['geo_shape']['geometry']['shape']
                for _, body in client.searched[1:]] == [boxes_around(19.0, 50.0, 300)[0],
                                                        boxes_around(19.0, 50.0, 1000)[0]]

    def test_no_street_the_place_that_holds_the_point(self):
        client = FakeClient(holding=hit('Testowo', type='places'), places=[hit('Kolonia', sort=700.0)])
        [(found, distance, accuracy)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Testowo'
        assert distance == 0.0
        assert accuracy == UNKNOWN

    def test_no_border_holds_it_the_nearest_place(self):
        client = FakeClient(places=[hit('Kolonia', sort=714.7)])
        [(found, distance, accuracy)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Kolonia'
        assert distance == 714.7
        assert accuracy == UNKNOWN

    def test_a_town_by_its_border_before_a_village_by_its_point(self):
        # the town's centre is 3 km off, its border 1 km: nearer than the village
        town = bordered('Miasto', 3000.0, 19.01 + 1000 / EAST_AT_50, 49.98, 19.1, 50.02)
        town['_source']['geometry']['coordinates'][0][0] = [
            [19.0 + 1000 / EAST_AT_50, 49.98], [19.1, 49.98], [19.1, 50.02],
            [19.0 + 1000 / EAST_AT_50, 50.02], [19.0 + 1000 / EAST_AT_50, 49.98]]
        client = FakeClient(places=[town, hit('Wieś', sort=4000.0)])
        [(found, distance, accuracy)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Miasto'
        assert distance == pytest.approx(1000.0, abs=0.5)
        assert 'geometry' not in found['_source']

    def test_the_places_are_read_with_their_borders(self):
        client = FakeClient()
        look_up(client, ALIASES, 19.0, 50.0, 100)
        body = nearest_bodies(client)[0]
        assert body['size'] == PLACES_READ
        assert body['_source'] == {'excludes': ['postcodes']}

    def test_the_nearest_places_a_step_at_a_time(self):
        # nothing within 5 km nor 50 km: a hamlet 60 km off
        client = FakeClient(places=[hit('Pustkowie', sort=60000.0)], places_beyond=50000)
        [(found, distance, _)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert (found['_source']['name'], distance) == ('Pustkowie', 60000.0)
        assert [nearest_within(body) for body in nearest_bodies(client)] == [5000, 50000, 500000]

    def test_the_last_step_unbounded(self):
        client = FakeClient(places=[hit('Daleko', sort=900000.0)], places_beyond=10 ** 9)
        [(found, _, _)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Daleko'
        assert [nearest_within(body) for body in nearest_bodies(client)] == [5000, 50000, 500000, None]

    def test_no_nearest_places_asked_where_a_street_or_a_border_answers(self):
        for client in (FakeClient(streets=[street('Bliska', [18.99, 50.0002], [19.01, 50.0002])]),
                       FakeClient(holding=hit('Testowo', type='places'))):
            look_up(client, ALIASES, 19.0, 50.0, 100)
            assert nearest_bodies(client) == []

    def test_at_sea_nothing(self):
        client = FakeClient(places=[hit('Kolonia', sort=50000.0)], land=False)
        assert look_up(client, ALIASES, 19.0, 50.0, 100) == []

    def test_on_land_of_a_country_or_a_division_of_one(self):
        client = FakeClient()
        look_up(client, ALIASES, 19.0, 50.0, 100)
        assert client.msearched[4]['index'] == 'test-countries,test-country-subareas'

    def test_the_twin_of_a_district_is_a_place_here(self):
        # search leaves it out for its district, which is not asked here
        client = FakeClient()
        look_up(client, ALIASES, 19.0, 50.0, 100)
        for body in (client.msearched[3], nearest_bodies(client)[0]):
            assert 'must_not' not in body['query'].get('bool', {})

    def test_streets_are_read_a_page_at_a_time(self):
        # a full page of lanes in the corners of the box, and on the next
        # page the street that passes 22 m off
        corner = [street('Narożna {}'.format(n), [19.0012, 50.0008], [19.0012, 50.00085])
                  for n in range(STREETS_READ)]
        for n, lane in enumerate(corner):
            lane['sort'] = [float(n), lane['_source']['name'], n]
        client = FakeClient(streets=corner, later=[[street('Bliska', [18.99, 50.0002], [19.01, 50.0002])]])
        [(found, distance, _)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Bliska'
        [(index, body)] = client.searched[1:]
        assert index == 'test-streets'
        assert body['search_after'] == [99.0, 'Narożna 99', 99]

    def test_a_border_nearer_than_the_ten_nearest_centres(self):
        # ten hamlets 2.5 km and more; a town's border 1 km off, its centre
        # too far to be among them
        hamlets = [hit('Przysiółek {}'.format(n), sort=2500.0 + n) for n in range(PLACES_READ)]
        town = bordered('Miasto', 6000.0, 0, 0, 0, 0)
        town['_source']['geometry']['coordinates'][0][0] = [
            [19.0 + 1000 / EAST_AT_50, 49.98], [19.2, 49.98], [19.2, 50.02],
            [19.0 + 1000 / EAST_AT_50, 50.02], [19.0 + 1000 / EAST_AT_50, 49.98]]
        client = FakeClient(places=hamlets, later=[[town]])
        [(found, distance, _)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Miasto'
        assert distance == pytest.approx(1000.0, abs=0.5)
        index, body = client.searched[-1]
        assert index == 'test-places'
        assert envelopes(body) == boxes_around(19.0, 50.0, 2500.0)

    def test_no_border_nearer_the_nearest_point(self):
        client = FakeClient(places=[hit('Kolonia', sort=714.7)], later=[[]])
        [(found, distance, _)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert (found['_source']['name'], distance) == ('Kolonia', 714.7)

    @pytest.mark.parametrize('areas, name', [
        ([('Miasto', 0.0), ('Wieś', 3.0)], 'Wieś'),            # 0: a border that would not project
        ([('Miasto', 'Infinity'), ('Wieś', 3.0)], 'Wieś'),     # no area, sorted last
        ([('Wieś', 3.0), ('Miasto', 80.0)], 'Wieś'),
        ([('Miasto', 0.0), ('Gmina', 0.0)], 'Miasto'),         # none known: the first
    ])
    def test_the_smallest_whose_area_is_known(self, areas, name):
        client = FakeClient()
        client.responses[1] = answer(*[hit(place, sort=area, type='places') for place, area in areas])
        [(found, distance, _)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert (found['_source']['name'], distance) == (name, 0.0)

    def test_the_smallest_place_that_holds_it(self):
        client = FakeClient()
        look_up(client, ALIASES, 19.0, 50.0, 100)
        assert client.msearched[2]['index'] == 'test-places'
        assert client.msearched[3]['sort'][0] == {'area': {'order': 'asc', 'missing': '_last'}}
        assert client.msearched[3]['size'] == HOLDING_READ


class TestAFailedIndex:
    """What failed to answer may have been what is there: no answer, rather than a wrong one."""

    @pytest.mark.parametrize('failed', [0, 1, 2])
    def test_a_part_of_the_msearch(self, failed):
        client = FakeClient(places=[hit('Kolonia', sort=700.0)])
        client.responses[failed] = {'error': {'type': 'es_rejected_execution_exception'}, 'status': 429}
        with pytest.raises(IndexFailed):
            look_up(client, ALIASES, 19.0, 50.0, 100)

    @pytest.mark.parametrize('failed', [1, 2])
    def test_a_part_that_could_not_change_a_street(self, failed):
        client = FakeClient(streets=[street('Bliska', [18.99, 50.0002], [19.01, 50.0002])])
        client.responses[failed] = {'error': {'type': 'circuit_breaking_exception'}, 'status': 429}
        [(found, _, _)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Bliska'

    @pytest.mark.parametrize('failed', [2])
    def test_a_part_that_could_not_change_the_place_holding_it(self, failed):
        client = FakeClient(holding=hit('Testowo', type='places'))
        client.responses[failed] = {'error': {'type': 'circuit_breaking_exception'}, 'status': 429}
        [(found, _, _)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert found['_source']['name'] == 'Testowo'

    @pytest.mark.parametrize('failed', [0, 1, 2])
    def test_a_shard_of_a_part(self, failed):
        # answered 200, with what the other shards found
        client = FakeClient(places=[hit('Kolonia', sort=700.0)])
        client.responses[failed]['_shards'] = {'total': 5, 'successful': 4, 'failed': 1}
        with pytest.raises(IndexFailed):
            look_up(client, ALIASES, 19.0, 50.0, 100)

    def test_a_shard_of_the_house_search(self):
        class Client(FakeClient):
            def search(self, index, body, ignore_unavailable):
                return dict(super().search(index, body, ignore_unavailable),
                            _shards={'total': 5, 'successful': 4, 'failed': 1})
        with pytest.raises(IndexFailed):
            look_up(Client(holding=hit('Testowo', type='places')), ALIASES, 19.0, 50.0, 100)

    def test_out_of_time(self):
        client = FakeClient(places=[hit('Kolonia', sort=700.0)])
        client.responses[2]['timed_out'] = True
        with pytest.raises(IndexFailed):
            look_up(client, ALIASES, 19.0, 50.0, 100)

    @pytest.mark.parametrize('call', ['search', 'msearch'])
    def test_a_request_rejected(self, call):
        from opensearchpy.exceptions import ConnectionError, TransportError

        class Client(FakeClient):
            def search(self, index, body, ignore_unavailable):
                if call == 'search':
                    raise TransportError(429, 'es_rejected_execution_exception')
                return super().search(index, body, ignore_unavailable)

            def msearch(self, body):
                raise ConnectionError('N/A', 'connection refused', None)

        with pytest.raises(IndexFailed):
            look_up(Client(), ALIASES, 19.0, 50.0, 100)

    def test_a_page_rejected(self):
        from opensearchpy.exceptions import TransportError

        full = [street('Narożna {}'.format(n), [19.0012, 50.0008], [19.0012, 50.00085])
                for n in range(STREETS_READ)]

        class Client(FakeClient):
            def search(self, index, body, ignore_unavailable):
                if 'search_after' in body:
                    raise TransportError(503, 'unavailable')
                return super().search(index, body, ignore_unavailable)

        with pytest.raises(IndexFailed):
            look_up(Client(streets=full), ALIASES, 19.0, 50.0, 100)

    def test_a_shard_of_the_nearest_places(self):
        class Client(FakeClient):
            def search(self, index, body, ignore_unavailable):
                found = super().search(index, body, ignore_unavailable)
                if nearest_within(body) is not False:
                    found['_shards'] = {'total': 5, 'successful': 4, 'failed': 1}
                return found
        with pytest.raises(IndexFailed):
            look_up(Client(places=[hit('Kolonia', sort=700.0)]), ALIASES, 19.0, 50.0, 100)

    def test_more_in_a_box_than_is_read(self, monkeypatch):
        from django_osm_locations.api import reverse as module
        monkeypatch.setattr(module, 'MOST_READ', 2 * STREETS_READ)
        full = [street('Narożna {}'.format(n), [19.0012, 50.0008], [19.0012, 50.00085])
                for n in range(STREETS_READ)]
        client = FakeClient(streets=full, later=[full, full])
        with pytest.raises(TooMuchToRead):
            look_up(client, ALIASES, 19.0, 50.0, 100)

    def test_too_much_says_so(self, monkeypatch):
        from rest_framework.test import APIRequestFactory

        from django_osm_locations.api import views

        def too_much(*args, **kwargs):
            raise TooMuchToRead('more than 2000 in the box round the point')

        monkeypatch.setattr(views, 'look_up', too_much)
        monkeypatch.setattr(views, 'get_client', lambda: None)
        response = views.ReverseView.as_view()(APIRequestFactory().get('/api/reverse/', {'point': '19.0,50.0'}))
        assert response.status_code == 503
        assert '2000' in response.data['detail']

    def test_answers_missing(self):
        client = FakeClient()
        client.responses = client.responses[:2]
        with pytest.raises(IndexFailed):
            look_up(client, ALIASES, 19.0, 50.0, 100)

    def test_the_view_says_so(self, monkeypatch, settings):
        from rest_framework.test import APIRequestFactory

        from django_osm_locations.api import views

        def failing(*args, **kwargs):
            raise IndexFailed({'type': 'search_phase_execution_exception'})

        monkeypatch.setattr(views, 'look_up', failing)
        monkeypatch.setattr(views, 'get_client', lambda: None)
        request = APIRequestFactory().get('/api/reverse/', {'point': '19.0,50.0'})
        response = views.ReverseView.as_view()(request)
        assert response.status_code == 503
        assert response.data['detail']


class TestAPlaceWithNoCentre:
    def test_is_not_measured(self):
        # OpenSearch sorts a document with no centre at "Infinity"
        client = FakeClient(places=[hit('Nigdzie', sort='Infinity'), hit('Kolonia', sort=714.7)])
        [(found, distance, _)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert (found['_source']['name'], distance) == ('Kolonia', 714.7)

    def test_nor_asked_for(self):
        client = FakeClient()
        look_up(client, ALIASES, 19.0, 50.0, 100)
        assert nearest_bodies(client)[0]['query'] == {'bool': {'filter': [
            {'exists': {'field': 'center'}},
            {'geo_distance': {'distance': '5000m', 'center': {'lon': 19.0, 'lat': 50.0}}}]}}


class TestTime:
    def test_every_search_is_given_the_time_search_is(self, settings):
        settings.LOCATIONS_SEARCH_TIMEOUT = '1500ms'
        client = FakeClient(places=[hit('Kolonia', sort=700.0)])
        look_up(client, ALIASES, 19.0, 50.0, 1000)
        bodies = [body for _, body in client.searched] + client.msearched[1::2]
        # the house, two more street steps, the nearest places, the bordered, and the msearch's three
        assert len(bodies) == 1 + 2 + 1 + 1 + 3
        assert all(body['timeout'] == '1500ms' for body in bodies)

    def test_none_when_none_is_set(self, settings):
        settings.LOCATIONS_SEARCH_TIMEOUT = None
        client = FakeClient()
        look_up(client, ALIASES, 19.0, 50.0, 100)
        assert 'timeout' not in client.searched[0][1]


class TestAStreetWithNoLine:
    """Its geometry refused by the index: only its centre is there to find it by."""

    def test_asked_for_by_its_centre(self):
        client = FakeClient()
        look_up(client, ALIASES, 19.0, 50.0, 100)
        [unshaped] = [clause for clause in client.msearched[1]['query']['bool']['filter'][0]['bool']['should']
                      if 'bool' in clause]
        assert unshaped['bool']['must_not'] == [{'exists': {'field': 'geometry'}}]
        assert unshaped['bool']['filter'][0]['geo_distance']['distance'] == '100m'

    def test_measured_by_its_centre(self):
        client = FakeClient(streets=[hit('Bez Linii', sort=40.0, type='streets'),
                                     street('Daleka', [18.99, 50.0006], [19.01, 50.0006])])
        [(found, distance, _)] = look_up(client, ALIASES, 19.0, 50.0, 100)
        assert (found['_source']['name'], distance) == ('Bez Linii', 40.0)


def square_border(west, south, east, north, hole=None):
    rings = [[[west, south], [east, south], [east, north], [west, north], [west, south]]]
    if hole:
        w, so, e, n = hole
        rings.append([[w, so], [w, n], [e, n], [e, so], [w, so]])
    return {'type': 'Polygon', 'coordinates': rings}


class TestInside:
    def test_a_square(self):
        border = square_border(19.0, 50.0, 19.1, 50.1)
        assert inside(19.05, 50.05, border)
        assert not inside(19.15, 50.05, border)
        assert not inside(19.05, 49.95, border)

    def test_a_hole(self):
        border = square_border(19.0, 50.0, 19.1, 50.1, hole=(19.04, 50.04, 19.06, 50.06))
        assert not inside(19.05, 50.05, border)
        assert inside(19.02, 50.02, border)

    def test_of_several(self):
        border = {'type': 'MultiPolygon', 'coordinates': [square_border(19.0, 50.0, 19.1, 50.1)['coordinates'],
                                                          square_border(20.0, 50.0, 20.1, 50.1)['coordinates']]}
        assert inside(20.05, 50.05, border) and inside(19.05, 50.05, border)
        assert not inside(19.5, 50.05, border)

    def test_across_the_180th_meridian(self):
        border = square_border(179.9, -17.0, 180.0, -16.5)
        border['coordinates'][0][1:3] = [[-179.9, -17.0], [-179.9, -16.5]]
        assert inside(-179.95, -16.8, border) and inside(179.95, -16.8, border)
        assert not inside(179.8, -16.8, border)

    def test_not_a_polygon(self):
        assert not inside(19.0, 50.0, None)
        assert not inside(19.0, 50.0, {'type': 'LineString', 'coordinates': [[18, 50], [20, 50]]})


def langeland():
    held = hit('Langeland', sort=284.0, type='places')
    held.update({'_id': '17', '_index': 'test-places-dk-1'})
    return held


def village(name, sort, lon, lat):
    return hit(name, sort=sort, type='places', center={'lon': lon, 'lat': lat})


class TestAVillageInTheBorder:
    """A municipality drawn as one place, and its villages as points: Bagenkop in Langeland."""

    BORDER = square_border(10.6, 54.7, 10.9, 55.1)

    def test_within_a_kilometre_the_village(self):
        client = FakeClient(holding=langeland(), villages=[village('Bagenkop', 150.0, 10.67, 54.75)],
                            border=self.BORDER)
        [(found, distance, accuracy)] = look_up(client, ALIASES, 10.668, 54.75, 100)
        assert (found['_source']['name'], distance, accuracy) == ('Bagenkop', 150.0, UNKNOWN)

    def test_none_near_the_border(self):
        client = FakeClient(holding=langeland(), border=self.BORDER)
        [(found, distance, _)] = look_up(client, ALIASES, 10.668, 54.75, 100)
        assert (found['_source']['name'], distance) == ('Langeland', 0.0)
        # the borders are read only for a village to test
        assert not any(body.get('_source') == ['geometry'] for _, body in client.searched)

    def test_one_outside_the_border_does_not_count(self):
        # across the water, in the next municipality
        client = FakeClient(holding=langeland(), villages=[village('Marstal', 900.0, 10.55, 54.75)],
                            border=self.BORDER)
        [(found, _, _)] = look_up(client, ALIASES, 10.605, 54.75, 100)
        assert found['_source']['name'] == 'Langeland'

    def test_the_nearest_inside(self):
        client = FakeClient(holding=langeland(), border=self.BORDER, villages=[
            village('Marstal', 300.0, 10.55, 54.75), village('Bagenkop', 700.0, 10.62, 54.75)])
        [(found, distance, _)] = look_up(client, ALIASES, 10.605, 54.75, 100)
        assert (found['_source']['name'], distance) == ('Bagenkop', 700.0)

    def test_asked_within_a_kilometre_drawn_as_points(self):
        client = FakeClient(holding=langeland(), border=self.BORDER)
        look_up(client, ALIASES, 10.668, 54.75, 100)
        [body] = [body for index, body in client.searched
                  if body['query'].get('bool', {}).get('must_not') == [{'exists': {'field': 'geometry'}}]]
        assert {'geo_distance': {'distance': '{}m'.format(VILLAGE_NEAR_M),
                                 'center': {'lon': 10.668, 'lat': 54.75}}} in body['query']['bool']['filter']

    def test_the_borders_within_the_kilometre(self):
        client = FakeClient(holding=langeland(), villages=[village('Bagenkop', 150.0, 10.67, 54.75)],
                            border=self.BORDER)
        look_up(client, ALIASES, 10.668, 54.75, 100)
        [(index, body)] = [(index, body) for index, body in client.searched if body.get('_source') == ['geometry']]
        assert index == 'test-places'
        assert envelopes(body) == boxes_around(10.668, 54.75, VILLAGE_NEAR_M)

    def test_a_hamlet_of_the_town_next_door_does_not_count(self):
        # the point is in Langeland, 30 m west of a town drawn in it; the
        # hamlet is in the town
        town = square_border(10.6684, 54.74, 10.69, 54.76)
        client = FakeClient(holding=langeland(), border=self.BORDER, other_borders=[town],
                            villages=[village('Osada', 900.0, 10.68, 54.75)])
        [(found, distance, _)] = look_up(client, ALIASES, 10.668, 54.75, 100)
        assert (found['_source']['name'], distance) == ('Langeland', 0.0)

    def test_one_in_a_border_that_holds_the_point_too_counts(self):
        # a parish round both the point and Bagenkop, which is not the smallest
        parish = square_border(10.5, 54.6, 11.0, 55.2)
        client = FakeClient(holding=langeland(), border=self.BORDER, other_borders=[parish],
                            villages=[village('Bagenkop', 150.0, 10.67, 54.75)])
        [(found, _, _)] = look_up(client, ALIASES, 10.668, 54.75, 100)
        assert found['_source']['name'] == 'Bagenkop'

    def test_none_where_the_border_is_not_read(self):
        client = FakeClient(holding=langeland(), villages=[village('Bagenkop', 150.0, 10.67, 54.75)])
        [(found, _, _)] = look_up(client, ALIASES, 10.668, 54.75, 100)
        assert found['_source']['name'] == 'Langeland'

    def test_its_centre_read_whatever_fields_are_asked(self):
        client = FakeClient(holding=langeland(), border=self.BORDER)
        look_up(client, ALIASES, 10.668, 54.75, 100, fields=['name'])
        [body] = [body for index, body in client.searched
                  if body['query'].get('bool', {}).get('must_not') == [{'exists': {'field': 'geometry'}}]]
        assert 'center' in body['_source']['includes']


class TestPartial:
    """Some shards failed: the answer is what the others found, and says so."""

    def test_the_house_and_a_word(self):
        class Client(FakeClient):
            def search(self, index, body, ignore_unavailable):
                return dict(super().search(index, body, ignore_unavailable),
                            _shards={'total': 5, 'successful': 4, 'failed': 1})
        partial = []
        [(found, _, _)] = look_up(Client(house=hit('Długa 1', sort=5.0)), ALIASES, 19.0, 50.0, 100,
                                  partial=partial)
        assert found['_source']['name'] == 'Długa 1'
        assert partial == ['1 of 5 shards failed']

    def test_out_of_time_still_fails(self):
        client = FakeClient(places=[hit('Kolonia', sort=700.0)])
        client.responses[2]['timed_out'] = True
        with pytest.raises(IndexFailed):
            look_up(client, ALIASES, 19.0, 50.0, 100, partial=[])

    def test_every_shard_failed_still_fails(self):
        client = FakeClient(holding=hit('Testowo', type='places'))
        client.responses[1]['_shards'] = {'total': 5, 'successful': 0, 'failed': 5}
        with pytest.raises(IndexFailed):
            look_up(client, ALIASES, 19.0, 50.0, 100, partial=[])

    @pytest.mark.parametrize('failed', [0, 1, 2])
    def test_a_part_of_the_msearch(self, failed):
        client = FakeClient(places=[hit('Kolonia', sort=700.0)])
        client.responses[failed]['_shards'] = {'total': 5, 'successful': 4, 'failed': 1}
        partial = []
        look_up(client, ALIASES, 19.0, 50.0, 100, partial=partial)
        assert partial

    def test_an_error_still_fails(self):
        client = FakeClient()
        client.responses[2] = {'error': {'type': 'es_rejected_execution_exception'}, 'status': 429}
        with pytest.raises(IndexFailed):
            look_up(client, ALIASES, 19.0, 50.0, 100, partial=[])

    def test_the_view_says_so(self, monkeypatch):
        from rest_framework.test import APIRequestFactory

        from django_osm_locations.api import views

        def some_shards(client, aliases, lon, lat, metres, fields, include_geometry, partial):
            partial.append('1 of 5 shards failed')
            return [(hit('Długa 1', sort=5.0), 5.0, 5.0)]

        monkeypatch.setattr(views, 'look_up', some_shards)
        monkeypatch.setattr(views, 'get_client', lambda: None)
        response = views.ReverseView.as_view()(APIRequestFactory().get('/api/reverse/', {'point': '19.0,50.0'}))
        assert response.status_code == 200
        assert response.data['partial'] is True
        assert response.data['results'][0]['name'] == 'Długa 1'

    def test_no_word_when_all_answered(self, monkeypatch):
        from rest_framework.test import APIRequestFactory

        from django_osm_locations.api import views

        monkeypatch.setattr(views, 'look_up', lambda *args, **kwargs: [])
        monkeypatch.setattr(views, 'get_client', lambda: None)
        response = views.ReverseView.as_view()(APIRequestFactory().get('/api/reverse/', {'point': '19.0,50.0'}))
        assert response.data == {'total': 0, 'results': []}
