"""
Downloading an OSM extract: whole and matching its ``.md5``, or not at all.

An extract that is in the data directory is read as complete -- nothing
downloads it again unless asked -- so whatever is left at its path is imported
as the country: a cut download, an error page, a corrupt copy. So an extract
is written to a ``.part`` beside it, checked against the length the server
gave and the ``.md5`` published beside it (Geofabrik publishes one beside
every extract), synced to disk, and only then moved into place.

Two runs may download one extract at once (two importers reading Italy's):
each writes a ``.part`` of its own, locked while it is written where the
platform locks files, and a run deletes only the ``.part`` files no run
holds -- those of runs killed mid-download, which run no cleanup.
"""
import errno
import hashlib
import os
import re
import shutil
import stat
import tempfile

from django.core.management.base import CommandError

try:
    import fcntl   # POSIX: a .part being written is locked
except ImportError:   # Windows: a file open in another process cannot be deleted anyway
    fcntl = None

#: Seconds to connect, and then to wait for each piece of an extract.
DOWNLOAD_TIMEOUT = 60

#: Bytes written, and hashed, at a time.
DOWNLOAD_CHUNK = 1024 * 1024

#: Answers for a checksum file that mean there is none: S3 and CloudFront
#: answer a missing object with 403.
NO_CHECKSUM = (403, 404, 410)

#: ``<md5>  <file>`` as md5sum writes it, or ``MD5 (<file>) = <md5>`` as BSD md5 does.
MD5_LINE = re.compile(r'^\s*(?:([0-9a-fA-F]{32})\b|MD5 \(.*\) = ([0-9a-fA-F]{32})\s*$)')

#: The suffix of a download in progress. One being created, not locked yet,
#: is ``.new``, which no run's cleanup touches.
PART, NEW = '.part', '.new'


def download_extract(osm_url, osm_file, say=print):
    """
    Download ``osm_url`` to ``osm_file``; raise CommandError, leaving nothing
    behind, where it does not arrive whole and matching.
    """
    import requests  # optional: only needed when actually downloading an extract

    # a link's target is replaced, on its own disk, not the link
    osm_file = os.path.realpath(osm_file)
    expected = published_md5(osm_url, say)
    for attempt in (1, 2):
        remove_stale_parts(osm_file, say)
        digest = hashlib.md5(usedforsecurity=False)   # integrity, not security: FIPS hosts allow it
        held = None
        try:
            # a .pbf is compressed already: asked as it is, so its length is the file's
            with requests.get(osm_url, stream=True, timeout=DOWNLOAD_TIMEOUT,
                              headers={'Accept-Encoding': 'identity'}) as r:
                r.raise_for_status()
                size = r.headers.get('content-length')
                if r.headers.get('content-encoding', 'identity') != 'identity':
                    # encoded anyway: the length is of the encoding, not the file
                    size = None
                say("Starting downloading %s (%s) to %s. It may take a while!" % (
                    osm_url, '%.02f MB' % (float(size) / (1024 * 1024)) if size else 'unknown size',
                    osm_file))
                room_for(osm_file, int(size) if size else None)
                held = Part(osm_file, say)
                written = 0
                for chunk in r.iter_content(chunk_size=DOWNLOAD_CHUNK):
                    if chunk:
                        held.file.write(chunk)
                        digest.update(chunk)
                        written += len(chunk)
                # on disk before it is moved into place: after a crash an
                # extract there is read as whole
                held.file.flush()
                os.fsync(held.file.fileno())
                if size and written != int(size):
                    raise CommandError('%s ended after %d of %s bytes.' % (osm_url, written, size))
            # the -latest extracts are replaced once a day: the .md5 read
            # before may be of the one before, and the extract the new one
            newer = None
            if expected is not None and digest.hexdigest() != expected:
                newer = published_md5(osm_url, say)
            if expected is None or digest.hexdigest() in (expected, newer):
                held.move_to(osm_file)
                sync_directory(osm_file)
                say("Download successful%s!" % (', its md5 matches' if expected else ''))
                return True
            held.discard()
        except BaseException as error:
            # nothing left of a download that did not go into place
            if held:
                held.discard()
            if isinstance(error, requests.RequestException):
                raise CommandError('Could not download %s: %s' % (osm_url, error))
            if isinstance(error, OSError) and error.errno == errno.ENOSPC:
                raise CommandError('The disk filled while %s downloaded, beside %s: %s' % (
                    osm_url, osm_file, delete_first(osm_file)))
            raise
        # replaced while it downloaded, or its .md5 written before or after
        # it: downloaded again, once, against the .md5 now. A .md5 gone
        # meanwhile is no reason to trust the next one
        if attempt == 1 and newer is not None:
            say("%s does not match its .md5; downloading it again." % osm_url)
            expected = newer
            continue
        raise CommandError('%s does not match its .md5 (%s expected, %s downloaded): '
                           'not kept. Run the import again.' % (osm_url, expected, digest.hexdigest()))


class Part:
    """
    A download in progress: ``<extract>.<random>.part``, open, and locked
    from before it bears that name until it is moved into place or deleted.
    """

    def __init__(self, osm_file, say=print):
        directory, name = os.path.split(osm_file)
        locking = fcntl is not None
        # created as .new where it is locked, so that no cleanup sees it unlocked
        fd, path = tempfile.mkstemp(prefix=name + '.', suffix=NEW if locking else PART, dir=directory)
        self.file, self.path = os.fdopen(fd, 'wb'), path
        try:
            if locking:
                try:
                    fcntl.flock(self.file.fileno(), fcntl.LOCK_EX)
                except OSError as error:
                    # NFS without its lock manager, some FUSE mounts: a lock
                    # is a courtesy to other runs, not a condition of this one.
                    # No run can lock it either, so none deletes it
                    say("Could not lock %s (%s): if this run is killed, it is left for you "
                        "to delete." % (path, error.strerror))
                part = path[:-len(NEW)] + PART
                os.rename(path, part)
                self.path = part
        except BaseException:
            self.discard()
            raise

    def move_to(self, osm_file):
        # the extract's mode only now: a read-only one given to the .part at
        # its creation would keep a cleanup from opening it to lock it
        keep_owner_and_mode(self.file, osm_file)
        if fcntl is None:
            # Windows renames no open file; closed, it is anyone's for a moment
            self._close()
        try:
            os.replace(self.path, osm_file)
        except FileNotFoundError:
            raise CommandError('%s was deleted while it downloaded, by another run or by hand: '
                               'run the import again.' % self.path)
        self.path = None
        self._close()

    def discard(self):
        """Close it and delete it, whatever closing it says (a full disk does)."""
        if self.path and fcntl is not None:
            # deleted before it is closed and its lock let go
            self._remove()
        self._close()
        self._remove()

    def _remove(self):
        if self.path:
            try:
                os.remove(self.path)
            except FileNotFoundError:
                pass
            self.path = None

    def _close(self):
        try:
            self.file.close()
        except OSError:
            pass


#: A download in progress of any extract: ``<extract>.<random>.part``, the
#: random part as mkstemp makes it.
PART_NAME = re.compile(r'^(?P<extract>.+\.osm\.pbf)\.[A-Za-z0-9_]+' + re.escape(PART) + '$')

#: What flock answers where the filesystem cannot lock at all.
NO_LOCKS = (errno.ENOLCK, errno.EOPNOTSUPP, errno.EINVAL)


def remove_stale_parts(osm_file, say=print):
    """
    Delete the ``.part`` files of runs killed mid-download, of any extract in
    the directory ``osm_file`` is downloaded to, as they take the room it is
    measured by: those no run holds locked. On Windows, one open in a live
    run cannot be deleted. Where the filesystem cannot lock, a live run's
    cannot be told from a dead one's: they are named for whoever knows.
    """
    directory = os.path.dirname(osm_file)
    for entry in os.listdir(directory):
        found = PART_NAME.match(entry)
        if not found:
            continue
        name = found.group('extract')
        path = os.path.join(directory, entry)
        try:
            if fcntl:
                # opened for writing: NFS locks a file exclusively only so
                with open(path, 'r+b') as held:
                    fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    os.remove(path)
            else:
                os.remove(path)
        except OSError as error:
            if fcntl and error.errno in NO_LOCKS:
                say("%s may be a live download or one killed: this filesystem cannot lock "
                    "it to tell. Delete it if no run is downloading %s." % (path, name))
            # else locked by a live run, gone meanwhile, or not ours to delete


def keep_owner_and_mode(f, osm_file):
    """
    The group and mode the extract had, or a new file's mode under the umask:
    mkstemp makes a .part 0600, where opening the extract with 'wb' kept all
    of it. Where the filesystem or the user may not set them, as they come.
    """
    if not hasattr(os, 'fchmod'):
        return
    try:
        if os.path.exists(osm_file):
            old = os.stat(osm_file)
            mode = stat.S_IMODE(old.st_mode)
            if hasattr(os, 'fchown'):   # Windows has fchmod since 3.13, and no fchown
                try:
                    os.fchown(f.fileno(), -1, old.st_gid)
                except OSError:
                    pass   # not a group of this user's
        else:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        os.fchmod(f.fileno(), mode)
    except OSError:
        pass   # FAT, some SMB and FUSE mounts refuse it


def room_for(osm_file, size):
    """Stop before a download the disk has no room for, beside the copy it replaces."""
    if size is None:
        return
    free = shutil.disk_usage(os.path.dirname(osm_file)).free
    if free < size:
        raise CommandError('%s needs %.0f MB, and %.0f MB are free: %s' % (
            os.path.basename(osm_file), size / 1048576, free / 1048576, delete_first(osm_file)))


def delete_first(osm_file):
    if os.path.exists(osm_file):
        # the old copy stays until the new one is whole and checked
        return ('the extract there stays until the new one is whole. Delete %s first '
                'to download it in its place.' % osm_file)
    return 'free some space and run it again.'


def sync_directory(path):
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


def published_md5(osm_url, say=print):
    """The md5 in ``<osm_url>.md5``, or None where there is no such file."""
    import requests

    try:
        r = requests.get(osm_url + '.md5', timeout=DOWNLOAD_TIMEOUT)
        if r.status_code in NO_CHECKSUM:
            say("No %s.md5 to check the download against (%d)." % (osm_url, r.status_code))
            return None
        r.raise_for_status()
    except requests.RequestException as error:
        raise CommandError('Could not read %s.md5: %s' % (osm_url, error))
    found = MD5_LINE.match(r.text)
    if not found:
        raise CommandError('%s.md5 holds no md5: %r' % (osm_url, r.text[:80]))
    return (found.group(1) or found.group(2)).lower()
