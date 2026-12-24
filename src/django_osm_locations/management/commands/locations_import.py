import errno
import hashlib
import os
import re
import shutil
import stat
import tempfile

try:
    import fcntl   # POSIX: a .part being written is locked
except ImportError:   # Windows: a file open in another process cannot be deleted anyway
    fcntl = None

from django.core.management.base import BaseCommand, CommandError

from .. import Country
from ...conf import get_data_dir
from ...utils.extracts import cut_extract, is_stale, merge_extracts, relations_extract
from ...utils.query_log import stop_logging_queries
from .importers import get_importer, known_countries

#: Seconds to connect, and then to wait for each piece of an extract.
DOWNLOAD_TIMEOUT = 60

#: Bytes written, and hashed, at a time.
DOWNLOAD_CHUNK = 1024 * 1024


#: Answers for a checksum file that mean there is none: S3 and CloudFront
#: answer a missing object with 403.
NO_CHECKSUM = (403, 404, 410)

#: ``<md5>  <file>`` as md5sum writes it, or ``MD5 (<file>) = <md5>`` as BSD md5 does.
MD5_LINE = re.compile(r'^\s*(?:([0-9a-fA-F]{32})\b|MD5 \(.*\) = ([0-9a-fA-F]{32})\s*$)')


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

    @property
    def osm_repository_url(self):
        # of the repository given (--repo), not the default: a class
        # attribute made from the default ignored --repo. Given with or
        # without its last slash, and a % in it is the URL's, not a template's
        repository = self.osm_repository.rstrip('/') + '/'
        return repository.replace('%', '%%') + '%(country_path)s%(file_name)s'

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

    def _get_osm_file_path(self, country):
        # Outside Europe under the extract's own path: the state of Georgia
        # and the country are both georgia-latest.osm.pbf.
        path = get_importer(country).geofabrik_path
        directory = self.data_dir if path == 'europe/' else os.path.join(
            self.data_dir, path.strip('/'))
        os.makedirs(directory, exist_ok=True)
        return os.path.join(directory, self._get_osm_file_name(self._extract_name(country)))

    def _get_osm_url(self, country):
        return self.osm_repository_url % {
            'country_path': get_importer(country).geofabrik_path,
            'file_name': self._get_osm_file_name(self._extract_name(country))
        }

    def _download_osm_file(self, country):
        return self._download(self._get_osm_url(country), self._get_osm_file_path(country))

    def _extra_extracts(self, country):
        """``(url, local path)`` of every further extract the country needs."""
        found = []
        for extra in get_importer(country).extra_extracts:
            path, _, name = extra.rpartition('/')
            file_name = self._get_osm_file_name(name)
            url = self.osm_repository_url % {
                'country_path': path + '/' if path else '', 'file_name': file_name}
            found.append((url, os.path.join(self.data_dir, file_name)))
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
                self._download(url, path)
        sources = [main] + [path for _, path in extras]
        merged = self._merged_osm_file_path(country)
        if is_stale(merged, sources):
            print("Merging %s into %s ..." % (', '.join(os.path.basename(p) for p in sources), merged))
            written = merge_extracts(sources, merged)
            print("Merged: %d objects.\n" % written)
        return merged

    def _with_borders(self, country, importer, main, update=False):
        """
        The part's extract merged with the borders cut off it, taken from the
        whole country's: downloaded once, read once for its borders, which are
        then merged into every part.
        """
        path, _, name = importer.borders_from.rpartition('/')
        directory = os.path.join(self.data_dir, path)
        os.makedirs(directory, exist_ok=True)
        whole = os.path.join(directory, self._get_osm_file_name(name))
        borders = os.path.join(directory, '%s-borders-latest.osm.pbf' % name)
        rebuild = not os.path.exists(borders) or update
        fills = []
        for fill in importer.borders_fill_from:
            fill_path, _, fill_name = fill.rpartition('/')
            local = os.path.join(self.data_dir, fill_path, self._get_osm_file_name(fill_name))
            if not os.path.exists(local) or update:
                os.makedirs(os.path.dirname(local), exist_ok=True)
                self._download(self.osm_repository_url % {
                    'country_path': fill_path + '/', 'file_name': self._get_osm_file_name(fill_name)},
                    local)
            fills.append(local)
        # a neighbour added since the borders were read means reading them again
        rebuild = rebuild or is_stale(borders, fills)
        if rebuild:
            if not os.path.exists(whole) or update:
                self._download(self.osm_repository_url % {
                    'country_path': path + '/', 'file_name': self._get_osm_file_name(name)}, whole)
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
        Download an extract to ``osm_file`` and check it against the ``.md5``
        published beside it, as Geofabrik publishes one beside every extract.

        It is written to ``<osm_file>.<random>.part`` and moved into place only whole
        and matching: an extract that is there is read as complete, so a cut
        download, an error page or a corrupt copy left there would be imported
        as the country. Without a ``.md5`` (another --repo) it says so and keeps
        what arrived whole.
        """
        import requests  # optional: only needed when actually downloading an extract

        # a link's target is replaced, on its own disk, not the link
        osm_file = os.path.realpath(osm_file)
        expected = self._published_md5(osm_url)
        for attempt in (1, 2):
            self._remove_stale_parts(osm_file)
            digest = hashlib.md5(usedforsecurity=False)   # integrity, not security: FIPS hosts allow it
            matched, part, f = False, None, None
            try:
                # a .pbf is compressed already: asked as it is, so its length is the file's
                with requests.get(osm_url, stream=True, timeout=DOWNLOAD_TIMEOUT,
                                  headers={'Accept-Encoding': 'identity'}) as r:
                    r.raise_for_status()
                    size = r.headers.get('content-length')
                    if r.headers.get('content-encoding', 'identity') != 'identity':
                        # encoded anyway: the length is of the encoding, not the file
                        size = None
                    print("Starting downloading %s (%s) to %s. It may take a while!" % (
                        osm_url, '%.02f MB' % (float(size) / (1024 * 1024)) if size else 'unknown size',
                        osm_file))
                    self._room_for(osm_file, int(size) if size else None)
                    # a name of its own, locked while it is written until it is
                    # in place: another run may be downloading it too
                    fd, part = tempfile.mkstemp(prefix=os.path.basename(osm_file) + '.', suffix='.part',
                                                dir=os.path.dirname(osm_file))
                    f = os.fdopen(fd, 'wb')
                    if fcntl:
                        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                    self._give_mode(f, osm_file)
                    written = 0
                    for chunk in r.iter_content(chunk_size=DOWNLOAD_CHUNK):
                        if chunk:
                            f.write(chunk)
                            digest.update(chunk)
                            written += len(chunk)
                    # on disk before it is moved into place: after a crash
                    # an extract there is read as whole
                    f.flush()
                    os.fsync(f.fileno())
                    if size and written != int(size):
                        raise CommandError('%s ended after %d of %s bytes.' % (osm_url, written, size))
                # the -latest extracts are replaced once a day: the .md5 read
                # before may be of the one before, and the extract the new one
                newer = None
                if expected is not None and digest.hexdigest() != expected:
                    newer = self._published_md5(osm_url)
                matched = expected is None or digest.hexdigest() in (expected, newer)
                if matched:
                    os.replace(part, osm_file)
            except BaseException as error:
                # nothing left of a download that did not go into place
                if f:
                    f.close()
                if part and os.path.exists(part):
                    os.remove(part)
                if isinstance(error, requests.RequestException):
                    raise CommandError('Could not download %s: %s' % (osm_url, error))
                if isinstance(error, OSError) and error.errno == errno.ENOSPC:
                    raise CommandError('The disk filled while %s downloaded, beside %s: %s' % (
                        osm_url, osm_file, self._delete_first(osm_file)))
                raise
            f.close()
            if matched:
                self._sync_directory(osm_file)
                print("Download successful%s!" % (', its md5 matches' if expected else ''))
                return True
            os.remove(part)
            # replaced while it downloaded, or its .md5 written before or
            # after it: downloaded again, once, against the .md5 now. A .md5
            # gone meanwhile is no reason to trust the next one
            if attempt == 1 and newer is not None:
                print("%s does not match its .md5; downloading it again." % osm_url)
                expected = newer
                continue
            raise CommandError('%s does not match its .md5 (%s expected, %s downloaded): '
                               'not kept. Run the import again.' % (
                                   osm_url, expected, digest.hexdigest()))

    @staticmethod
    def _remove_stale_parts(osm_file):
        """
        Delete the ``.part`` files of runs killed mid-download, which run no
        cleanup: those no run holds locked. On Windows, one open in a live run
        cannot be deleted.
        """
        directory, name = os.path.split(osm_file)
        for entry in os.listdir(directory):
            if not (entry.startswith(name + '.') and entry.endswith('.part')):
                continue
            path = os.path.join(directory, entry)
            try:
                if fcntl:
                    with open(path, 'rb') as held:
                        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        os.remove(path)
                else:
                    os.remove(path)
            except OSError:
                pass   # locked by a live run, or gone meanwhile

    @staticmethod
    def _give_mode(f, osm_file):
        """
        The mode the extract had, or a new file's under the umask: mkstemp
        makes a .part 0600, where opening the extract with 'wb' kept its mode.
        """
        if not hasattr(os, 'fchmod'):
            return
        if os.path.exists(osm_file):
            mode = stat.S_IMODE(os.stat(osm_file).st_mode)
        else:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        os.fchmod(f.fileno(), mode)

    @classmethod
    def _room_for(cls, osm_file, size):
        """Stop before a download the disk has no room for, beside the copy it replaces."""
        if size is None:
            return
        free = shutil.disk_usage(os.path.dirname(osm_file)).free
        if free < size:
            raise CommandError('%s needs %.0f MB, and %.0f MB are free: %s' % (
                os.path.basename(osm_file), size / 1048576, free / 1048576, cls._delete_first(osm_file)))

    @staticmethod
    def _delete_first(osm_file):
        if os.path.exists(osm_file):
            # the old copy stays until the new one is whole and checked
            return ('the extract there stays until the new one is whole. Delete %s first '
                    'to download it in its place.' % osm_file)
        return 'free some space and run it again.'

    @staticmethod
    def _sync_directory(path):
        """The move to ``path`` on disk too, where a directory can be synced (POSIX)."""
        if os.name != 'posix':
            return
        try:
            directory = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            # some network filesystems refuse it; the file itself is synced
            pass

    @staticmethod
    def _published_md5(osm_url):
        """The md5 in ``<osm_url>.md5``, or None where there is no such file."""
        import requests

        try:
            r = requests.get(osm_url + '.md5', timeout=DOWNLOAD_TIMEOUT)
            if r.status_code in NO_CHECKSUM:
                print("No %s.md5 to check the download against (%d)." % (osm_url, r.status_code))
                return None
            r.raise_for_status()
        except requests.RequestException as error:
            raise CommandError('Could not read %s.md5: %s' % (osm_url, error))
        found = MD5_LINE.match(r.text)
        if not found:
            raise CommandError('%s.md5 holds no md5: %r' % (osm_url, r.text[:80]))
        return (found.group(1) or found.group(2)).lower()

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
                importer = importer_class(
                    importer_class.country_slug,
                    self._osm_file_to_read(osm_repository_country, options['update']),
                    show_progress=self.show_progress(options),
                )

                if (not options['merge_only'] and not options['import_only']) or options['import_only']:
                    importer.do_import()
                if (not options['merge_only'] and not options['import_only']) or options['merge_only']:
                    importer.do_merge()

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
