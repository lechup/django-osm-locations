"""
Downloading an extract: whole and matching its .md5, or not at all.

An extract that is there is read as complete, so whatever is left at its path
is imported as the country.
"""
import hashlib

import pytest
from django.core.management.base import CommandError

requests = pytest.importorskip('requests')

from django_osm_locations.management.commands.locations_import import Command  # noqa: E402

URL = 'https://download.geofabrik.de/europe/isle-of-man/isle-of-man-latest.osm.pbf'
FLAT = 'https://download.geofabrik.de/europe/isle-of-man-latest.osm.pbf'
EXTRACT = b'\x00\x00\x00\x0dOSMHeader' + b'x' * 5000


def md5(data):
    return hashlib.md5(data).hexdigest()


class Answer:
    def __init__(self, body=b'', status=200, length=None, encoding=None, content_type=None):
        self.body, self.status_code = body, status
        self.headers = {'content-length': str(len(body) if length is None else length)}
        if encoding:
            self.headers['content-encoding'] = encoding
        if content_type:
            self.headers['content-type'] = content_type
        self.text = body.decode('latin-1')
        self.ok = status < 400

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError('%d for %s' % (self.status_code, URL))

    def iter_content(self, chunk_size):
        for start in range(0, len(self.body), 1000):
            yield self.body[start:start + 1000]


@pytest.fixture
def served(monkeypatch):
    """
    What the server answers, in turn, for the extract and for its .md5; an
    address in 'missing' answers 404 for both.
    """
    answers = {'extract': [], 'md5': [], 'asked': [], 'missing': set()}

    def get(url, stream=False, timeout=None, headers=None):
        assert timeout, 'a download that stalls has to end'
        answers['asked'].append(url)
        if url in answers['missing'] or url[:-len('.md5')] in answers['missing']:
            return Answer(status=404)
        queue = answers['md5' if url.endswith('.md5') else 'extract']
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def head(url, **kwargs):
        raise AssertionError('a HEAD is not what the download is decided by')

    monkeypatch.setattr(requests, 'get', get)
    monkeypatch.setattr(requests, 'head', head)
    return answers


@pytest.fixture(autouse=True)
def data_dir_of_the_test(settings, tmp_path):
    """The data directory whose dead downloads are cleaned is the test's own."""
    settings.LOCATIONS_DATA_DIR = str(tmp_path)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """A request that is not the fake's fails rather than download a real extract."""
    def refuse(self, request, **kwargs):
        raise AssertionError('a test reached the network: {}'.format(request.url))

    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', refuse)


def dead_pid():
    """The pid of a process that has just ended, so of none."""
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, '-c', 'pass'])
    child.wait()
    return child.pid


def part_of(directory, extract, pid, host=None):
    from django_osm_locations.utils import download

    return directory / '{}.{}-{}.0badf00d.part'.format(extract, host or download.owner_token(), pid)


def checksum(data):
    return Answer('{}  isle-of-man-latest.osm.pbf\n'.format(md5(data)).encode())


def test_a_whole_matching_download_is_kept(served, tmp_path):
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    Command()._download(URL, str(path))
    assert path.read_bytes() == EXTRACT
    assert list(tmp_path.glob('*.part')) == []


def test_a_corrupt_download_is_not(served, tmp_path):
    # downloaded twice, as the .md5 may be out of step with the extract
    served['extract'] = [Answer(EXTRACT[:-1] + b'y')]
    served['md5'] = [checksum(EXTRACT)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    with pytest.raises(CommandError, match='does not match its .md5'):
        Command()._download(URL, str(path))
    assert list(tmp_path.iterdir()) == []


def test_one_replaced_before_it_downloaded_is_kept(served, tmp_path):
    newer = EXTRACT + b'z'
    # the old extract's .md5, the newer extract, then the newer one's .md5
    served['extract'] = [Answer(newer)]
    served['md5'] = [checksum(EXTRACT), checksum(newer)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    Command()._download(URL, str(path))
    assert path.read_bytes() == newer
    assert served['asked'].count(URL) == 1, 'downloaded once'


def test_one_replaced_while_it_downloaded_is_downloaded_again(served, tmp_path):
    newer = EXTRACT + b'z'
    # half old, half new: matches neither; the .md5 has changed meanwhile
    served['extract'] = [Answer(EXTRACT[:2000] + newer[2000:]), Answer(newer)]
    served['md5'] = [checksum(EXTRACT), checksum(newer)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    Command()._download(URL, str(path))
    assert path.read_bytes() == newer


def test_a_part_left_by_a_killed_run_is_not_counted(served, tmp_path, monkeypatch):
    from collections import namedtuple

    from django_osm_locations.utils import download

    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    # of this host, its process gone
    stale = part_of(tmp_path, 'isle-of-man-latest.osm.pbf', dead_pid())
    stale.write_bytes(b'x' * 3000)
    usage = namedtuple('usage', 'total used free')
    # room for the extract only once the stale part is gone
    monkeypatch.setattr(download.shutil, 'disk_usage',
                        lambda where: usage(10 ** 9, 0, 3000 if stale.exists() else 6000))
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    Command()._download(URL, str(path))
    assert path.read_bytes() == EXTRACT


def test_a_checksum_unread_after_a_mismatch_leaves_nothing(served, tmp_path):
    served['extract'] = [Answer(EXTRACT[:-1] + b'y')]
    served['md5'] = [checksum(EXTRACT), Answer(b'<html>maintenance</html>')]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    with pytest.raises(CommandError, match='holds no md5'):
        Command()._download(URL, str(path))
    assert list(tmp_path.iterdir()) == []


def test_a_linked_extract_is_replaced_where_it_is(served, tmp_path):
    big = tmp_path / 'big'
    big.mkdir()
    target = big / 'isle-of-man-latest.osm.pbf'
    target.write_bytes(b'the old copy')
    link = tmp_path / 'isle-of-man-latest.osm.pbf'
    link.symlink_to(target)
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    Command()._download(URL, str(link))
    assert link.is_symlink()
    assert target.read_bytes() == EXTRACT


def test_no_room_beside_the_old_copy_says_so(served, tmp_path, monkeypatch):
    from collections import namedtuple

    from django_osm_locations.utils import download

    usage = namedtuple('usage', 'total used free')
    monkeypatch.setattr(download.shutil, 'disk_usage', lambda path: usage(10 ** 9, 0, 1000))
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    path.write_bytes(b'the old copy')
    with pytest.raises(CommandError, match='Delete .*isle-of-man-latest.osm.pbf first'):
        Command()._download(URL, str(path))
    assert path.read_bytes() == b'the old copy'
    assert list(tmp_path.glob('*.part')) == []


def test_a_dead_runs_part_of_another_extract_goes_too(served, tmp_path):
    # France killed mid-download takes the room Germany is measured by
    france = part_of(tmp_path, 'france-latest.osm.pbf', dead_pid())
    france.write_bytes(b'x' * 3000)
    unrelated = tmp_path / 'notes.part'
    unrelated.write_bytes(b'not ours')
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    Command()._download(URL, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
    assert not france.exists()
    assert unrelated.exists()


def test_another_runs_live_part_is_left_alone(served, tmp_path):
    import os

    # a live process of this host, however long it has been stalled or frozen
    live = part_of(tmp_path, 'isle-of-man-latest.osm.pbf', os.getppid())
    live.write_bytes(b'half of it')
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    Command()._download(URL, str(path))
    assert path.read_bytes() == EXTRACT
    assert live.read_bytes() == b'half of it'


def test_a_part_from_before_the_boot_is_named_not_deleted(served, tmp_path, monkeypatch, capsys):
    # its pid may be another process's since: this boot is another owner
    from django_osm_locations.utils import download

    old = part_of(tmp_path, 'isle-of-man-latest.osm.pbf', dead_pid())
    old.write_bytes(b'x' * 3000)
    name, machine, boot, namespace = download.identity()
    monkeypatch.setattr(download, 'identity', lambda: (name, machine or 'm', 'another boot', namespace))
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    Command()._download(URL, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
    assert old.exists()
    assert '{} may be a live download'.format(old) in capsys.readouterr().out


def test_where_the_host_cannot_be_told_nothing_is_deleted(served, tmp_path, monkeypatch, capsys):
    # macOS: no machine id, no boot id; two Macs of one name on one share
    from django_osm_locations.utils import download

    monkeypatch.setattr(download, 'identity', lambda: ('mac', '', '', ''))
    left = part_of(tmp_path, 'isle-of-man-latest.osm.pbf', dead_pid())
    left.write_bytes(b'x' * 3000)
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    Command()._download(URL, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
    assert left.exists()
    assert 'may be a live download' in capsys.readouterr().out


def test_cloned_machines_of_one_name_are_other_owners(monkeypatch):
    # a clone shares the machine id, not the boot
    from django_osm_locations.utils import download

    name, machine, boot, namespace = download.identity()
    here = download.owner_token()
    monkeypatch.setattr(download, 'identity', lambda: (name, machine, boot + 'x', namespace))
    assert download.owner_token() != here


def test_a_container_with_the_hosts_name_is_another_owner(monkeypatch):
    from django_osm_locations.utils import download

    name, machine, boot, namespace = download.identity()
    here = download.owner_token()
    monkeypatch.setattr(download, 'identity', lambda: (name, machine, boot, namespace + '7'))
    assert download.owner_token() != here
    assert download.owner_token().split('_')[0] == here.split('_')[0]


def test_a_part_of_this_runs_pid_is_a_dead_ones(served, tmp_path):
    # a container restarted with the same pid, in a namespace whose number came back
    import os

    left = part_of(tmp_path, 'isle-of-man-latest.osm.pbf', os.getpid())
    left.write_bytes(b'x' * 3000)
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    Command()._download(URL, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
    assert not left.exists()


def test_a_mounted_extract_is_refused_before_it_downloads(served, tmp_path, monkeypatch):
    # docker -v germany.pbf:/app/osm_data/germany-latest.osm.pbf
    from django_osm_locations.utils import download

    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    path.write_bytes(b'the old copy')
    monkeypatch.setattr(download, 'mounted_in_place', lambda found: found == str(path))
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    with pytest.raises(CommandError, match='Mount the directory'):
        Command()._download(URL, str(path))
    assert served['asked'] == []
    assert path.read_bytes() == b'the old copy'


def test_a_mount_the_move_finds_is_said_and_the_extract_kept(served, tmp_path, monkeypatch):
    import errno

    from django_osm_locations.utils import download

    def busy(source, target):
        raise OSError(errno.EBUSY, 'Device or resource busy')

    monkeypatch.setattr(download.os, 'replace', busy)
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    path.write_bytes(b'the old copy')
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    with pytest.raises(CommandError, match='mounted in place'):
        Command()._download(URL, str(path))
    assert path.read_bytes() == b'the old copy'
    assert list(tmp_path.glob('*.part')) == []
    assert download.HELD == set()


def test_a_mount_is_read_from_the_mount_table(tmp_path):
    from django_osm_locations.utils import download

    table = tmp_path / 'mountinfo'
    table.write_text(
        '22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw\n'
        '412 22 8:1 /data/de.pbf /app/osm\\040data/germany-latest.osm.pbf rw - ext4 /dev/sda1 rw\n')
    assert download.mounted_in_place('/app/osm data/germany-latest.osm.pbf', str(table))
    assert not download.mounted_in_place('/app/osm data/france-latest.osm.pbf', str(table))
    assert not download.mounted_in_place('/x', str(tmp_path / 'none'))


def test_another_threads_part_stays(tmp_path):
    # two threads of one process import Italy and Austria into one directory
    from django_osm_locations.utils import download

    held = download.Part(str(tmp_path / 'italy-latest.osm.pbf'))
    try:
        download.remove_stale_parts(str(tmp_path / 'austria-latest.osm.pbf'))
        assert (tmp_path / held.path).exists()
    finally:
        held.discard()
    assert download.HELD == set()


def test_without_the_pid_namespace_nothing_is_deleted(served, tmp_path, monkeypatch, capsys):
    # two containers of the host's name and ids, where the namespace is not read
    from django_osm_locations.utils import download

    name, machine, boot, _ = download.identity()
    monkeypatch.setattr(download, 'identity', lambda: (name, machine or 'm', boot or 'b', ''))
    left = part_of(tmp_path, 'isle-of-man-latest.osm.pbf', dead_pid())
    left.write_bytes(b'x' * 3000)
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    Command()._download(URL, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
    assert left.exists()
    assert 'may be a live download' in capsys.readouterr().out


def test_a_dead_part_in_another_folder_of_the_data_dir_is_cleaned(served, tmp_path):
    # a killed download of the whole US, then a state's into north-america/us
    from django_osm_locations.utils import download

    (tmp_path / 'north-america' / 'us').mkdir(parents=True)
    left = part_of(tmp_path / 'north-america', 'us-latest.osm.pbf', dead_pid())
    left.write_bytes(b'x' * 3000)
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    path = tmp_path / 'north-america' / 'us' / 'wyoming-latest.osm.pbf'
    download.download_extract(URL, str(path), data_dir=str(tmp_path))
    assert not left.exists()
    assert path.read_bytes() == EXTRACT


def test_short_of_room_the_parts_of_other_folders_are_named(served, tmp_path, monkeypatch):
    from collections import namedtuple

    from django_osm_locations.utils import download

    (tmp_path / 'north-america' / 'us').mkdir(parents=True)
    theirs = part_of(tmp_path / 'north-america', 'us-latest.osm.pbf', 1, host='container_abc12345')
    theirs.write_bytes(b'x' * 3000)
    usage = namedtuple('usage', 'total used free')
    monkeypatch.setattr(download.shutil, 'disk_usage', lambda where: usage(10 ** 9, 0, 1000))
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    with pytest.raises(CommandError) as stopped:
        download.download_extract(URL, str(tmp_path / 'north-america' / 'us' / 'wyoming-latest.osm.pbf'),
                                  data_dir=str(tmp_path))
    assert str(theirs) in str(stopped.value)


def test_a_directory_not_writable_is_said(served, tmp_path):
    import os

    if os.geteuid() == 0:
        pytest.skip('root writes anywhere')
    locked = tmp_path / 'locked'
    locked.mkdir()
    (locked / 'isle-of-man-latest.osm.pbf').write_bytes(b'the old copy')
    locked.chmod(0o555)
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    try:
        with pytest.raises(CommandError, match='has to be writable'):
            Command()._download(URL, str(locked / 'isle-of-man-latest.osm.pbf'))
    finally:
        locked.chmod(0o755)


def test_short_of_room_it_names_the_parts_left(served, tmp_path, monkeypatch):
    from collections import namedtuple

    from django_osm_locations.utils import download

    theirs = part_of(tmp_path, 'germany-latest.osm.pbf', 1, host='container_abc12345')
    theirs.write_bytes(b'x' * 3000)
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    path.write_bytes(b'the old copy')
    usage = namedtuple('usage', 'total used free')
    monkeypatch.setattr(download.shutil, 'disk_usage', lambda where: usage(10 ** 9, 0, 1000))
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    with pytest.raises(CommandError) as stopped:
        Command()._download(URL, str(path))
    assert str(theirs) in str(stopped.value)
    assert 'Delete .*first' not in str(stopped.value)
    assert path.read_bytes() == b'the old copy'


def test_another_hosts_part_is_named_not_deleted(served, tmp_path, capsys):
    # NFS shared between hosts: its process is not this host's to ask
    theirs = part_of(tmp_path, 'isle-of-man-latest.osm.pbf', dead_pid(), host='other_host_00000000')
    theirs.write_bytes(b'half of it')
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    Command()._download(URL, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
    assert theirs.exists()
    assert '{} may be a live download'.format(theirs) in capsys.readouterr().out


def test_a_new_extract_takes_the_umask_and_a_replaced_one_its_mode(served, tmp_path):
    import os
    import stat

    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    old = os.umask(0o022)
    try:
        Command()._download(URL, str(path))
        assert stat.S_IMODE(path.stat().st_mode) == 0o644
        path.chmod(0o640)
        Command()._download(URL, str(path))
        assert stat.S_IMODE(path.stat().st_mode) == 0o640
    finally:
        os.umask(old)


def test_a_checksum_written_before_its_extract(served, tmp_path):
    # the new .md5 twice, the old extract, then the new one
    newer = EXTRACT + b'z'
    served['extract'] = [Answer(EXTRACT), Answer(newer)]
    served['md5'] = [checksum(newer)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    Command()._download(URL, str(path))
    assert path.read_bytes() == newer


def test_a_checksum_gone_after_a_mismatch_is_no_reason_to_trust(served, tmp_path):
    served['extract'] = [Answer(EXTRACT[:-1] + b'y')]
    served['md5'] = [checksum(EXTRACT), Answer(b'', status=404)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    with pytest.raises(CommandError, match='does not match its .md5'):
        Command()._download(URL, str(path))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('status', [403, 410])
def test_a_mirror_answering_otherwise_has_none_either(served, tmp_path, status):
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [Answer(b'<Error>AccessDenied</Error>', status=status)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    Command()._download(URL, str(path))
    assert path.read_bytes() == EXTRACT


def test_the_bsd_form_is_read(served, tmp_path):
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [Answer('MD5 (isle-of-man-latest.osm.pbf) = {}\n'.format(md5(EXTRACT).upper()).encode())]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    Command()._download(URL, str(path))
    assert path.read_bytes() == EXTRACT


def test_an_encoded_answer_is_not_measured_by_its_length(served, tmp_path):
    # the length of a gzipped answer is of the gzip, the bytes read are the file's
    served['extract'] = [Answer(EXTRACT, length=1200, encoding='gzip')]
    served['md5'] = [checksum(EXTRACT)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    Command()._download(URL, str(path))
    assert path.read_bytes() == EXTRACT


def test_a_cut_download_is_not_kept(served, tmp_path):
    served['extract'] = [Answer(EXTRACT[:3000], length=len(EXTRACT))]
    served['md5'] = [Answer(b'', status=404)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    with pytest.raises(CommandError, match='ended after 3000 of'):
        Command()._download(URL, str(path))
    assert list(tmp_path.iterdir()) == []


def test_an_error_page_is_not_kept(served, tmp_path):
    served['extract'] = [Answer(b'<html>Not Found</html>', status=404)]
    served['md5'] = [Answer(b'', status=404)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    with pytest.raises(CommandError, match='Could not download'):
        Command()._download(URL, str(path))
    assert list(tmp_path.iterdir()) == []


def test_without_an_md5_it_says_so_and_keeps_it(served, tmp_path, capsys):
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [Answer(b'', status=404)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    Command()._download(URL, str(path))
    assert path.read_bytes() == EXTRACT
    assert 'No {}.md5 to check'.format(URL) in capsys.readouterr().out


def test_an_md5_file_with_no_md5_stops_it(served, tmp_path):
    served['md5'] = [Answer(b'<html>maintenance</html>')]
    with pytest.raises(CommandError, match='holds no md5'):
        Command()._download(URL, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
    assert list(tmp_path.iterdir()) == []


def test_https_and_the_repository_given():
    command = Command()
    assert command._get_osm_url('isle-of-man') == URL
    command.osm_repository = 'https://mirror.example/'
    assert command._get_osm_url('isle-of-man') == \
        'https://mirror.example/europe/isle-of-man/isle-of-man-latest.osm.pbf'


@pytest.mark.parametrize('repository', ['https://mirror.example/osm%20files', 'https://mirror.example/osm%20files/'])
def test_a_repository_as_typed(repository):
    command = Command()
    command.osm_repository = repository
    assert command._get_osm_url('isle-of-man') == \
        'https://mirror.example/osm%20files/europe/isle-of-man/isle-of-man-latest.osm.pbf'


MIRROR = 'https://mirror.example/europe/isle-of-man/isle-of-man-latest.osm.pbf'
MIRROR_FLAT = 'https://mirror.example/europe/isle-of-man-latest.osm.pbf'


class TestTheExtractsAddress:
    """
    Geofabrik keeps each extract in a directory of its name. The flat address
    it had is redirected there for most, but answers 404 for the US Virgin
    Islands; a mirror may keep only the flat one.
    """

    def test_geofabriks_directory_and_nothing_else(self, served, tmp_path):
        served['extract'] = [Answer(EXTRACT)]
        served['md5'] = [checksum(EXTRACT)]
        Command()._download(URL, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
        assert served['asked'] == [URL + '.md5', URL]

    def test_geofabrik_missing_one_is_an_error_not_a_flat_copy(self, served, tmp_path):
        """Every extract is in its directory there: a flat one could only be old."""
        served['missing'] = {URL}
        with pytest.raises(CommandError, match='Could not download {}'.format(URL)):
            Command()._download(URL, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
        assert FLAT not in served['asked'] and FLAT + '.md5' not in served['asked']

    def test_a_mirror_with_the_directories(self, served, tmp_path):
        served['extract'] = [Answer(EXTRACT)]
        served['md5'] = [checksum(EXTRACT)]
        Command()._download(MIRROR, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
        assert served['asked'] == [MIRROR, MIRROR + '.md5', MIRROR]

    @pytest.mark.parametrize('status', [403, 404, 410])
    def test_a_mirror_with_the_flat_layout(self, served, tmp_path, capsys, status):
        """By a GET, before the .md5: a server may refuse HEAD, or answer a .md5 it has not with a page."""
        served['extract'] = [Answer(status=status), Answer(EXTRACT)]
        served['md5'] = [checksum(EXTRACT)]
        path = tmp_path / 'isle-of-man-latest.osm.pbf'
        Command()._download(MIRROR, str(path))
        assert served['asked'] == [MIRROR, MIRROR_FLAT + '.md5', MIRROR_FLAT]
        assert path.read_bytes() == EXTRACT
        assert 'may be older' in capsys.readouterr().out

    def test_a_mirror_answering_a_missing_path_with_its_page(self, served, tmp_path):
        """A soft 404: its index, 200, for any path it has not -- the directory one too."""
        page = Answer(b'<html>index</html>', content_type='text/html; charset=utf-8')
        served['extract'] = [page, Answer(EXTRACT, content_type='application/octet-stream')]
        served['md5'] = [checksum(EXTRACT)]
        path = tmp_path / 'isle-of-man-latest.osm.pbf'
        Command()._download(MIRROR, str(path))
        assert served['asked'] == [MIRROR, MIRROR_FLAT + '.md5', MIRROR_FLAT]
        assert path.read_bytes() == EXTRACT

    def test_a_mirror_missing_both_is_said_of_the_flat_one(self, served, tmp_path):
        served['missing'] = {MIRROR, MIRROR_FLAT}
        with pytest.raises(CommandError, match='Could not download {}'.format(MIRROR_FLAT)):
            Command()._download(MIRROR, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize('error', [Answer(status=500), Answer(b'<html>Bad Gateway</html>', status=502,
                                                                   content_type='text/html')],
                             ids=['500', '502 page'])
    def test_a_mirror_failing_otherwise_is_not_taken_for_the_flat_layout(self, served, tmp_path, error):
        served['extract'] = [error]
        served['md5'] = [checksum(EXTRACT)]
        with pytest.raises(CommandError, match='Could not download {}'.format(MIRROR)):
            Command()._download(MIRROR, str(tmp_path / 'isle-of-man-latest.osm.pbf'))
        assert MIRROR_FLAT not in served['asked']

    def test_a_mirror_not_answering_is_said(self, monkeypatch, tmp_path):
        def unreachable(url, **kwargs):
            raise requests.ConnectionError('no route')

        monkeypatch.setattr(requests, 'get', unreachable)
        with pytest.raises(CommandError, match='Could not reach {}'.format(MIRROR)):
            Command()._download(MIRROR, str(tmp_path / 'isle-of-man-latest.osm.pbf'))

    def test_an_address_of_another_shape_has_no_flat_one(self):
        command = Command()
        assert command._flat_url(URL) == FLAT
        assert command._flat_url(FLAT) is None
        assert command._flat_url('https://mirror.example/isle-of-man-latest.osm.pbf') is None



def test_a_directory_that_cannot_be_synced_is_no_failure(served, tmp_path, monkeypatch):
    import os

    real = os.fsync

    def refuse_directories(fd):
        if os.path.isdir('/proc/self/fd/{}'.format(fd)):
            raise OSError(22, 'Invalid argument')
        return real(fd)

    monkeypatch.setattr(os, 'fsync', refuse_directories)
    served['extract'] = [Answer(EXTRACT)]
    served['md5'] = [checksum(EXTRACT)]
    path = tmp_path / 'isle-of-man-latest.osm.pbf'
    Command()._download(URL, str(path))
    assert path.read_bytes() == EXTRACT


class TestWhereFilesBehaveOtherwise:
    """Windows, NFS, FAT and full disks: the download goes on, or stops leaving nothing."""

    @pytest.fixture
    def one(self, served):
        served['extract'] = [Answer(EXTRACT)]
        served['md5'] = [checksum(EXTRACT)]
        return served

    def test_windows_closes_it_before_it_is_moved_and_deletes_no_part(self, one, tmp_path, monkeypatch,
                                                                         capsys):
        # Windows renames no open file, and its os.kill would end the process it asks about
        import os

        from django_osm_locations.utils import download

        monkeypatch.setattr(download, 'WINDOWS', True)
        monkeypatch.setattr(download, 'process_alive', lambda pid: pytest.fail('asked a process'))
        left = part_of(tmp_path, 'isle-of-man-latest.osm.pbf', dead_pid())
        left.write_bytes(b'half of it')
        real = os.replace
        opened = []

        def replace(source, target):
            assert all(f.closed for f in opened), 'renamed while open'
            return real(source, target)

        real_fdopen = os.fdopen

        def fdopen(*args, **kwargs):
            opened.append(real_fdopen(*args, **kwargs))
            return opened[-1]

        monkeypatch.setattr(download.os, 'replace', replace)
        monkeypatch.setattr(download.os, 'fdopen', fdopen)
        path = tmp_path / 'isle-of-man-latest.osm.pbf'
        Command()._download(URL, str(path))
        assert path.read_bytes() == EXTRACT
        assert left.exists()
        assert 'may be a live download' in capsys.readouterr().out

    def test_windows_replaces_a_read_only_extract(self, one, tmp_path, monkeypatch):
        import stat

        from django_osm_locations.utils import download

        monkeypatch.setattr(download, 'WINDOWS', True)
        path = tmp_path / 'isle-of-man-latest.osm.pbf'
        path.write_bytes(b'the old copy')
        path.chmod(0o444)
        Command()._download(URL, str(path))
        assert path.read_bytes() == EXTRACT
        assert stat.S_IMODE(path.stat().st_mode) == 0o444

    def test_a_filesystem_refusing_modes_downloads_anyway(self, one, tmp_path, monkeypatch):
        import os

        def refuse(*args):
            raise PermissionError(1, 'Operation not permitted')

        monkeypatch.setattr(os, 'chmod', refuse)
        monkeypatch.setattr(os, 'chown', refuse)
        path = tmp_path / 'isle-of-man-latest.osm.pbf'
        Command()._download(URL, str(path))
        assert path.read_bytes() == EXTRACT

    def test_a_disk_full_even_at_closing_leaves_nothing(self, one, tmp_path, monkeypatch):
        import errno
        import os

        from django_osm_locations.utils import download

        real_fdopen = os.fdopen

        class Full:
            def __init__(self, *args, **kwargs):
                self.real = real_fdopen(*args, **kwargs)

            def fileno(self):
                return self.real.fileno()

            def write(self, data):
                raise OSError(errno.ENOSPC, 'No space left on device')

            def close(self):
                self.real.close()
                raise OSError(errno.ENOSPC, 'No space left on device')

        monkeypatch.setattr(download.os, 'fdopen', Full)
        path = tmp_path / 'isle-of-man-latest.osm.pbf'
        with pytest.raises(CommandError, match='The disk filled'):
            Command()._download(URL, str(path))
        assert list(tmp_path.iterdir()) == []

    def test_a_read_only_extracts_part_is_writable_until_it_is_moved(self, served, tmp_path):
        import os
        import stat

        from django_osm_locations.utils import download

        path = tmp_path / 'isle-of-man-latest.osm.pbf'
        path.write_bytes(b'the old copy')
        path.chmod(0o444)
        held = download.Part(str(path))
        assert stat.S_IMODE(os.stat(held.path).st_mode) & stat.S_IWUSR
        held.file.write(EXTRACT)
        held.move_to(str(path))
        assert stat.S_IMODE(path.stat().st_mode) == 0o444
        assert path.read_bytes() == EXTRACT

    def test_where_there_is_no_chown(self, one, tmp_path, monkeypatch):
        import os

        monkeypatch.delattr(os, 'chown')
        path = tmp_path / 'isle-of-man-latest.osm.pbf'
        path.write_bytes(b'the old copy')
        Command()._download(URL, str(path))
        assert path.read_bytes() == EXTRACT

    def test_a_file_named_otherwise_is_no_cleanups(self, tmp_path):
        from django_osm_locations.utils import download

        for name in ('notes.part', 'isle-of-man-latest.osm.pbf.k3x9.part', 'x.osm.pbf.part'):
            (tmp_path / name).write_bytes(b'')
        download.remove_stale_parts(str(tmp_path / 'isle-of-man-latest.osm.pbf'))
        assert len(list(tmp_path.iterdir())) == 3

    def test_a_linked_extract_with_another_name_has_its_parts_cleaned(self, one, tmp_path):
        big = tmp_path / 'big'
        big.mkdir()
        target = big / 'germany-2026-12.pbf'
        target.write_bytes(b'the old copy')
        link = tmp_path / 'isle-of-man-latest.osm.pbf'
        link.symlink_to(target)
        stale = part_of(big, 'germany-2026-12.pbf', dead_pid())
        stale.write_bytes(b'x' * 3000)
        Command()._download(URL, str(link))
        assert not stale.exists()
        assert target.read_bytes() == EXTRACT

    def test_a_part_gone_before_it_is_discarded_is_no_error(self, tmp_path):
        import os

        from django_osm_locations.utils import download

        held = download.Part(str(tmp_path / 'isle-of-man-latest.osm.pbf'))
        os.remove(held.path)   # another run's cleanup, once its lock was let go
        held.discard()
        assert list(tmp_path.iterdir()) == []
