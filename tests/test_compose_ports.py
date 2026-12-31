"""
The stacks' ports, published on this machine alone: their credentials are
fixed and OpenSearch asks for none, and Docker's publishing goes around the
host's firewall.

The compose files and the workflows are read as YAML, so anchors, flow
mappings and the long syntax are what Compose reads; what else runs a
container -- a script, the Makefile, a doc's example -- is read as a shell
reads it.
"""
import ast
import glob
import os
import re
import shlex
import subprocess
import sys

import pytest
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: The stacks: compose files of the repository. A developer's own beside
#: them -- docker-compose.yml is ignored by git -- are theirs.
STACKS = ['docker-compose.local.yml', 'docker-compose.test.yml']

#: What every port of a stack is published on.
BIND = '${LOCATIONS_BIND:-127.0.0.1}:'


def tracked(*pathspec):
    """
    The files git tracks, of ``pathspec``; the test is skipped outside a
    checkout, and fails where git does not answer in one (a checkout of
    another owner's: safe.directory).
    """
    if not os.path.exists(os.path.join(ROOT, '.git')):
        pytest.skip('not a git checkout')
    listed = subprocess.run(['git', 'ls-files', '-z', '--'] + list(pathspec), cwd=ROOT,
                            capture_output=True, check=True).stdout.decode()
    return sorted(name for name in listed.split('\0') if name)


def load(path):
    with open(os.path.join(ROOT, path)) as file:
        return yaml.safe_load(file) or {}


def ports_of(service, where):
    """
    The ports a service publishes, each as the short syntax writes it: the
    long syntax (which has no host_ip unless written) is refused here, and
    so is the host's network.
    """
    assert isinstance(service, dict), where
    # the host's network, or another container's, which may be of the host
    mode = str(service.get('network_mode') or '')
    assert mode != 'host' and not mode.startswith(('service:', 'container:')), 'network_mode {} in {}'.format(
        mode, where)
    ports = service.get('ports') or []
    assert isinstance(ports, list), 'ports not a list in ' + where
    for port in ports:
        assert isinstance(port, str), 'a port not of the short syntax in {}: {!r}'.format(where, port)
    return ports


def composed(path):
    """Every port the services of a compose file publish."""
    stack = load(path)
    assert 'include' not in stack, 'include in ' + path
    for name, network in (stack.get('networks') or {}).items():
        # the predefined host network, under a name of its own
        network = network or {}
        assert 'host' not in (network.get('name'), network.get('driver')), 'network {} in {}'.format(name, path)
    found = []
    for name, service in (stack.get('services') or {}).items():
        where = '{} {}'.format(path, name)
        # another file's service publishes that file's ports too
        assert 'extends' not in service, 'extends in ' + where
        found += ports_of(service, where)
    return found


def test_the_stacks_are_every_compose_file_of_the_repository():
    # one of a directory too: a stack, read here, or none
    assert tracked('*compose*.y*ml') == STACKS


@pytest.mark.parametrize('path', STACKS)
def test_every_port_of_a_stack_is_this_machines_alone(path):
    ports = composed(path)
    assert ports
    for port in ports:
        assert port.startswith(BIND), port


@pytest.mark.parametrize('text', [
    # a flow mapping, the long syntax, the host's network, an anchor's
    'services:\n  a: {image: x, ports: ["5601:5601"]}\n',
    'services:\n  a:\n    ports:\n      - target: 9200\n        published: "59202"\n',
    'services:\n  a:\n    network_mode: host\n',
    'x: &p ["1:2"]\nservices:\n  a:\n    ports: *p\n',
    'services:\n  a:\n    ports:\n      - 5601\n',
    'services:\n  a:\n    extends: {file: other.yml, service: b}\n',
    'include:\n  - other.yml\nservices: {}\n',
    # the host's network under a name of its own, or another container's
    'networks:\n  default: {name: host, external: true}\nservices:\n  a: {image: x}\n',
    'services:\n  a:\n    network_mode: "service:b"\n  b: {image: x}\n',
    'services:\n  a:\n    network_mode: "container:x"\n',
])
def test_a_port_published_otherwise_is_not_missed(tmp_path, text):
    (tmp_path / 'c.yml').write_text(text)
    with pytest.raises(AssertionError):
        for port in composed(str(tmp_path / 'c.yml')):
            assert port.startswith(BIND), port


def services_of(workflow):
    """A workflow's services and job containers, by where they are."""
    for job_name, job in (load(workflow).get('jobs') or {}).items():
        for name, service in (job.get('services') or {}).items():
            yield '{} {} {}'.format(workflow, job_name, name), service
        if isinstance(job.get('container'), dict):
            yield '{} {} container'.format(workflow, job_name), job['container']


def steps_of(workflow):
    """What a workflow's steps run."""
    for job in (load(workflow).get('jobs') or {}).values():
        for step in job.get('steps') or []:
            if isinstance(step.get('run'), str):
                yield step['run']


#: The workflows, as paths of the checkout.
WORKFLOWS = sorted(os.path.relpath(path, ROOT) for path in glob.glob(os.path.join(ROOT, '.github', 'workflows', '*.y*ml')))


@pytest.mark.parametrize('workflow', WORKFLOWS)
def test_and_the_runners_services(workflow):
    for where, service in services_of(workflow):
        for port in ports_of(service, where):
            assert port.startswith('127.0.0.1:'), (where, port)
        # its options are a docker create's
        options = ['docker', 'create'] + shlex.split(service.get('options') or '')
        assert not the_whole_host([options]), where
        for port in run_published([options]):
            assert port.startswith('127.0.0.1:'), (where, port)


def test_of_which_each_is_found():
    services = {workflow: [where for where, _ in services_of(workflow)] for workflow in WORKFLOWS}
    assert len(services['.github/workflows/tests.yml']) == 2
    assert len(services['.github/workflows/pack-check.yml']) == 1


def test_and_the_runner_reaches_it_at_127_0_0_1():
    # its own OpenSearch, from the runner: localhost is ::1 first
    workflow = open(os.path.join(ROOT, '.github', 'workflows', 'pack-check.yml')).read()
    assert 'localhost:5920' not in workflow and '127.0.0.1:59201/_cluster/health' in workflow


def words_of(line):
    """
    A line's commands, each its words, as a shell splits them: at ;, &&,
    || and | outside quotes. Words lose the quotes, and the commas and
    brackets at the ends of a list's items -- not an address's, [::]:9200.
    A line no shell would read (a quote unclosed, of prose) is split at
    spaces and those.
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


def commands(text, python=False):
    """
    The commands of a text, each its words: lines continued by a backslash
    joined; of Python, each list or tuple of strings too, across lines.
    """
    for line in text.replace('\r\n', '\n').replace('\\\n', ' ').splitlines():
        yield from words_of(line)
    if python:
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return
        for node in ast.walk(tree):
            if isinstance(node, (ast.List, ast.Tuple)) and any(
                    isinstance(item, ast.Constant) and isinstance(item.value, str) for item in node.elts):
                # what is not a string -- a name, a call -- is a word of no value
                yield [item.value if isinstance(item, ast.Constant) and isinstance(item.value, str) else '?'
                       for item in node.elts]


def containers(listed):
    """
    Of commands, those that run a container: docker, podman, nerdctl or
    docker-compose run or create -- of a variable too, "${DOCKER}" or
    ${DOCKER:-docker}.
    """
    def runner(word):
        word = re.sub(r'^\$\{?([^}:]*)(?::-([^}]*))?\}?$', lambda m: m.group(2) or m.group(1), word)
        return re.search(r'(?:^|[^\w])(?:docker|podman|nerdctl)(?:-compose)?$', word, re.I)

    for words in listed:
        if any(runner(word) for word in words) and any(word in ('run', 'create') for word in words):
            yield words


def run_published(listed):
    """
    What the containers of commands publish with -p or --publish, however
    written: grouped (-dp), attached (-p9200:9200, -p=, --publish=) -- any
    value, a variable's too, which is every interface's unless it is
    127.0.0.1's. A -p of another program's (mkdir -p, psql -p) is not one.
    """
    found = []
    for words in containers(listed):
        for at, word in enumerate(words):
            flag = re.fullmatch(r'-[a-oq-zA-Z]*p=?(.*)', word) or re.fullmatch(r'--publish(?:=(.*))?', word)
            if flag:
                found.append(flag.group(1) or (words[at + 1] if at + 1 < len(words) else ''))
    return found


def the_whole_host(listed):
    """Whether the containers of commands publish every port they have, or are given the host's network."""
    for words in containers(listed):
        for at, word in enumerate(words):
            if re.fullmatch(r'(?:-[a-zA-Z]*P[a-zA-Z]*|--publish-all)(?:=true)?|--net(?:work)?=host', word):
                return True
            if word in ('--net', '--network', '--net=', '--network=') and words[at + 1:at + 2] == ['host']:
                return True
    return False


def running():
    """
    What can run a container, as commands: every text file git tracks --
    the scripts, the Makefile, the tests, what the docs say to run, the
    workflows' steps -- but this one, whose examples are what it refuses.
    """
    for name in tracked():
        path = os.path.join(ROOT, name)
        if os.path.abspath(path) == os.path.abspath(__file__) or not os.path.isfile(path):
            continue
        with open(path, 'rb') as file:
            data = file.read()
        if b'\0' in data:
            continue
        text = data.decode(errors='replace')
        if name in WORKFLOWS:
            yield name, [words for run in steps_of(name) for words in commands(run)]
        else:
            yield name, list(commands(text, python=name.endswith('.py')))


def test_and_the_runners_opensearch_too():
    steps = [words for run in steps_of('.github/workflows/pack-check.yml') for words in commands(run)]
    assert run_published(steps) == ['127.0.0.1:59201:9200']


def test_and_whatever_else_runs_a_container():
    for name, listed in running():
        assert not the_whole_host(listed), name
        for port in run_published(listed):
            assert port.startswith('127.0.0.1:'), (name, port)


@pytest.mark.parametrize('text,ports', [
    ('docker run -d \\\n  --name x \\\n  -p 0.0.0.0:1:2 img', ['0.0.0.0:1:2']),
    ('docker run --publish=9200:9200 -p 127.0.0.1:1:2 img', ['9200:9200', '127.0.0.1:1:2']),
    # Docker's own getting-started form, and a value attached
    ('docker run -dp 9200:9200 img', ['9200:9200']),
    ('docker run -p9200:9200 img', ['9200:9200']),
    ('docker run -d -p=9200:9200 img', ['9200:9200']),
    # any value: a variable's, of no address
    ('docker run -p "${PORT}:9200" img', ['${PORT}:9200']),
    ('docker run -p $PORTS img', ['$PORTS']),
    ('docker run -d -p 9200 img', ['9200']),
    ('docker run -p 9200/udp img', ['9200/udp']),
    ('"$DOCKER" run -p 9200:9200 img', ['9200:9200']),
    ('"${DOCKER}" run -d -p 59201:9200 img', ['59201:9200']),
    ('${DOCKER:-docker} run -p 1:2 img', ['1:2']),
    ('docker-compose -f x.yml run -p 0.0.0.0:9200:9200 os', ['0.0.0.0:9200:9200']),
    ('nerdctl run -p 1:2 img', ['1:2']),
    ('docker run -d \\\r\n  -p 9200:9200 img', ['9200:9200']),
    # after a quoted operator; every IPv6 address's
    ('docker run -e "X=a;b" -p 9200:9200 img', ['9200:9200']),
    ('docker run -d -p [::]:59201:9200 img', ['[::]:59201:9200']),
    ('docker run --publish=[::]:9200:9200 img', ['[::]:9200:9200']),
    # a list of arguments, of a line or of several
    ("subprocess.run(['docker', 'run', '-p', '9200:9200', 'img'])", ['9200:9200']),
    ("subprocess.run([\n    'docker', 'run',\n    '-p', '[::1]:1:2', img])", ['[::1]:1:2']),
    # what is no container's
    ('mkdir -p /mnt/snapshots && systemd-run -p MemoryMax=4G x', []),
    ('docker run -d img\npsql -h 127.0.0.1 -p 55433 -U x', []),
    ('docker exec x mkdir -p /snapshots', []),
    ('scripts/pack_index.py --publish', []),
])
def test_a_docker_run_is_read_however_written(text, ports):
    # of Python, a list of a line is read as a line and as a list
    assert sorted(set(run_published(commands(text, python=True)))) == sorted(ports)


@pytest.mark.parametrize('text', ['docker run -d -P img', 'docker run --publish-all img',
                                  'docker run --net=host img', 'docker run --network host img',
                                  'docker run -dP img', 'docker run -d \\\n  -P img',
                                  'docker run --network="host" img', 'docker run --publish-all=true img',
                                  'docker run -P=true img'])
def test_and_the_whole_host_is_seen(text):
    assert the_whole_host(commands(text))


def test_but_not_grep_p():
    assert not the_whole_host(commands('grep -P "x" file'))
    assert not the_whole_host(commands('docker run -d img\ngrep -P "x" file'))


@pytest.mark.parametrize('options', ['-p 9300:9300 --health-cmd x', '--health-cmd "curl x || exit 1" --network host',
                                     '--publish=9300:9300'])
def test_a_services_options_are_read_as_a_containers(tmp_path, monkeypatch, options):
    (tmp_path / 'w.yml').write_text(yaml.safe_dump({'jobs': {'j': {'services': {'s': {
        'image': 'x', 'ports': ['127.0.0.1:1:2'], 'options': options}}}}}))
    monkeypatch.setattr(sys.modules[__name__], 'ROOT', str(tmp_path))
    with pytest.raises(AssertionError):
        test_and_the_runners_services('w.yml')


def test_the_scripts_reach_opensearch_at_127_0_0_1():
    # curl tries ::1 for localhost first, which Docker no longer holds
    for name in ('country-db.sh', 'repair-packs.sh', 'pack_check_ci.sh'):
        text = open(os.path.join(ROOT, 'scripts', name)).read()
        assert 'localhost:5920' not in text and '127.0.0.1:59201' in text, name
