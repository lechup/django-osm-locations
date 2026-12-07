"""
Look for every town of GeoNames in each pack of a directory.

    locations_check_geonames cities500.txt <packs dir> <out.json>

The directory holds ``<pack>.jsonl.gz`` files as ``locations_dump_pack``
writes them; GeoNames' cities500.txt is at download.geonames.org/export/dump/.
A line per pack is printed and the whole report written as JSON, a pack's
towns found, how, and the ones missing. See quality.geonames.
"""
import json

from django.core.management.base import BaseCommand

from ...quality import geonames


class Command(BaseCommand):
    help = "Check each pack of a directory against GeoNames' populated places."

    def add_arguments(self, parser):
        parser.add_argument('geonames', help="GeoNames' cities500.txt.")
        parser.add_argument('packs', help='A directory of <pack>.jsonl.gz dumps.')
        parser.add_argument('out', help='The report, as JSON.')
        parser.add_argument('--min-population', type=int, default=geonames.MIN_POP)

    def handle(self, *args, **options):
        with open(options['geonames'], encoding='utf-8') as f:
            geo = geonames.load_geonames(f, options['min_population'])
        report = geonames.check_dir(geo, options['packs'])
        for pack, result in report.items():
            self.stdout.write(geonames.summary_line(pack, result))
        with open(options['out'], 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
