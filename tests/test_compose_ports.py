"""
The stacks' ports, published on this machine alone: their credentials are
fixed and OpenSearch asks for none, and Docker's publishing goes around the
host's firewall.
"""
import glob
import os
import re
import shlex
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
    # one of a directory too: a stack, read here, or none
    assert sorted(tracked) == STACKS


@pytest.mark.parametrize('path', STACKS)
def test_and_of_no_file_besides(path):
    # what extends or includes another file publishes that file's ports too
    text = open(os.path.join(ROOT, path)).read()
    assert not re.search(r'^\s*(?:extends|include)\s*:', text, re.MULTILINE), path


@pytest.mark.parametrize('path', STACKS)
def test_every_port_of_a_stack_is_this_machines_alone(path):
    ports = published(path)
    assert ports
    for port in ports:
        assert port.startswith('${LOCATIONS_BIND:-127.0.0.1}:'), port


def words_of(line):
    """
    A line's commands, each its words, as a shell splits them: at ;, &&,
    || and | outside quotes. Words lose the quotes, and the commas and
    brackets at the ends of a list's items -- not an address's, [::]:9200.
    A word of spaces, a quoted service's options, is split again. A line no
    shell would read (a quote unclosed, of prose) is split at spaces and those.
    """
    try:
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split, lexer.commenters = True, ''
        tokens = list(lexer)
    except ValueError:
        tokens = re.findall(r'[^\s\'"]+|[;|&]+', line)
    command = []
    for token in tokens:
        if re.fullmatch(r'[;|&]+', token):
            if command:
                yield command
            command = []
            continue
        for word in token.split() or [token]:
            for item in word.split(','):
                item = item.strip('()')
                # a list's brackets, not an address's: [::]:9200
                item = item.lstrip('[') if not re.match(r'\[[0-9a-fA-F:.]*\]:', item) else item
                item = item.rstrip(']') if not re.search(r'\[[0-9a-fA-F:.]*\]$', item) else item
                if item:
                    command.append(item)
    if command:
        yield command


def commands(text):
    """
    The commands of a text, each its words: lines continued by a backslash,
    and a YAML folded scalar's (run: >, options: >-), joined.
    """
    text = text.replace('\\\n', ' ')
    lines, folded = [], None
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip())
        if folded is not None and (not line.strip() or indent > folded):
            lines[-1] += ' ' + line.strip()
            continue
        folded = None
        lines.append(line)
        # a scalar of the lines below: folded, literal, plain -- an options'
        # of any of them, a command's of a folded one
        key = re.fullmatch(r'\s*(?:-\s+)?([\w-]+):\s*(>|\|)?[-+0-9]*\s*(?:#.*)?', line)
        if key and (key.group(2) == '>' or key.group(1) == 'options'):
            folded = indent
    for line in lines:
        options = None
        for words in words_of(line):
            # a service's options are of one line, its ||s quoted or not
            if words[0] == 'options:' or options is not None:
                options = (options or []) + words
                continue
            yield words
        if options:
            yield options


def containers(text):
    """The commands of a text that run a container, and a service's options."""
    for words in commands(text):
        runs = any(re.search(r'(?:^|[^\w])(?:docker|podman)$', word, re.I) for word in words) and any(
            word in ('run', 'create') for word in words)
        if runs or words[0] == 'options:':
            yield words


def run_published(text):
    """
    What a text's containers publish with -p or --publish, however written:
    grouped (-dp), attached (-p9200:9200, -p=, --publish=), across lines, in
    a list of arguments, of no host's address (-p 9200, -p $PORT:9200, every
    interface's). A -p of another program's (mkdir -p, psql -p) is not one.
    """
    found = []
    for words in containers(text):
        for at, word in enumerate(words):
            flag = re.fullmatch(r'-[a-zA-Z]*p=?(.*)', word) or re.fullmatch(r'--publish(?:=(.*))?', word)
            if not flag:
                continue
            value = flag.group(1) or (words[at + 1] if at + 1 < len(words) else '')
            if re.fullmatch(r'[\w.:${}\[\]-]*[\d}](?:/\w+)?', value):
                found.append(value)
    return found


def the_whole_host(text):
    """Whether a text's containers publish every port they have, or are given the host's network."""
    for words in containers(text):
        for at, word in enumerate(words):
            if re.fullmatch(r'(?:-[a-zA-Z]*P[a-zA-Z]*|--publish-all)(?:=true)?|--net(?:work)?=host', word):
                return True
            if word in ('--net', '--network', '--net=', '--network=') and words[at + 1:at + 2] == ['host']:
                return True
    return False


def running():
    """
    What can run a container: every text file git tracks -- the workflows,
    the scripts, the Makefile, the tests, what the docs say to run -- but
    this one, whose examples are what it refuses.
    """
    try:
        tracked = subprocess.run(['git', 'ls-files', '-z'], cwd=ROOT, capture_output=True,
                                 check=True).stdout.decode().split('\0')
    except (OSError, subprocess.CalledProcessError):
        pytest.skip('not a git checkout')
    for name in tracked:
        path = os.path.join(ROOT, name)
        if not name or os.path.abspath(path) == os.path.abspath(__file__) or not os.path.isfile(path):
            continue
        if os.path.getsize(path) > 2 ** 20:
            continue
        with open(path, 'rb') as file:
            head = file.read(8192)
        if b'\0' not in head:
            yield path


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
    # of no host's address: every interface's
    ('docker run -d -p 9200 img', ['9200']),
    ('docker run -p "$PORT:9200" img', ['$PORT:9200']),
    ('docker run -p 9200/udp img', ['9200/udp']),
    ('docker run -d -p=9200:9200 img', ['9200:9200']),
    ('"$DOCKER" run -p 9200:9200 img', ['9200:9200']),
    # after a quoted operator, of a service's options or a command's arguments
    ('options: >-\n  --health-cmd "curl -fs x || exit 1"\n  -p 9300:9300\n', ['9300:9300']),
    ('docker run -e "X=a;b" -p 9200:9200 img', ['9200:9200']),
    # every IPv6 address's, and a list's item of one
    ('docker run -d -p [::]:59201:9200 img', ['[::]:59201:9200']),
    ('docker run --publish=[::]:9200:9200 img', ['[::]:9200:9200']),
    ("subprocess.run(['docker', 'run', '-p', '[::1]:1:2', 'img'])", ['[::1]:1:2']),
    # a service's options quoted, or of a scalar of its own lines
    ('options: "-p 9300:9300 --health-cmd x"\n', ['9300:9300']),
    ("options: '--publish 9300:9300'\n", ['9300:9300']),
    ('options: |\n  --health-cmd x\n  -p 9300:9300\n', ['9300:9300']),
    ('options:\n  --health-cmd x\n  -p 9300:9300\n', ['9300:9300']),
    ('options: >- # health\n  -p 9300:9300\n', ['9300:9300']),
    # what is no container's
    ('mkdir -p /mnt/snapshots && systemd-run -p MemoryMax=4G x', []),
    ('docker run -d img\npsql -h 127.0.0.1 -p 55433 -U x', []),
    ('docker exec x mkdir -p /snapshots', []),
    ('scripts/pack_index.py --publish', []),
])
def test_a_docker_run_is_read_however_written(text, ports):
    assert sorted(run_published(text)) == sorted(ports)


@pytest.mark.parametrize('text', ['docker run -d -P img', 'docker run --publish-all img',
                                  'docker run --net=host img', 'docker run --network host img',
                                  'docker run -dP img', 'docker run -d \\\n  -P img',
                                  'options: >-\n  --network host\n',
                                  'docker run --network="host" img', 'docker run --publish-all=true img',
                                  'docker run -P=true img', "options: '--network host'\n",
                                  'options: >-\n  --health-cmd "curl x || exit 1"\n  --network host\n'])
def test_and_the_whole_host_is_seen(text):
    assert the_whole_host(text)


def test_but_not_grep_p():
    assert not the_whole_host('grep -P "x" file')
    assert not the_whole_host('docker run -d img\ngrep -P "x" file')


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
