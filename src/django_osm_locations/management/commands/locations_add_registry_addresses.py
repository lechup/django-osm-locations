"""
Add a country's register of addresses to a database already imported.

The import adds them itself, once OSM's addresses are written (see
django_osm_locations.registries). This adds them again where it could not:
a register that could not be had then, or a newer one. Before the
recalculation, as the import does: the addresses it adds are placed there.
"""
from django.core.management.base import BaseCommand, CommandError

from ... import registries
from ...utils.query_log import stop_logging_queries
from .importers import get_importer


class Command(BaseCommand):
    help = ("Add the addresses of a country's register that OSM has not, and its postcodes to "
            "OSM's that have none, in place of those it added before. Run the recalculation after.")

    def add_arguments(self, parser):
        parser.add_argument('country')
        parser.add_argument('-u', '--update', action='store_true',
                            help='Download the register again, though it is in the data directory.')

    def handle(self, *args, **options):
        stop_logging_queries(self.stdout)
        importer_class = get_importer(options['country'].lower())
        if importer_class is None:
            raise CommandError('Unknown country: {}'.format(options['country']))
        if not importer_class.registries:
            raise CommandError('{} has no register of addresses.'.format(options['country']))
        if not registries.enabled():
            raise CommandError('LOCATIONS_REGISTRY_ADDRESSES is off.')
        importer = importer_class(importer_class.country_slug, None, show_progress=False)
        border = importer.country.border
        if border is None:
            raise CommandError('{} has no border: import it first.'.format(importer.country))
        # what the import tells the country's addresses by
        importer.country_border, importer.country_boundary = border, border.prepared
        for registry in importer_class.registries:
            try:
                registry.ensure(update=options['update'], say=self.stdout.write)
            except registries.RegistryError as exc:
                raise CommandError(str(exc)) from exc
            registry.add_addresses(importer, say=self.stdout.write)
