"""
Write the loaded pack's slugs, with the OSM objects they belong to, as JSON
lines: what ``locations_reindex --former-slugs`` gives the build of the next
pack, so that pack's locations keep a record of what they were called. A
path ending in .gz is written gzipped. See search.former_slugs.
"""
from django.core.management.base import BaseCommand

from ...search import former_slugs


class Command(BaseCommand):
    help = "Dump the loaded pack's slugs, for the next build's --former-slugs."

    def add_arguments(self, parser):
        parser.add_argument('out', help='The file to write; .gz for gzipped.')

    def handle(self, *args, **options):
        with former_slugs.open_file(options['out'], 'w') as out:
            written = former_slugs.dump(out)
        for index, n in written.items():
            self.stdout.write('{} {}'.format(index, n))
