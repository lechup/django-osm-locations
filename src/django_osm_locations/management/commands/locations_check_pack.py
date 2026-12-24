"""
Ask the loaded pack the API's questions and a person's searches.

    locations_check_pack <iso> old --dir <check dir>
    locations_check_pack <iso> new --dir <check dir>

Writes ``api-<which>.jsonl`` and ``search-<which>.jsonl`` into the directory,
appending as the checks always have, and ``documents-<which>.json``, each
index's documents (see quality.documents). It draws its sample into
``samples-api.json`` and ``samples-search.json`` there -- or, when they are
there already, asks the same of this pack. The pack checked first draws; the
old pack is checked first, so the new one is asked what the old one was. See
quality.samples, quality.api_check and quality.search_check.
"""
import os

from django.core.management.base import BaseCommand

from ...quality import api_check, documents, search_check


class Command(BaseCommand):
    help = "Check the loaded pack's API and search, against the sample the other pack drew."

    def add_arguments(self, parser):
        parser.add_argument('iso', help='The pack\'s country token: pl, us-ny.')
        parser.add_argument('which', help='What the results are called: old or new.')
        parser.add_argument('--dir', required=True, help='Where the results and the samples go.')
        parser.add_argument('--only', choices=('api', 'search'), help='One of the two checks.')
        parser.add_argument('--loose-city', action='store_true',
                            help="Sample a city's districts by its slug in any ancestry, as before "
                                 "STRICT_CITY; a pack's checks before publication never do.")
        parser.add_argument('--no-samples', action='store_true',
                            help='Draw afresh and keep nothing: the two packs are asked different things.')

    def handle(self, *args, **options):
        here, which = options['dir'], options['which']
        os.makedirs(here, exist_ok=True)
        strict = not options['loose_city']
        self.stdout.write('documents: {}'.format(documents.write(here, which)))
        for name, check in (('api', api_check), ('search', search_check)):
            if options['only'] and options['only'] != name:
                continue
            samples = None if options['no_samples'] else os.path.join(here, 'samples-{}.json'.format(name))
            out = os.path.join(here, '{}-{}.jsonl'.format(name, which))
            check.run(options['iso'], out, samples_path=samples, strict_city=strict)
            self.stdout.write('{} check: {}'.format(name, out))
