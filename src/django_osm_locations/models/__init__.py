from django.contrib.postgres.fields import ArrayField
from django.db import models

from .base import LocationBase, LocationBorderBase, LocationOSMBase, \
    LocationOSMBorderBase, LocationOSMMultilineBase, LocationMergableBase
from .fields import DenormArrayField


class Country(LocationBorderBase):
    iso2 = models.CharField('ISO Aplpha-2 Code', max_length=3)
    iso3 = models.CharField('ISO Aplha-3 Code', max_length=3)
    un = models.SmallIntegerField('United Nations Code')

    class Meta:
        verbose_name_plural = 'countries'
        unique_together = ('iso2', 'iso3', 'un')
        ordering = ['-area']

    @property
    def subareas(self):
        return CountrySubarea.objects.filter(center__intersects=self.bbox_polygon)

    @property
    def places(self):
        return Place.objects.filter(center__intersects=self.bbox_polygon)

    @property
    def placesubareas(self):
        return PlaceSubarea.objects.filter(center__intersects=self.bbox_polygon)

    @property
    def streets(self):
        return Street.objects.filter(center__intersects=self.bbox_polygon)


class CountrySubarea(LocationMergableBase, LocationOSMBorderBase):
    """
    Model for all subareas of country, greater than towns/villages/places.
    """

    denorm_fields = ('country', 'countrysubarea')
    country = DenormArrayField(max_length=255)
    countrysubarea = DenormArrayField(max_length=255)

    class Meta:
        ordering = ['-area']

    @property
    def subareas(self):
        return PlaceSubarea.objects.filter(center__intersects=self.bbox_polygon)

    @property
    def places(self):
        return Place.objects.filter(center__intersects=self.bbox_polygon)

    @property
    def streets(self):
        return Street.objects.filter(center__intersects=self.bbox_polygon)


class Place(LocationMergableBase, LocationOSMBorderBase):
    """
    Model for all towns/villages/places
    """
    denorm_fields = ('country', 'countrysubarea', 'place')
    country = DenormArrayField(max_length=255)
    countrysubarea = DenormArrayField(max_length=255)
    place = DenormArrayField(max_length=255)
    #: The postcodes its addresses carry, the most carried first: what a
    #: postcode typed alone finds besides the houses. See
    #: RecalculateDenormalizedFields.update_postcodes.
    postcodes = ArrayField(models.CharField(max_length=32), blank=True, default=list)

    class Meta:
        ordering = ['-area']
        # A street takes the settlement its addresses name, and then the
        # nearest place of that name -- a lookup by name for every addressed
        # street. Without an index each one read all 195,000 places: a 1%
        # sample of that step took 6m07s, and 22s with it. Name is not one of
        # the denormalised arrays, so this makes no ancestry rewrite non-HOT.
        indexes = [models.Index(fields=['name'], name='locations_place_name_idx')]

    @property
    def subareas(self):
        subareas = PlaceSubarea.objects.filter(center__intersects=self.bbox_polygon)
        none_subareas = PlaceSubarea.objects.none()
        return subareas if self.border else none_subareas

    @property
    def subareas_within_border(self):
        return PlaceSubarea.objects.filter(center__intersects=self.border)

    @property
    def streets(self):
        streets = Street.objects.filter(center__intersects=self.bbox_polygon)
        none_streets = Street.objects.none()
        return streets if self.border else none_streets

    @property
    def streets_within_border(self):
        return Street.objects.filter(center__intersects=self.border)


class PlaceSubarea(LocationMergableBase, LocationOSMBorderBase):
    """
    Model for all subareas of towns/villages/places, greater than street eg. districts
    """

    denorm_fields = ('country', 'countrysubarea', 'place', 'placesubarea')
    country = DenormArrayField(max_length=255)
    countrysubarea = DenormArrayField(max_length=255)
    place = DenormArrayField(max_length=255)
    placesubarea = DenormArrayField(max_length=255)
    #: The postcodes its addresses carry, the most carried first: what a
    #: postcode typed alone finds besides the houses. See
    #: RecalculateDenormalizedFields.update_postcodes.
    postcodes = ArrayField(models.CharField(max_length=32), blank=True, default=list)

    class Meta:
        ordering = ['-area']

    @property
    def streets(self):
        return Street.objects.filter(center__intersects=self.bbox_polygon)


class Street(LocationMergableBase, LocationOSMMultilineBase):

    denorm_fields = ('country', 'countrysubarea', 'place', 'placesubarea')
    country = DenormArrayField(max_length=255)
    countrysubarea = DenormArrayField(max_length=255)
    place = DenormArrayField(max_length=255)
    placesubarea = DenormArrayField(max_length=255)
    #: The settlements its addresses name, the most named first. America
    #: addresses by post office: Lehigh Avenue is in Lackawanna and its houses
    #: say Buffalo. The street stays where its border puts it, and is found by
    #: these as well; see search.indexes.postal_names.
    postal_names = ArrayField(models.CharField(max_length=255), blank=True, default=list)
    #: The postcodes its addresses carry, the most carried first: what a
    #: postcode typed alone finds besides the houses. See
    #: RecalculateDenormalizedFields.update_postcodes.
    postcodes = ArrayField(models.CharField(max_length=32), blank=True, default=list)

    class Meta:
        ordering = ['-length']
    @property
    def addresses(self):
        return Address.objects.filter(street__contains=[[self.name, self.slug]])


# No existing base pairs a point with OSM ids: the bordered and multiline
# variants both bring geometry an address does not have.
class Address(LocationMergableBase, LocationBase, LocationOSMBase):
    """
    A house number, and what it is a house number on.

    The first thing here that knows where a street is rather than guessing:
    64% of Poland's addressed features and 80% of Britain's name both their
    street and their settlement, against 0.6% of roads carrying addr:city
    themselves. An address states the association; a nearest-place search
    infers it.

    A point, not a polygon -- an address has no extent worth storing, which
    keeps it out of the border clipping and makes it far cheaper per document
    than a street.

    ``street`` is the fifth denormalised level, and the reason a full parent
    path can be printed: Polska > pomorskie > Gdansk > Lakowa > Lakowa 5.
    """

    house_number = models.CharField(max_length=64, db_index=True)
    #: As tagged, before being matched to a Street row. Kept because the match
    #: is by name, and it helps to see what was matched on.
    street_name = models.CharField(max_length=255, blank=True, default="", db_index=True)
    #: addr:city, or addr:place where a settlement has no streets -- 35% of
    #: Poland's addresses against 0.3% of Britain's, which is village
    #: addressing rather than a gap.
    settlement_name = models.CharField(max_length=255, blank=True, default="", db_index=True)
    postcode = models.CharField(max_length=32, blank=True, default="", db_index=True)
    #: The leading integer of house_number, for ordering. A keyword sorts
    #: 1, 10, 11, 2; an integer cannot hold 12a or 5/7. The leading integer
    #: gives the order a person walking the street expects, and None -- the
    #: 0.2% with no digit to lead with, "Unit 10", "Inside WH Smith" -- sorts
    #: last. See BaseImporter._house_number_sort_key for what it covers.
    house_number_sort = models.IntegerField(null=True, blank=True, db_index=True)
    #: Where a country's register added the house, OSM having none: the
    #: register's code and its id for it, ``PRG:<id>``. Empty for OSM's. See
    #: django_osm_locations.registries.
    registry_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    #: The register whose postcode it carries, where OSM's has none: its
    #: code. Empty where the postcode is OSM's, or there is none.
    postcode_registry = models.CharField(max_length=16, blank=True, default="")

    denorm_fields = ('country', 'countrysubarea', 'place', 'placesubarea', 'street')
    country = DenormArrayField(max_length=255)
    countrysubarea = DenormArrayField(max_length=255)
    place = DenormArrayField(max_length=255)
    placesubarea = DenormArrayField(max_length=255)
    street = DenormArrayField(max_length=255)

    class Meta:
        verbose_name_plural = 'addresses'
        ordering = ('street_name', 'house_number')

    @property
    def slugify(self):
        """
        Derived, never disambiguated.

        There are 8.5 million of these for Poland alone, and putting them
        through the duplicate-resolution pass would be both enormous and
        pointless: a street slug is already unique, so a house number on it
        is unique too.
        """
        from ..utils.slugify import slugify

        parent = self._parent_slug()
        if parent:
            return slugify('{}-{}'.format(parent, self.house_number))
        return slugify(self.name)

    def _presave_bbox(self, *args, **kwargs):
        """
        A bbox around the point, since there is nothing else to box.

        LocationBase carries no bbox hook -- the bordered and multiline bases
        each supply their own -- and Address inherits neither, so without this
        the index document shipped an empty bbox for every address.
        """
        if self.center:
            self.bbox = self.center_bbox

    def _parent_slug(self):
        """The street it is on, or the settlement when it has no street."""
        for level in ('street', 'place'):
            for pair in getattr(self, level, None) or []:
                if len(pair) > 1 and pair[1]:
                    return pair[1]
        return ""



class RegistryEdition(models.Model):
    """
    The data of a country's register the addresses in this database were
    added from (registries.Registry.record_edition), by its code: the date
    they are of, which an index built of the database carries in its
    mapping's _meta (registries.registry_editions) into its snapshot, for
    the pack's NOTICE. Here and not beside the register's file, which the
    next import of another database replaces.
    """
    code = models.CharField(max_length=16, unique=True)
    data_date = models.DateField()
    read = models.DateTimeField()
    url = models.TextField(blank=True, default='')

    def __str__(self):
        return '{} of {}'.format(self.code, self.data_date)
