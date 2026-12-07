"""
Write the loaded pack's places, place subareas and country subareas, small, as
JSON lines: what ``locations_check_geonames`` looks for every town in. A path
ending in .gz is written gzipped.
"""
import gzip

from django.core.management.base import BaseCommand

from ...quality.dump import dump


class Command(BaseCommand):
    help = "Dump the loaded pack's places and divisions, small, as JSON lines."

    def add_arguments(self, parser):
        parser.add_argument('out', help='The file to write; .gz for gzipped.')

    def handle(self, *args, **options):
        path = options['out']
        opener = gzip.open if path.endswith('.gz') else open
        with opener(path, 'wt', encoding='utf-8') as out:
            written = dump(out)
        for index, n in written.items():
            self.stdout.write('{} {}'.format(index, n))
