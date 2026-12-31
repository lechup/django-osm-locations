import os

from django.core.management.base import BaseCommand, CommandError

from .. import Country
from ... import registries
from ...conf import get_data_dir
from ...utils.download import download_extract, is_geofabrik, missing_at
from ...utils.extracts import cut_extract, is_sorted, is_stale, merge_extracts, relations_extract
from ...utils.query_log import stop_logging_queries
from .importers import get_importer, known_countries


class Command(BaseCommand):
    osm_repository = 'https://download.geofabrik.de/'
    osm_repository_file_name = '%(country)s-latest.osm.pbf'

    help = "Import OSM extracts into PostGIS. The extracts are read from LOCATIONS_DATA_DIR " \
           "(<BASE_DIR>/osm_data by default); a country's that is not there is downloaded from " \
           "%s first." % osm_repository

    def add_arguments(self, parser):
        parser.add_argument(
            '-r',
            '--repo',
            default=self.osm_repository,
            help='Change default OSM repo (%s) to provided one.' % self.osm_repository
        )
        parser.add_argument(
            '-u',
            '--update',
            action='store_true',
            help='Update OSM location structure from default %s or defined by --repo . Default = False.' %
                 self.osm_repository
        )
        parser.add_argument(
            '-i',
            '--import-only',
            action='store_true',
            help='Make import only, do not run merge. We do import and merge by default. See --merge-only.'
        )
        parser.add_argument(
            '-m',
            '--merge-only',
            action='store_true',
            help='Make merge only, do not run import. We do import and merge by default. See --import-only.'
        )
        parser.add_argument(
            '--no-progress',
            action='store_true',
            help='Never draw progress bars. They are drawn only on an '
                 'interactive terminal anyway, so this is for forcing them off '
                 'when one is attached.',
        )
        parser.add_argument(
            'country',
            nargs='+'
        )

    def _extract_url(self, path, name):
        """
        Where Geofabrik keeps an extract: in a directory of its name, as
        europe/poland/poland-latest.osm.pbf. The flat address it had,
        europe/poland-latest.osm.pbf, is redirected there for most extracts
        but not all -- us-virgin-islands' answers 404 -- and a mirror given
        with --repo may still keep it, so _download falls back to it there.

        Of the repository given (--repo), not the default: a class attribute
        made from the default ignored --repo. Given with or without its last
        slash.
        """
        path = path.strip('/')
        return '{}{}{}/{}'.format(self.osm_repository.rstrip('/') + '/', path + '/' if path else '',
                                  name, self._get_osm_file_name(name))

    def _flat_url(self, url):
        """The flat address of an extract at ``<path><name>/<file>``, or None for another."""
        directory, _, file_name = url.rpartition('/')
        parent, _, name = directory.rpartition('/')
        if not parent or file_name != self._get_osm_file_name(name):
            return None
        return parent + '/' + file_name

    def _get_osm_file_name(self, country):
        return self.osm_repository_file_name % {
            'country': country
        }

    @property
    def data_dir(self):
        data_dir = get_data_dir()
        os.makedirs(data_dir, exist_ok=True)
        return data_dir

    @staticmethod
    def _extract_name(country):
        """The Geofabrik extract a country is read from: San Marino's is Italy's."""
        return get_importer(country).geofabrik_name

    def _get_osm_file_path(self, country, create=True):
        # Outside Europe under the extract's own path: the state of Georgia
        # and the country are both georgia-latest.osm.pbf.
        path = get_importer(country).geofabrik_path
        directory = self.data_dir if path == 'europe/' else os.path.join(
            self.data_dir, path.strip('/'))
        if create:
            os.makedirs(directory, exist_ok=True)
        return os.path.join(directory, self._get_osm_file_name(self._extract_name(country)))

    def _get_osm_url(self, country):
        return self._extract_url(get_importer(country).geofabrik_path, self._extract_name(country))

    def _download_osm_file(self, country):
        return self._replacing(self._get_osm_url(country), self._get_osm_file_path(country), country)

    def _replacing(self, url, path, country):
        """
        ``path`` downloaded, for ``country``: where it is there already, every
        other country whose import reads it -- Italy's extract is San
        Marino's and the Vatican's -- is marked behind first, as the update
        marks those its diffs reach (see locations_update).
        """
        if os.path.exists(path):
            from .locations_update import Command as Update

            Update.behind(self, Update._readers(self, path, country)[1:],
                          '{} downloaded again for {}'.format(os.path.basename(path), country))
        return self._download(url, path)

    def _extra_extracts(self, country):
        """``(url, local path)`` of every further extract the country needs."""
        found = []
        for extra in get_importer(country).extra_extracts:
            path, _, name = extra.rpartition('/')
            found.append((self._extract_url(path, name),
                          os.path.join(self.data_dir, self._get_osm_file_name(name))))
        return found

    def _merged_osm_file_path(self, country):
        return os.path.join(self.data_dir, '%s-merged-latest.osm.pbf' % country)

    def _osm_file_to_read(self, country, update=False):
        """
        The extract the importer reads: the country's own, or -- when parts of
        it are in other extracts -- all of them merged into one file.
        """
        main = self._get_osm_file_path(country)
        bbox = get_importer(country).extract_bbox
        if bbox:
            cut = os.path.join(self.data_dir, '%s-cut-latest.osm.pbf' % country)
            if is_stale(cut, [main]):
                print("Cutting %s out of %s ..." % (country, os.path.basename(main)))
                written = cut_extract(main, bbox, cut)
                print("Cut: %d objects.\n" % written)
            return cut
        importer = get_importer(country)
        if importer.borders_from:
            return self._with_borders(country, importer, main, update)
        extras = self._extra_extracts(country)
        if not extras:
            return main
        for url, path in extras:
            if not os.path.exists(path) or update:
                self._replacing(url, path, country)
        sources = [main] + [path for _, path in extras]
        merged = self._merged_osm_file_path(country)
        if is_stale(merged, sources):
            print("Merging %s into %s ..." % (', '.join(os.path.basename(p) for p in sources), merged))
            written = merge_extracts(sources, merged)
            print("Merged: %d objects.\n" % written)
        return merged

    def _borders_files(self, importer):
        """
        ``(whole, borders, [(url, fill)])``: where a part's country extract,
        the borders read out of it, and the neighbours' extracts that fill
        them are kept.
        """
        path, _, name = importer.borders_from.rpartition('/')
        directory = os.path.join(self.data_dir, path)
        whole = os.path.join(directory, self._get_osm_file_name(name))
        borders = os.path.join(directory, '%s-borders-latest.osm.pbf' % name)
        fills = []
        for fill in importer.borders_fill_from:
            fill_path, _, fill_name = fill.rpartition('/')
            fills.append((self._extract_url(fill_path, fill_name),
                          os.path.join(self.data_dir, fill_path, self._get_osm_file_name(fill_name))))
        return whole, borders, fills

    def _files_read(self, country, sorted_main=False):
        """
        Every file the import of ``country`` reads besides its own extract,
        which _osm_file_to_read downloads where it is missing: the extracts
        merged into it, or the borders and their fills -- and the whole
        country's extract, where the borders would be read out of it again;
        ``sorted_main``, as they would be once the part's extract says it is
        sorted.
        """
        importer = get_importer(country)
        if importer.extract_bbox:
            return []
        if importer.borders_from:
            whole, borders, fills = self._borders_files(importer)
            needed = [borders] + [local for _, local in fills]
            if all(os.path.exists(path) for path in needed) and self._borders_stale(
                    whole, borders, needed[1:], self._get_osm_file_path(country), sorted_main):
                needed.append(whole)
            return needed
        return [path for _, path in self._extra_extracts(country)]

    @staticmethod
    def _borders_stale(whole, borders, fills, main, sorted_main=False):
        """
        Whether the borders are to be read again: a neighbour added since,
        or, written before 0.4.28, they do not say they are sorted where the
        country's extract does -- without it at hand, the part's, from the
        same server, or ``sorted_main``, as it will -- and the neighbours'.
        """
        told_by = [whole if os.path.exists(whole) else main] + list(fills)
        if is_stale(borders, fills, sorted_from=told_by):
            return True
        return (sorted_main and not os.path.exists(whole) and not is_sorted(borders)
                and all(is_sorted(path) for path in fills))

    def _with_borders(self, country, importer, main, update=False):
        """
        The part's extract merged with the borders cut off it, taken from the
        whole country's: downloaded once, read once for its borders, which are
        then merged into every part.
        """
        path, _, name = importer.borders_from.rpartition('/')
        whole, borders, fill_files = self._borders_files(importer)
        os.makedirs(os.path.dirname(whole), exist_ok=True)
        rebuild = not os.path.exists(borders) or update
        fills = []
        for url, local in fill_files:
            if not os.path.exists(local) or update:
                os.makedirs(os.path.dirname(local), exist_ok=True)
                self._replacing(url, local, country)
            fills.append(local)
        rebuild = rebuild or self._borders_stale(whole, borders, fills, main)
        if rebuild:
            if not os.path.exists(whole) or update:
                self._replacing(self._extract_url(path, name), whole, country)
            if os.path.exists(borders):
                # every part is merged with them: the others' rows are of the
                # old ones from now, said before they are written
                from .locations_update import Command as Update

                Update.behind(self, Update._parts_reading(country),
                              'the borders read again for {}'.format(country))
            print("Reading the borders out of %s ..." % os.path.basename(whole))
            written, missing = relations_extract(whole, borders, importer.is_border_relation,
                                                 fill_from=fills)
            print("Borders: %d objects.\n" % written)
            if missing:
                # mostly the neighbours' districts reaching across the line;
                # one of the part's own would leave its border open, which the
                # import says when it assembles that border
                print("%d member ways are in none of the extracts, the first %s.\n" % (
                    len(missing), ', '.join(str(ref) for ref in missing[:5])))
        merged = os.path.join(os.path.dirname(main), '%s-merged-latest.osm.pbf' % country)
        if is_stale(merged, [main, borders]):
            print("Merging %s with the borders ..." % os.path.basename(main))
            written = merge_extracts([main, borders], merged)
            print("Merged: %d objects.\n" % written)
        return merged

    def _download(self, osm_url, osm_file):
        """
        Download an extract, whole and matching its .md5 (see utils.download).

        From a mirror, at its flat address where a GET of the directory one
        says there is none there: asked before anything else, so neither a
        failed download nor a .md5 the mirror does not have is taken for the
        layout. Not from Geofabrik, which has every extract in its directory:
        a flat copy there could only be an old one.
        """
        flat = None if is_geofabrik(osm_url) else self._flat_url(osm_url)
        if flat and missing_at(osm_url):
            print('No extract at %s; taking the flat %s, the layout Geofabrik had before. '
                  'It may be older than Geofabrik\'s: see that the mirror is in sync.' % (osm_url, flat))
            osm_url = flat
        return download_extract(osm_url, osm_file, data_dir=self.data_dir)

    @classmethod
    def is_country_defined(cls, country):
        return get_importer(country) is not None

    def handle(self, *args, **options):
        self.osm_repository = options['repo']

        # Before anything reads or writes: with DEBUG on, Django's query log
        # grows by 0.6MB per batch of streets and would reach 4.9GB.
        stop_logging_queries(self.stdout)

        if len(options['country']) == 0:
            exit("Provide at least one country name!")
        else:
            if options['merge_only'] and options['import_only']:
                exit("Set one option: --merge-only or --import-only, or remove both. By default we do import + merge.")

            countries = [name.lower() for name in options['country']]

            # Refuse the whole run rather than skipping quietly: a typo used to
            # print a line and exit 0, so `make import norwya` reported success
            # having done nothing.
            unknown = [name for name in countries if not self.is_country_defined(name)]
            if unknown:
                raise CommandError(
                    "Unknown country: {}. Known countries: {}".format(
                        ', '.join(unknown), ', '.join(known_countries()),
                    )
                )

            # Make sure the country exists before downloading anything: an
            # extract can be gigabytes, and finding out afterwards through a
            # bare DoesNotExist is an expensive way to be told. The row comes
            # from what the importer declares, so a new country needs no
            # migration.
            for name in countries:
                self.ensure_country(get_importer(name))

            for osm_repository_country in countries:
                is_osm_file_downloaded = os.path.exists(
                    self._get_osm_file_path(osm_repository_country)
                )

                # download country data if --update, -u or data does not exists
                if not is_osm_file_downloaded or options['update']:
                    self._download_osm_file(osm_repository_country)

                importer_class = get_importer(osm_repository_country)
                # with the extract, before hours of reading it: one that
                # cannot be had stops the import here, not at its end
                if registries.enabled() and not options['merge_only']:
                    for registry in importer_class.registries:
                        try:
                            registry.ensure(update=options['update'])
                        except registries.RegistryError as exc:
                            raise CommandError(str(exc)) from exc
                importer = importer_class(
                    importer_class.country_slug,
                    self._osm_file_to_read(osm_repository_country, options['update']),
                    show_progress=self.show_progress(options),
                )

                if (not options['merge_only'] and not options['import_only']) or options['import_only']:
                    importer.do_import()
                if (not options['merge_only'] and not options['import_only']) or options['merge_only']:
                    importer.do_merge()
                if not options['merge_only'] and not options['import_only']:
                    # an update of it that stopped before its import, as the
                    # update says to go on, is past it now: the clip and the
                    # recalculation are what is left of it
                    from .locations_update import Command as Update

                    Update.imported(self, osm_repository_country)

    @staticmethod
    def ensure_country(importer_class):
        """
        Create the Country row from what the importer declares about itself.

        Matched on the uniqueness constraint, so a row seeded by a migration or
        loaded from the fixture is reused rather than duplicated.
        """
        Country.objects.get_or_create(
            iso2=importer_class.iso2,
            iso3=importer_class.iso3,
            un=importer_class.un,
            defaults={
                'name': importer_class.country_name,
                'slug': importer_class.country_slug,
            },
        )

    @staticmethod
    def show_progress(options):
        """False when asked to be quiet, otherwise leave it to detection."""
        if options.get('no_progress') or not options.get('verbosity', 1):
            return False
        return None
