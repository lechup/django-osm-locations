"""
The stacks' ports, published on this machine alone: their credentials are
fixed and OpenSearch asks for none, and Docker's publishing goes around the
host's firewall.
"""
import glob
import os
import re
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: A port as compose's short syntax writes it: a number, an address, a
#: variable -- not a mapping of the long syntax, a folded scalar, an anchor.
PORT = r'[0-9$\[][^"\'#\s]*'


def published(path):
    """
    The ports a compose file (or a workflow's services) publishes, as
    written: of block lists of the short syntax, the only form these files
    use. Anything else under a ports: key fails here -- the long syntax
    (target:, published:, which has no host_ip), a flow list, an anchor, a
    key with no list -- and so does the host's network.
    """
    text = open(os.path.join(ROOT, path)).read()
    assert not re.search(r'network_mode:\s*["\']?host', text), 'network_mode: host in ' + path
    keys = re.findall(r'^\s*["\']?ports["\']?\s*:', text, re.MULTILINE)
    found, starts, key = [], [], None
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.strip().startswith('#'):
            continue
        indent = len(line) - len(line.lstrip())
        if key is not None:
            if indent > key or (indent == key and line.lstrip().startswith('- ')):
                port = re.fullmatch(r'\s*-\s+(["\']?)({})\1\s*(#.*)?'.format(PORT), line)
                assert port, 'not a port of the short syntax, {}:{}: {}'.format(path, number, line.strip())
                found.append(port.group(2))
                continue
            key = None
        if re.fullmatch(r'\s*ports:\s*(#.*)?', line):
            key = indent
            starts.append(len(found))
    assert len(starts) == len(keys), 'a ports: key not read as a list in ' + path
    ends = starts[1:] + [len(found)]
    assert all(end > start for start, end in zip(starts, ends)), 'a ports: key of no port in ' + path
    return found


#: The stacks: compose files of the repository. A developer's own beside
#: them -- docker-compose.yml is ignored by git -- are theirs.
STACKS = ['docker-compose.local.yml', 'docker-compose.test.yml']


def test_the_stacks_are_every_compose_file_of_the_repository():
    try:
        tracked = subprocess.run(['git', 'ls-files', '--', '*compose*.y*ml'], cwd=ROOT, capture_output=True,
                                 text=True, check=True).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        pytest.skip('not a git checkout')
    assert sorted(path for path in tracked if '/' not in path) == STACKS


@pytest.mark.parametrize('path', STACKS)
def test_every_port_of_a_stack_is_this_machines_alone(path):
    ports = published(path)
    assert ports
    for port in ports:
        assert port.startswith('${LOCATIONS_BIND:-127.0.0.1}:'), port


def run_published(text):
    """
    What a text publishes with -p or --publish, however written: grouped
    (-dp), attached (-p9200:9200, --publish=), across lines, in a list of
    arguments. A -p of a value no port mapping is (mkdir -p, systemd-run
    -p) is not a port's.
    """
    tokens = [token.strip('\'",[]()') for token in re.split(r'\s+', text.replace('\\\n', ' '))]
    found = []
    for at, token in enumerate(tokens):
        flag = re.fullmatch(r'-[a-zA-Z]*p(.*)', token) or re.fullmatch(r'--publish(?:=(.*))?', token)
        if not flag:
            continue
        value = flag.group(1) or (tokens[at + 1] if at + 1 < len(tokens) else '')
        if re.search(r'[\d}\]]:\d', value):
            found.append(value)
    return found


def the_whole_host(text):
    """Whether a text publishes every port of a container, or gives it the host's network."""
    if re.search(r'--net(?:work)?(?:=|\s+)["\']?host\b', text):
        return True
    return any('docker' in line and re.search(r'(?:^|\s)["\']?(?:-P|--publish-all)\b', line)
               for line in text.splitlines())


def running():
    """What can run a container: the workflows, the scripts, the Makefile."""
    paths = glob.glob(os.path.join(ROOT, '.github', 'workflows', '*'))
    paths += [path for path in glob.glob(os.path.join(ROOT, 'scripts', '*')) if os.path.isfile(path)]
    return paths + [os.path.join(ROOT, 'Makefile')]


def test_and_the_runners_opensearch_too():
    workflow = open(os.path.join(ROOT, '.github', 'workflows', 'pack-check.yml')).read()
    assert run_published(workflow) == ['127.0.0.1:59201:9200']


def test_and_whatever_else_runs_a_container():
    for path in running():
        text = open(path, errors='replace').read()
        assert not the_whole_host(text), path
        for port in run_published(text):
            assert port.startswith('127.0.0.1:'), (path, port)


@pytest.mark.parametrize('text,ports', [
    ('docker run -d \\\n  --name x \\\n  -p 0.0.0.0:1:2 img', ['0.0.0.0:1:2']),
    ('docker run --publish=9200:9200 -p 127.0.0.1:1:2 img', ['9200:9200', '127.0.0.1:1:2']),
    # Docker's own getting-started form, and a value attached
    ('docker run -dp 9200:9200 img', ['9200:9200']),
    ('docker run -p9200:9200 img', ['9200:9200']),
    # a folded scalar's lines, a service's options, a script's list of arguments
    ('run: >\n  docker run -d\n  -p 9200:9200 img\n', ['9200:9200']),
    ('options: >-\n  --publish 9600:9600\n', ['9600:9600']),
    ("subprocess.run(['docker', 'run', '-p', '9200:9200', 'img'])", ['9200:9200']),
    ('docker run -p "${PORT}:9200" img', ['${PORT}:9200']),
    # what is no port's
    ('mkdir -p /mnt/snapshots && systemd-run -p MemoryMax=4G x', []),
])
def test_a_docker_run_is_read_however_written(text, ports):
    assert sorted(run_published(text)) == sorted(ports)


@pytest.mark.parametrize('text', ['docker run -d -P img', 'docker run --publish-all img',
                                  'docker run --net=host img', 'docker run --network host img'])
def test_and_the_whole_host_is_seen(text):
    assert the_whole_host(text)


def test_but_not_grep_p():
    assert not the_whole_host('grep -P "x" file')


@pytest.mark.parametrize('name,count', [('tests.yml', 2), ('pack-check.yml', 1)])
def test_and_the_runners_services(name, count):
    ports = published(os.path.join('.github', 'workflows', name))
    assert len(ports) == count
    for port in ports:
        assert port.startswith('127.0.0.1:'), port


def test_and_the_runner_reaches_it_at_127_0_0_1():
    # its own OpenSearch, from the runner: localhost is ::1 first
    workflow = open(os.path.join(ROOT, '.github', 'workflows', 'pack-check.yml')).read()
    assert 'localhost:5920' not in workflow and '127.0.0.1:59201/_cluster/health' in workflow


@pytest.mark.parametrize('text', [
    'services:\n  a:\n    ports: ["5601:5601"]\n',
    'services:\n  a:\n    network_mode: host\n',
    'services:\n  a:\n    ports:\n    - >-\n      5601:5601\n',
    # the long syntax, which has no host_ip unless written
    'services:\n  a:\n    ports:\n      - "127.0.0.1:1:2"\n      - target: 9200\n        published: "59202"\n',
    # an anchor, a key quoted or spaced, a key of no list
    'services:\n  a:\n    ports:\n      - &p "1:2"\n',
    'services:\n  a:\n    "ports":\n      - "1:2"\n',
    'services:\n  a:\n    ports :\n      - "1:2"\n',
    'services:\n  a:\n    ports:\n    image: x\n',
])
def test_a_port_published_otherwise_is_not_missed(tmp_path, text):
    (tmp_path / 'c.yml').write_text(text)
    with pytest.raises(AssertionError):
        published(str(tmp_path / 'c.yml'))


def test_nor_one_after_a_comment(tmp_path):
    (tmp_path / 'c.yml').write_text('services:\n  a:\n    ports:  # kibana\n      - "5601:5601"  # x\n'
                                    '      # more\n      - 127.0.0.1:1:2\n    image: x\n'
                                    '  b:\n    ports:\n    - "3:4"\n    image: y\n')
    assert published(str(tmp_path / 'c.yml')) == ['5601:5601', '127.0.0.1:1:2', '3:4']


def test_the_scripts_reach_opensearch_at_127_0_0_1():
    # curl tries ::1 for localhost first, which Docker no longer holds
    for name in ('country-db.sh', 'repair-packs.sh', 'pack_check_ci.sh'):
        text = open(os.path.join(ROOT, 'scripts', name)).read()
        assert 'localhost:5920' not in text and '127.0.0.1:59201' in text, name
