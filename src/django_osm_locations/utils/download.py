"""
Downloading an OSM extract: whole and matching its ``.md5``, or not at all.

An extract that is in the data directory is read as complete -- nothing
downloads it again unless asked -- so whatever is left at its path is imported
as the country: a cut download, an error page, a corrupt copy. So an extract
is written to a ``.part`` beside it, checked against the length the server
gave and the ``.md5`` published beside it (Geofabrik publishes one beside
every extract), synced to disk, and only then moved into place.

Two runs may download one extract at once (two importers reading Italy's):
each writes a ``.part`` of its own, named by who writes it --
``<extract>.<owner>-<pid>.<random>.part``, the owner this host, this boot
of it and its pid namespace -- and a run deletes only the ``.part`` files of
its own owner whose process is gone: those of runs killed mid-download,
which run no cleanup. One it cannot tell about (another owner's, one from
before the boot, any where the host cannot be told for sure, or on Windows,
where a process is not asked) it names instead, and names again where the
disk is short. The downloads of other threads of the process stay, and those
of every folder of the data directory on the extract's filesystem count.

An extract mounted in place as a file (a container's bind mount of it) is
refused before it is downloaded: nothing can be moved over a mount, and
writing through it would leave it cut where the write stops.
"""
import errno
import hashlib
import os
import re
import secrets
import shutil
import socket
import stat

from django.core.management.base import CommandError

#: Windows renames no open file, and its os.kill ends a process rather than ask about it.
WINDOWS = os.name == 'nt'

#: Seconds to connect, and then to wait for each piece of an extract.
DOWNLOAD_TIMEOUT = 60

#: Bytes written, and hashed, at a time.
DOWNLOAD_CHUNK = 1024 * 1024

#: Answers for a checksum file that mean there is none: S3 and CloudFront
#: answer a missing object with 403.
NO_CHECKSUM = (403, 404, 410)

#: ``<md5>  <file>`` as md5sum writes it, or ``MD5 (<file>) = <md5>`` as BSD md5 does.
MD5_LINE = re.compile(r'^\s*(?:([0-9a-fA-F]{32})\b|MD5 \(.*\) = ([0-9a-fA-F]{32})\s*$)')

#: The suffix of a download in progress.
PART = '.part'

#: The .part files this process holds open, for the cleanups of its other threads.
HELD = set()

MOUNTED = ('%s is mounted in place, as a file (a container\'s bind mount of it): a download '
           'is moved over the extract once checked, which a mount refuses. Mount the directory '
           'it is in instead.')


#: Answers for an extract that mean it is not at that address: S3 and
#: CloudFront answer a missing object with 403.
NOT_THERE = (403, 404, 410)


def is_geofabrik(url):
    """Whether the address is on Geofabrik's own server."""
    from urllib.parse import urlparse

    host = urlparse(url or '').hostname or ''
    return host == 'geofabrik.de' or host.endswith('.geofabrik.de')


def missing_at(url):
    """
    Whether the server says it has no extract at the address: a GET of it,
    its body left unread, answers NOT_THERE, or succeeds with a web page --
    a server that sends its index for any path it has not, a "soft 404".
    A GET, not a HEAD, which a server may refuse or answer otherwise; and
    before the .md5, which such a server answers with its page too.
    """
    import requests

    try:
        with requests.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT,
                          headers={'Accept-Encoding': 'identity'}) as answer:
            page = answer.headers.get('content-type', '').lower().startswith('text/html')
            # a page sent as a success; an error's page (a 502, a 429) is no layout
            return answer.status_code in NOT_THERE or (answer.ok and page)
    except requests.RequestException as error:
        raise CommandError('Could not reach %s: %s' % (url, error))


def download_extract(osm_url, osm_file, say=print, data_dir=None):
    """
    Download ``osm_url`` to ``osm_file``; raise CommandError, leaving nothing
    behind, where it does not arrive whole and matching. The dead runs'
    downloads in ``data_dir`` on its filesystem are cleaned too, as they take
    its room.
    """
    import requests  # optional: only needed when actually downloading an extract

    # a link's target is replaced, on its own disk, not the link
    osm_file = os.path.realpath(osm_file)
    if os.path.isfile(osm_file) and mounted_in_place(osm_file):
        raise CommandError(MOUNTED % osm_file)
    expected = published_md5(osm_url, say)
    for attempt in (1, 2):
        remove_stale_parts(osm_file, say, data_dir)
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
                room_for(osm_file, int(size) if size else None, data_dir)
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
                    osm_url, osm_file, delete_first(osm_file, data_dir)))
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


def identity():
    """
    ``(host name, machine id, boot id, pid namespace)`` of this process, each
    '' where it cannot be read: the boot id and the namespace are Linux's.
    """
    def first(*paths):
        for path in paths:
            try:
                with open(path) as f:
                    found = f.read().strip()
                if found:
                    return found
            except OSError:
                continue
        return ''

    try:
        namespace = str(os.stat('/proc/self/ns/pid').st_ino)
    except OSError:
        namespace = ''
    return (socket.gethostname(), first('/etc/machine-id', '/var/lib/dbus/machine-id'),
            first('/proc/sys/kernel/random/boot_id'), namespace)


def owner_token():
    """
    Who writes a .part, as a part of its name: this host's name, for whoever
    reads it, and a digest of the name, the machine id, the boot and the pid
    namespace, for this module. Containers with the host's network share its
    name and not its pids; a pid is used again after a boot; cloned VMs may
    share a machine id, but not a boot.
    """
    name, machine, boot, namespace = identity()
    digest = hashlib.sha1('\0'.join((name, machine, boot, namespace)).encode(),
                          usedforsecurity=False).hexdigest()[:8]
    return '{}_{}'.format(re.sub(r'[^A-Za-z0-9]', '_', name)[:40] or 'host', digest)


def owner_known():
    """
    Whether this host, boot and pid namespace can be told for sure: Linux's
    machine and boot ids and the namespace read. Without the namespace, two
    containers of the host's name and ids would be one owner.
    """
    _, machine, boot, namespace = identity()
    return bool(machine and boot and namespace)


#: A download in progress of any file: ``<file>.<owner>-<pid>.<random>.part``.
PART_NAME = re.compile(r'^(?P<extract>.+)\.(?P<owner>[A-Za-z0-9_]+)-(?P<pid>\d+)\.[0-9a-f]{8}'
                       + re.escape(PART) + '$')


class Part:
    """A download in progress: ``<extract>.<host>-<pid>.<random>.part``, open."""

    def __init__(self, osm_file, say=print):
        directory, name = os.path.split(osm_file)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
        while True:
            path = os.path.join(directory, '%s.%s-%d.%s%s' % (
                name, owner_token(), os.getpid(), secrets.token_hex(4), PART))
            # held before it is made: another thread's cleanup sees it so
            HELD.add(path)
            try:
                # 0666 under the umask, as the kernel gives it: what opening
                # the extract with 'wb' gave a new one
                fd = os.open(path, flags, 0o666)
                break
            except FileExistsError:
                HELD.discard(path)
                continue
            except PermissionError as error:
                HELD.discard(path)
                raise CommandError(
                    'Cannot write beside %s (%s): a download is written beside the extract and '
                    'moved over it once checked, so its directory has to be writable.' % (
                        osm_file, error.strerror))
        self.file, self.path = os.fdopen(fd, 'wb'), path

    def move_to(self, osm_file):
        old = os.stat(osm_file) if os.path.exists(osm_file) else None
        if WINDOWS:
            # Windows renames no open file, and replaces no read-only one
            self._close()
            if old is not None and not old.st_mode & stat.S_IWRITE:
                os.chmod(osm_file, stat.S_IWRITE | stat.S_IREAD)
        try:
            os.replace(self.path, osm_file)
        except FileNotFoundError:
            raise CommandError('%s was deleted while it downloaded, by another run or by hand: '
                               'run the import again.' % self.path)
        except OSError as error:
            if error.errno in (errno.EBUSY, errno.EXDEV):
                # a mount the probe did not see: the old extract stays whole
                raise CommandError(MOUNTED % osm_file)
            raise
        HELD.discard(self.path)
        self.path = None
        self._close()
        if old is not None:
            keep_owner_and_mode(osm_file, old)

    def discard(self):
        """Close it and delete it, whatever closing it says (a full disk does)."""
        self._close()
        if self.path:
            try:
                os.remove(self.path)
            except FileNotFoundError:
                pass
            HELD.discard(self.path)
            self.path = None

    def _close(self):
        try:
            self.file.close()
        except OSError:
            pass


def mounted_in_place(osm_file, mountinfo='/proc/self/mountinfo'):
    """
    Whether ``osm_file`` is itself a mount point -- a container's bind mount
    of the file -- which a download cannot be moved over (Linux; elsewhere
    the move says it).
    """
    try:
        with open(mountinfo) as f:
            lines = f.read().splitlines()
    except OSError:
        return False

    def unescaped(field):
        # spaces, tabs, newlines and backslashes are written as octal escapes
        return re.sub(r'\\([0-7]{3})', lambda found: chr(int(found.group(1), 8)), field)

    for line in lines:
        fields = line.split(' ')
        if len(fields) > 4 and unescaped(fields[4]) == osm_file:
            return True
    return False


def remove_stale_parts(osm_file, say=print, data_dir=None):
    """
    Delete the ``.part`` files of runs killed mid-download, of any file in
    the directories whose room ``osm_file`` is measured by: those of this
    owner whose process is gone. Another thread's of this process stays.
    Another owner's -- another host's, container's, or this host's before
    its last boot -- or any where this host cannot be told for sure, or on
    Windows, are named for whoever knows.
    """
    here, sure = owner_token(), owner_known() and not WINDOWS
    for directory in directories_of(osm_file, data_dir):
        for path, found in parts_in(directory):
            if path in HELD:
                continue   # another thread's download
            pid = int(found.group('pid'))
            if found.group('owner') != here or not sure:
                say("%s may be a live download, of another host, container, boot or run: "
                    "delete it if nothing is downloading %s." % (path, found.group('extract')))
                continue
            # not held: one of this pid is a dead one's, of a namespace
            # whose number came back
            if pid != os.getpid() and process_alive(pid):
                continue
            try:
                os.remove(path)
            except OSError:
                pass   # gone meanwhile, or not ours to delete


def directories_of(osm_file, data_dir=None):
    """
    The directories whose downloads take the room ``osm_file`` is measured
    by: its own, and those of the data directory on its filesystem, as the
    extracts of one data directory sit in folders of their regions.
    """
    own = os.path.dirname(osm_file)
    found = [own]
    if not data_dir:
        return found
    try:
        device = os.stat(own).st_dev
    except OSError:
        return found
    for root, folders, _ in os.walk(os.path.realpath(data_dir)):
        try:
            same = os.stat(root).st_dev == device
        except OSError:
            same = False
        if not same:
            folders[:] = []   # another filesystem: its room is its own
            continue
        if root != own:
            found.append(root)
    return found


def parts_in(directory):
    """``(path, match)`` of every download in progress, live or dead, in ``directory``."""
    try:
        entries = sorted(os.listdir(directory))
    except OSError:
        return   # gone, or not ours to read
    for entry in entries:
        found = PART_NAME.match(entry)
        if found:
            yield os.path.join(directory, entry), found


def process_alive(pid):
    """Whether a process of this host has that pid (POSIX: signal 0 asks, sends nothing)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True   # another user's
    return True


def keep_owner_and_mode(osm_file, old):
    """
    The group and mode the extract it replaced had, which opening it with
    'wb' kept. Where the filesystem or the user may not set them, as they come.
    """
    try:
        os.chmod(osm_file, stat.S_IMODE(old.st_mode))
    except OSError:
        pass   # FAT, some SMB and FUSE mounts refuse it
    if hasattr(os, 'chown'):
        try:
            os.chown(osm_file, -1, old.st_gid)
        except OSError:
            pass   # not a group of this user's


def room_for(osm_file, size, data_dir=None):
    """Stop before a download the disk has no room for, beside the copy it replaces."""
    if size is None:
        return
    free = shutil.disk_usage(os.path.dirname(osm_file)).free
    if free < size:
        raise CommandError('%s needs %.0f MB, and %.0f MB are free: %s' % (
            os.path.basename(osm_file), size / 1048576, free / 1048576,
            delete_first(osm_file, data_dir)))


def delete_first(osm_file, data_dir=None):
    left = []
    for directory in directories_of(osm_file, data_dir):
        for path, _ in parts_in(directory):
            if path in HELD:
                continue
            try:
                left.append('%s (%.0f MB)' % (path, os.path.getsize(path) / 1048576))
            except OSError:
                pass
    if left:
        # the space a dead run left, before the extract that is good
        return ('downloads left in progress take room there: %s. Delete those no run is '
                'downloading first.' % ', '.join(left))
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
