"""
The settlement a street's addresses name: only one where the street is, and with the places it is in.

The cases are Sweden's, from se-2026-11-20 and se-2026-12-03. Its addresses name their post town.
Where the town was a point merged into its kommun, the nearest place left with its name was a
hamlet: Västerås's 981 streets went to a Västerås in Sollefteå, 408 km north, and took its county.
Where the town was a place of its own, a point inside Linköpings kommun, its streets took Linköping
alone and left out the kommun their houses are in: "Hovslagaregatan Linköpings kommun" found the
houses and not the street.
"""
import pytest
from django.contrib.gis.geos import LineString, MultiLineString, Point

from django_osm_locations.management.commands.locations_recalculate_denormalized_fields import (
    Command as Denorm,
)
from django_osm_locations.management.commands.locations_recalculate_slugs import (
    Command as Slugs,
)
from django_osm_locations.models import Address, Place, Street

pytestmark = pytest.mark.django_db

KOMMUN = ['Linköpings kommun', 'linkopings-kommun']
NEIGHBOUR = ['Norrköpings kommun', 'norrkopings-kommun']
TOWN = ['Linköping', 'linkoping']
# Linköping, near 58.4 degrees north
LON, LAT = 15.62, 58.41
# a kilometre north, and a kilometre east there
NORTH = 1 / 111.32
EAST = 1 / (111.32 * 0.5240)


def street(name='Hovslagaregatan', place=(KOMMUN,), lon=LON, lat=LAT):
    lines = MultiLineString(LineString((lon, lat), (lon + 0.001, lat)))
    return Street.objects.create(name=name, slug='street-{}'.format(Street.objects.count()),
                                 place=[list(p) for p in place], lines=lines,
                                 center=Point(lon + 0.0005, lat))


def house(on, settlement, number='8', place=(KOMMUN,)):
    return Address.objects.create(
        name='{} {}'.format(on.name, number), house_number=number, street_name=on.name,
        settlement_name=settlement, place=[list(p) for p in place],
        center=Point(on.center.x, on.center.y + 0.0002))


def town(name, slug, lon, lat, place=()):
    return Place.objects.create(name=name, slug=slug, center=Point(lon, lat),
                                place=[list(p) for p in place])


def vote():
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(Denorm.get_sql_for_street_settlement_from_addresses(),
                       [Denorm.ADDRESS_MATCH_METRES, Denorm.NEAREST_PLACE_KM * 1000])


class TestInAPlaceOnlyASettlementInIt:
    """A street its border pass put in a place takes that place, or one inside it, at any distance."""

    def test_a_namesake_hundreds_of_km_off_is_not_taken(self):
        """Västerås's streets went to a Västerås in Sollefteå, 408 km north."""
        vasteras_kommun = ['Västerås kommun', 'vasteras-kommun']
        s = street('Östra Ringvägen', place=[vasteras_kommun], lon=16.555, lat=59.614)
        house(s, 'Västerås', place=[vasteras_kommun])
        town('Västerås', 'vasteras-solleftea-kommun', 17.184, 63.272,
             place=[['Sollefteå kommun', 'solleftea-kommun']])

        vote()

        s.refresh_from_db()
        assert s.place == [vasteras_kommun]

    def test_a_namesake_in_the_next_kommun_is_not_taken_however_near(self):
        """Its houses are in the street's kommun, by the same borders, and would not find it."""
        s = street()
        house(s, 'Linköping')
        town(*TOWN, LON + 5 * EAST, LAT, place=[NEIGHBOUR])

        vote()

        s.refresh_from_db()
        assert s.place == [KOMMUN]

    def test_a_settlement_in_its_kommun_is_taken_at_any_distance(self):
        s = street()
        house(s, 'Linköping')
        town(*TOWN, LON, LAT + (Denorm.NEAREST_PLACE_KM + 15) * NORTH, place=[KOMMUN])

        vote()

        s.refresh_from_db()
        assert s.place == [KOMMUN, TOWN]

    def test_the_nearer_of_two_in_its_kommun(self):
        s = street()
        house(s, 'Linköping')
        town('Linköping', 'linkoping-far', LON, LAT + 20 * NORTH, place=[KOMMUN])
        town('Linköping', 'linkoping-near', LON + 15 * EAST, LAT, place=[KOMMUN])

        vote()

        s.refresh_from_db()
        assert s.place[-1] == ['Linköping', 'linkoping-near']

    def test_the_place_it_is_in(self):
        """Addresses in Kraków name Kraków, the place whose border holds the street."""
        krakow = ['Kraków', 'krakow']
        s = street('Floriańska', place=[krakow])
        house(s, 'Kraków', place=[krakow])
        town(*krakow, LON + 0.01, LAT)

        vote()

        s.refresh_from_db()
        assert s.place == [krakow]

    def test_the_smallest_place_it_is_in_decides(self):
        """
        In a town with a border of its own, the hamlet of the name in that town, not the nearer
        one elsewhere in the kommun.
        """
        s = street(place=[KOMMUN, TOWN])
        house(s, 'Hjulsbro', place=[KOMMUN, TOWN])
        town('Hjulsbro', 'hjulsbro-kommun', LON + 1 * EAST, LAT, place=[KOMMUN])
        town('Hjulsbro', 'hjulsbro', LON + 3 * EAST, LAT, place=[KOMMUN, TOWN])

        vote()

        s.refresh_from_db()
        assert s.place == [KOMMUN, TOWN, ['Hjulsbro', 'hjulsbro']]


class TestInNoPlaceOnlyASettlementInReach:
    """A street no border holds takes the nearest namesake within NEAREST_PLACE_KM."""

    def test_a_namesake_just_out_of_reach_is_not_taken(self):
        s = street(place=())
        house(s, 'Linköping', place=())
        town(*TOWN, LON, LAT + (Denorm.NEAREST_PLACE_KM + 1) * NORTH)

        vote()

        s.refresh_from_db()
        assert not s.place

    def test_a_namesake_just_in_reach_is(self):
        s = street(place=())
        house(s, 'Linköping', place=())
        town(*TOWN, LON, LAT + (Denorm.NEAREST_PLACE_KM - 1) * NORTH, place=[KOMMUN])

        vote()

        s.refresh_from_db()
        assert s.place == [KOMMUN, TOWN]

    def test_the_old_placeholder_is_no_place(self):
        s = street(place=[['', '']])
        house(s, 'Linköping', place=())
        town(*TOWN, LON + 0.01, LAT)

        vote()

        s.refresh_from_db()
        assert s.place == [TOWN]

    def test_the_nearest_is_nearest_in_km_not_in_degrees(self):
        """
        At 58 degrees a degree east is about half as long as one north: 15 km east is 0.26 degrees,
        20 km north 0.18, and by degrees the further one won.
        """
        s = street(place=())
        house(s, 'Linköping', place=())
        town('Linköping', 'linkoping-north', LON, LAT + 20 * NORTH)
        town('Linköping', 'linkoping-east', LON + 15 * EAST, LAT)

        vote()

        s.refresh_from_db()
        assert s.place[-1] == ['Linköping', 'linkoping-east']


class TestACityThatIsItsRegionsSeat:
    """
    London is a point in the City of Westminster and the seat of Greater London, whose boroughs are
    the places, and the addresses of every borough name London. In gb-2026-12-05 a street in
    Southwark kept Southwark alone, and "Barry Road London" found it outside London.
    """

    REGION = ['Greater London', 'greater-london']
    BOROUGH = ['London Borough of Southwark', 'london-borough-of-southwark']
    WESTMINSTER = ['City of Westminster', 'city-of-westminster']
    LONDON = ['London', 'london']
    NODE = 107775

    def region(self, seat_node=NODE, around=0.5, slug='greater-london'):
        from django.contrib.gis.geos import MultiPolygon, Polygon

        from django_osm_locations.models import CountrySubarea

        box = Polygon.from_bbox((LON - around, LAT - around, LON + around, LAT + around))
        return CountrySubarea.objects.create(
            name=self.REGION[0], slug=slug, border=MultiPolygon(box), center=Point(LON, LAT),
            seat=Point(LON + 0.02, LAT), seat_osm_node_id=seat_node)

    def place(self, pair, lon=LON, lat=LAT, region=REGION, **fields):
        return Place.objects.create(name=pair[0], slug=pair[1], center=Point(lon, lat),
                                    countrysubarea=[list(region)], **fields)

    def london(self, **fields):
        fields.setdefault('place', [self.WESTMINSTER])
        return Place.objects.create(name='London', slug='london', center=Point(LON + 0.02, LAT),
                                    node_osm_id=self.NODE, **fields)

    def borough_street(self):
        self.place(self.BOROUGH)
        s = street('Barry Road', place=[self.BOROUGH])
        house(s, 'London', place=[self.BOROUGH])
        return s

    def test_a_street_in_a_borough_takes_london_after_its_borough(self):
        self.region()
        self.london()
        s = self.borough_street()

        vote()

        s.refresh_from_db()
        assert s.place == [self.BOROUGH, self.LONDON]

    def test_its_borough_stays_first_for_its_slug(self):
        self.region()
        self.london()
        s = self.borough_street()

        vote()

        s.refresh_from_db()
        assert Slugs._ancestry_qualifier(s, 'place') == self.BOROUGH[1]

    def test_a_street_in_the_borough_holding_the_city_is_as_before(self):
        self.region()
        self.london()
        self.place(self.WESTMINSTER)
        s = street('Bow Lane', place=[self.WESTMINSTER])
        house(s, 'London', place=[self.WESTMINSTER])

        vote()

        s.refresh_from_db()
        assert s.place == [self.WESTMINSTER, self.LONDON]

    def test_not_a_city_that_is_a_places_seat(self):
        """Stockholm is the seat of Stockholms kommun: Huddinge's post town, not Huddinge's city."""
        self.region()
        self.london()
        self.place(self.WESTMINSTER, seat_osm_node_id=self.NODE)
        s = self.borough_street()

        vote()

        s.refresh_from_db()
        assert s.place == [self.BOROUGH]

    def test_not_the_town_a_place_is_labelled_by(self):
        """Malmö is Malmö kommun's centre, and the kommune need not name it its admin_centre."""
        from django.contrib.gis.geos import MultiPolygon, Polygon

        self.region()
        self.london()
        self.place(self.WESTMINSTER, lon=LON + 0.02, border=MultiPolygon(Polygon.from_bbox(
            (LON - 0.1, LAT - 0.1, LON + 0.1, LAT + 0.1))))
        s = self.borough_street()

        vote()

        s.refresh_from_db()
        assert s.place == [self.BOROUGH]

    def test_not_a_seat_outside_its_region(self):
        """Powiat krakowski's seat is Kraków, which it surrounds and leaves out."""
        self.region(around=0.01)
        self.london()
        s = self.borough_street()

        vote()

        s.refresh_from_db()
        assert s.place == [self.BOROUGH]

    def test_not_a_city_with_a_border(self):
        """Its border says where it is, and the street is not in it."""
        from django.contrib.gis.geos import MultiPolygon, Polygon

        self.region()
        self.london(border=MultiPolygon(Polygon.from_bbox((LON + 0.01, LAT - 0.01, LON + 0.03, LAT + 0.01))))
        s = self.borough_street()

        vote()

        s.refresh_from_db()
        assert s.place == [self.BOROUGH]

    def test_only_the_seat_of_the_smallest_region(self):
        """England's seat is London too, and a street of Surrey naming London is in Surrey."""
        self.region()
        self.london()
        surrey = ['Surrey', 'surrey']
        self.place(self.BOROUGH, region=surrey)
        s = street('Barry Road', place=[self.BOROUGH])
        house(s, 'London', place=[self.BOROUGH])

        vote()

        s.refresh_from_db()
        assert s.place == [self.BOROUGH]

    def test_a_namesake_in_its_borough_still_comes_first(self):
        self.region()
        self.london()
        hamlet = ['London', 'london-southwark']
        Place.objects.create(name='London', slug=hamlet[1], center=Point(LON + 0.3, LAT),
                             place=[self.BOROUGH])
        s = self.borough_street()

        vote()

        s.refresh_from_db()
        assert s.place == [self.BOROUGH, hamlet]

    def test_a_street_in_no_place_is_as_before(self):
        """The nearest namesake in reach, with its own places: the City of London has no borough."""
        self.region()
        self.london()
        s = street('Bishopsgate', place=())
        house(s, 'London', place=())

        vote()

        s.refresh_from_db()
        assert s.place == [self.WESTMINSTER, self.LONDON]


class TestTheSettlementBringsItsPlaces:
    def test_the_town_comes_with_its_kommun(self):
        s = street()
        house(s, 'Linköping')
        town(*TOWN, LON + 0.01, LAT, place=[KOMMUN])

        vote()

        s.refresh_from_db()
        assert s.place == [KOMMUN, TOWN]

    def test_the_kommun_comes_first_as_containment_orders_it(self):
        """The slug reads the first pair, and before Linköping was a place of its own it was the kommun."""
        s = street()
        house(s, 'Linköping')
        town(*TOWN, LON + 0.01, LAT, place=[KOMMUN])

        vote()

        s.refresh_from_db()
        assert Slugs._ancestry_qualifier(s, 'place') == KOMMUN[1]

    def test_a_town_in_no_place_is_the_whole_of_it(self):
        s = street(place=())
        house(s, 'Linköping', place=())
        town(*TOWN, LON + 0.01, LAT)

        vote()

        s.refresh_from_db()
        assert s.place == [TOWN]

    def test_the_old_placeholder_adds_nothing(self):
        s = street(place=())
        house(s, 'Linköping', place=())
        town(*TOWN, LON + 0.01, LAT, place=[['', '']])

        vote()

        s.refresh_from_db()
        assert s.place == [TOWN]

    def test_its_houses_then_find_it_in_their_place(self):
        """
        A house links to the street of its name in its own place, read from the first pair: the
        kommun for both now, where the street's Linköping and the house's kommun never matched.
        """
        from django.db import connection

        s = street()
        h = house(s, 'Linköping')
        town(*TOWN, LON + 0.01, LAT, place=[KOMMUN])
        vote()
        s.refresh_from_db()
        assert h.street == []

        with connection.cursor() as cursor:
            cursor.execute(Denorm.get_sql_for_address_street_in_place())

        h.refresh_from_db()
        assert h.street == [[s.name, s.slug]]


AARHUS_KOMMUNE = ['Aarhus Kommune', 'aarhus-kommune']


class TestAPostTown:
    """
    Denmark's houses name their town as the post does: "Aarhus C", "Viby J",
    "Nykøbing F". 15% of its addresses gave a name no place has, and their
    streets took no town.
    """

    def test_a_postal_district_is_its_town(self):
        s = street('Frederiks Allé', place=[AARHUS_KOMMUNE], lon=10.19, lat=56.15)
        house(s, 'Aarhus C', place=[AARHUS_KOMMUNE])
        town('Aarhus', 'aarhus', 10.20, 56.16, place=[AARHUS_KOMMUNE])

        vote()

        s.refresh_from_db()
        assert s.place == [AARHUS_KOMMUNE, ['Aarhus', 'aarhus']]

    def test_a_word_cut_short_is_the_town_it_begins(self):
        """Nykøbing F is Nykøbing Falster, not Nykøbing Mors."""
        kommune = ['Guldborgsund Kommune', 'guldborgsund-kommune']
        s = street('Jernbanegade', place=[kommune], lon=11.87, lat=54.77)
        house(s, 'Nykøbing F', place=[kommune])
        town('Nykøbing Mors', 'nykobing-mors', 11.871, 54.771, place=[kommune])
        town('Nykøbing Falster', 'nykobing-falster', 11.88, 54.78, place=[kommune])

        vote()

        s.refresh_from_db()
        assert s.place == [kommune, ['Nykøbing Falster', 'nykobing-falster']]

    def test_a_whole_short_word_before_a_word_it_begins(self):
        """"Esbjerg Ø" is Esbjerg, though a hamlet Esbjerg Østerby is nearer."""
        kommune = ['Esbjerg Kommune', 'esbjerg-kommune']
        s = street('Kongensgade', place=[kommune], lon=8.45, lat=55.47)
        house(s, 'Esbjerg Ø', place=[kommune])
        town('Esbjerg Østerby', 'esbjerg-osterby', 8.451, 55.471, place=[kommune])
        town('Esbjerg', 'esbjerg', 8.46, 55.48, place=[kommune])

        vote()

        s.refresh_from_db()
        assert s.place == [kommune, ['Esbjerg', 'esbjerg']]

    def test_of_two_cut_short_the_nearer(self):
        """"Wola W." is Wola Wysoka a kilometre off, not Wola Wielka first by its letters."""
        gmina = ['gmina Wola', 'gmina-wola']
        s = street('Polna', place=[gmina], lon=20.0, lat=51.0)
        house(s, 'Wola W.', place=[gmina])
        town('Wola Wielka', 'wola-wielka', 20.0, 51.18, place=[gmina])
        town('Wola Wysoka', 'wola-wysoka', 20.0, 51.009, place=[gmina])

        vote()

        s.refresh_from_db()
        assert s.place == [gmina, ['Wola Wysoka', 'wola-wysoka']]

    def test_a_cut_short_match_elsewhere_does_not_hide_the_town(self):
        """An "Aarhus Nord" in another kommune is not where the street is; Aarhus is."""
        s = street('Frederiks Allé', place=[AARHUS_KOMMUNE], lon=10.19, lat=56.15)
        house(s, 'Aarhus N', place=[AARHUS_KOMMUNE])
        town('Aarhus Nord', 'aarhus-nord', 10.30, 56.30, place=[['Favrskov Kommune', 'favrskov-kommune']])
        town('Aarhus', 'aarhus', 10.20, 56.16, place=[AARHUS_KOMMUNE])

        vote()

        s.refresh_from_db()
        assert s.place == [AARHUS_KOMMUNE, ['Aarhus', 'aarhus']]

    def test_a_long_last_word_is_part_of_the_name(self):
        """Dąbrowa Górna is no Dąbrowa: only a word of three letters or fewer is dropped."""
        gmina = ['gmina Stąporków', 'gmina-staporkow']
        s = street('Leśna', place=[gmina], lon=20.6, lat=51.1)
        house(s, 'Dąbrowa Górna', place=[gmina])
        town('Dąbrowa', 'dabrowa', 20.61, 51.11, place=[gmina])

        vote()

        s.refresh_from_db()
        assert s.place == [gmina]

    def test_a_word_a_dot_cuts_short_is_not_dropped(self):
        """"Brzeg Dln." is Brzeg Dolny, which no prefix finds, and no Brzeg."""
        gmina = ['gmina Brzeg Dolny', 'gmina-brzeg-dolny']
        s = street('Leśna', place=[gmina], lon=16.7, lat=51.27)
        house(s, 'Brzeg Dln.', place=[gmina])
        town('Brzeg', 'brzeg', 16.71, 51.28, place=[gmina])

        vote()

        s.refresh_from_db()
        assert s.place == [gmina]

    def test_a_name_a_place_has_is_taken_as_it_is(self):
        kommune = ['Vallensbæk Kommune', 'vallensbaek-kommune']
        s = street('Strandesplanaden', place=[kommune], lon=12.39, lat=55.62)
        house(s, 'Vallensbæk Strand', place=[kommune])
        town('Vallensbæk', 'vallensbaek', 12.385, 55.625, place=[kommune])
        town('Vallensbæk Strand', 'vallensbaek-strand', 12.40, 55.61, place=[kommune])

        vote()

        s.refresh_from_db()
        assert s.place == [kommune, ['Vallensbæk Strand', 'vallensbaek-strand']]

    def test_a_name_with_no_town_in_it_is_no_town(self):
        s = street('Strandvejen', place=[AARHUS_KOMMUNE], lon=10.19, lat=56.15)
        house(s, 'Sønder Stenderup', place=[AARHUS_KOMMUNE])
        town('Sønder', 'sonder', 10.20, 56.16, place=[['Kolding Kommune', 'kolding-kommune']])

        vote()

        s.refresh_from_db()
        assert s.place == [AARHUS_KOMMUNE]


class TestAHouseInItsStreetsTown:
    """Frederiks Allé took Aarhus, and its houses were in Aarhus Kommune alone."""

    AARHUS = ['Aarhus', 'aarhus']

    def put(self):
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(Denorm.get_sql_for_address_in_its_streets_town())

    def on(self, s, said, place=(AARHUS_KOMMUNE,), number='8'):
        a = house(s, said, number=number, place=place)
        Address.objects.filter(pk=a.pk).update(street=[[s.name, s.slug]])
        return a

    def test_a_house_naming_the_town_takes_it(self):
        town('Aarhus', 'aarhus', LON, LAT, place=[AARHUS_KOMMUNE])
        s = street('Frederiks Allé', place=[AARHUS_KOMMUNE, self.AARHUS])
        a = self.on(s, 'Aarhus')

        self.put()

        a.refresh_from_db()
        assert a.place == [AARHUS_KOMMUNE, self.AARHUS]

    def test_and_naming_it_as_the_post_does(self):
        town('Aarhus', 'aarhus', LON, LAT, place=[AARHUS_KOMMUNE])
        s = street('Frederiks Allé', place=[AARHUS_KOMMUNE, self.AARHUS])
        a = self.on(s, 'Aarhus C')

        self.put()

        a.refresh_from_db()
        assert a.place == [AARHUS_KOMMUNE, self.AARHUS]

    def test_not_a_house_naming_another_village(self):
        """A road through two villages: the houses of the other stay out of the one it took."""
        town('Aarhus', 'aarhus', LON, LAT, place=[AARHUS_KOMMUNE])
        s = street('Frederiks Allé', place=[AARHUS_KOMMUNE, self.AARHUS])
        a = self.on(s, 'Lystrup')

        self.put()

        a.refresh_from_db()
        assert a.place == [AARHUS_KOMMUNE]

    def test_not_a_town_with_a_border(self):
        """A house outside a town with a border is not in it."""
        from django.contrib.gis.geos import MultiPolygon, Polygon

        Place.objects.create(name='Aarhus', slug='aarhus', center=Point(LON, LAT), place=[AARHUS_KOMMUNE],
                             border=MultiPolygon(Polygon(((LON, LAT), (LON + 0.01, LAT), (LON + 0.01, LAT + 0.01),
                                                          (LON, LAT + 0.01), (LON, LAT)))))
        s = street('Frederiks Allé', place=[AARHUS_KOMMUNE, self.AARHUS])
        a = self.on(s, 'Aarhus')

        self.put()

        a.refresh_from_db()
        assert a.place == [AARHUS_KOMMUNE]

    def test_a_house_in_a_place_inside_another(self):
        """A house holds its smallest place; the street, every place and the town."""
        gemeente, village, hamlet = ['G', 'g'], ['W', 'w'], ['H', 'h']
        town('H', 'h', LON, LAT, place=[gemeente, village])
        s = street('Dorpsstraat', place=[gemeente, village, hamlet])
        inside = self.on(s, 'H', place=[village], number='1')
        outside = self.on(s, 'H', place=[gemeente], number='2')

        self.put()

        inside.refresh_from_db()
        outside.refresh_from_db()
        assert inside.place == [village, hamlet]
        assert outside.place == [gemeente]

    def test_not_the_seat_its_street_took_for_its_borough(self):
        """London is a point in Westminster: a house in Southwark is not in it, though its street takes it."""
        westminster, southwark, london = (['City of Westminster', 'westminster'], ['Southwark', 'southwark'],
                                          ['London', 'london'])
        town('London', 'london', LON, LAT, place=[westminster])
        s = street('Barry Road', place=[southwark, london])
        a = self.on(s, 'London', place=[southwark])

        self.put()

        a.refresh_from_db()
        assert a.place == [southwark]

    def test_not_from_a_street_in_another_place(self):
        """Nothing a house is in is taken from it."""
        town('Norrköping', 'norrkoping', LON, LAT, place=[NEIGHBOUR])
        s = street('Frederiks Allé', place=[NEIGHBOUR, ['Norrköping', 'norrkoping']])
        a = self.on(s, 'Norrköping', place=[KOMMUN])

        self.put()

        a.refresh_from_db()
        assert a.place == [KOMMUN]

    def test_once(self):
        town('Aarhus', 'aarhus', LON, LAT, place=[AARHUS_KOMMUNE])
        s = street('Frederiks Allé', place=[AARHUS_KOMMUNE, self.AARHUS])
        a = self.on(s, 'Aarhus')

        self.put()
        self.put()

        a.refresh_from_db()
        assert a.place == [AARHUS_KOMMUNE, self.AARHUS]



class TestATownAndItsKommuneShareAPoint:
    """The kommune's centre is its town's node: of two at one distance, the point."""

    def test_a_hamlet_is_qualified_by_the_town(self):
        from django.contrib.gis.geos import MultiPolygon, Polygon

        square = MultiPolygon(Polygon(((10.0, 56.0), (10.4, 56.0), (10.4, 56.3), (10.0, 56.3), (10.0, 56.0))))
        Place.objects.create(name='Aarhus Kommune', slug='aarhus-kommune', center=Point(10.2, 56.15),
                             border=square, population=367095)
        Place.objects.create(name='Aarhus', slug='aarhus', center=Point(10.2, 56.15), population=290598,
                             place=[AARHUS_KOMMUNE])
        hamlet = Place.objects.create(name='Lystrup', slug='lystrup', center=Point(10.24, 56.23),
                                      place=[AARHUS_KOMMUNE])

        assert Slugs._nearest_qualifier(hamlet, Place) == 'aarhus'


    def test_a_placeless_street_keeps_the_kommune(self):
        """Taken alone, the town would leave the kommune out, as Linköping's streets once did."""
        from django.contrib.gis.geos import MultiPolygon, Polygon
        from django.db import connection

        square = MultiPolygon(Polygon(((10.0, 56.0), (10.4, 56.0), (10.4, 56.3), (10.0, 56.3), (10.0, 56.0))))
        Place.objects.create(name='Aarhus', slug='aarhus', center=Point(10.2, 56.15), population=290598,
                             place=[AARHUS_KOMMUNE])
        Place.objects.create(name='Aarhus Kommune', slug='aarhus-kommune', center=Point(10.2, 56.15),
                             border=square, population=367095)
        pier = street('Pier 1', place=(), lon=10.21, lat=56.15)

        with connection.cursor() as cursor:
            cursor.execute(Denorm.get_sql_for_street_place_field(), [Denorm.NEAREST_PLACE_KM * 1000])

        pier.refresh_from_db()
        assert pier.place == [AARHUS_KOMMUNE]

    def test_not_a_merged_place_at_the_point_its_place_took(self):
        """A node merged into a border gives it its point, and is in no index."""
        from django.contrib.gis.geos import MultiPolygon, Polygon

        square = MultiPolygon(Polygon(((21.7, 49.6), (21.8, 49.6), (21.8, 49.75), (21.7, 49.75), (21.7, 49.6))))
        Place.objects.create(name='Krosno', slug='krosno-podkarpackie', center=Point(21.77, 49.69),
                             population=46000, is_merged=True)
        Place.objects.create(name='Krosno', slug='krosno', center=Point(21.77, 49.69), border=square,
                             population=46000)
        hamlet = Place.objects.create(name='Krosno', slug='krosno-x', center=Point(21.80, 49.70))

        assert Slugs._nearest_qualifier(hamlet, Place) == 'krosno'


@pytest.mark.parametrize('sql', [
    Denorm.get_sql_for_street_place_field(),
    Denorm.get_sql_for_address_outside_places(),
    Denorm.SQL_FOR_NEAREST_PLACE_WITHIN,
])
def test_the_nearest_is_ordered_by_the_distance_alone_where_the_index_reads_it(sql):
    """
    A spatial index orders by `<->` only when it is the whole ORDER BY: a tie
    broken in the same clause read and sorted every place, once per street or
    house. The tie is broken outside, over the few the index gave.
    """
    import re

    for clause in re.findall(r'ORDER BY ([^\n]*)', sql):
        if '<->' in clause:
            keys = clause
            while re.search(r'\([^()]*\)', keys):
                keys = re.sub(r'\([^()]*\)', '', keys)
            assert ',' not in keys, clause
