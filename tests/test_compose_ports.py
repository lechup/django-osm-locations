"""
The stacks' ports, published on this machine alone: their credentials are
fixed and OpenSearch asks for none, and Docker's publishing goes around the
host's firewall.

The compose files and the workflows are read as YAML, so anchors, flow
mappings and the long syntax are what Compose and Actions read. Of what
else starts a container, the two that do -- pack-check's cluster and the
README's trial one -- are read as a shell reads them; a new one is checked
by its review, not by a reader of every file.
"""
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


def load(path):
    with open(os.path.join(ROOT, path)) as file:
        return yaml.safe_load(file) or {}


def ports_of(service, where):
    """
    The ports a service publishes, each as the short syntax writes it: the
    long syntax (which has no host_ip unless written) is refused here, and
    so is the host's network, or another container's, which may be it.
    """
    assert isinstance(service, dict), where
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
    for key, network in (stack.get('networks') or {}).items():
        # the predefined host network, by its key or under a name of its own
        network = network or {}
        external = network.get('external')
        names = {network.get('name'), network.get('driver'),
                 external.get('name') if isinstance(external, dict) else None}
        assert 'host' not in names and not (key == 'host' and external), 'network {} in {}'.format(key, path)
    found = []
    for name, service in (stack.get('services') or {}).items():
        where = '{} {}'.format(path, name)
        # another file's service publishes that file's ports too
        assert 'extends' not in service, 'extends in ' + where
        found += ports_of(service, where)
    return found


def test_the_stacks_are_every_compose_file_of_the_repository():
    if not os.path.exists(os.path.join(ROOT, '.git')):
        pytest.skip('not a git checkout')
    # git that does not answer in a checkout (another owner's) fails here
    listed = subprocess.run(['git', 'ls-files', '-z', '--', '*compose*.y*ml'], cwd=ROOT,
                            capture_output=True, check=True).stdout.decode()
    # one of a directory too: a stack, read here, or none
    assert sorted(name for name in listed.split('\0') if name) == STACKS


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
    # the host's network by its key or a name of its own, or another container's
    'networks:\n  default: {name: host, external: true}\nservices:\n  a: {image: x}\n',
    'networks:\n  host: {external: true}\nservices:\n  a: {image: x, networks: [host]}\n',
    'networks:\n  n: {external: {name: host}}\nservices:\n  a: {image: x, networks: [n]}\n',
    'services:\n  a:\n    network_mode: "service:b"\n  b: {image: x}\n',
    'services:\n  a:\n    network_mode: "container:x"\n',
])
def test_a_port_published_otherwise_is_not_missed(tmp_path, text):
    (tmp_path / 'c.yml').write_text(text)
    with pytest.raises(AssertionError):
        for port in composed(str(tmp_path / 'c.yml')):
            assert port.startswith(BIND), port


def containers(text):
    """
    The docker run and create commands of a shell text, each its words:
    lines continued by a backslash joined, those begun with docker (a
    script's, a doc's example; not its prose) split as a shell splits them.
    """
    for line in text.replace('\r\n', '\n').replace('\\\n', ' ').splitlines():
        if not re.match(r'\s*(?:sudo\s+)?docker\s', line):
            continue
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split, lexer.commenters = True, ''
        command = []
        for token in list(lexer) + [';']:
            if re.fullmatch(r'[;|&]+', token):
                if 'docker' in command and ('run' in command or 'create' in command):
                    yield command
                command = []
            else:
                command.append(token)


def published(commands):
    """
    What commands publish with -p or --publish, however written: grouped
    (-dp), attached (-p9200:9200, -p=, --publish=), any value -- one of no
    address, or a variable's, is every interface's.
    """
    found = []
    for words in commands:
        for at, word in enumerate(words):
            flag = re.fullmatch(r'-[a-oq-zA-Z]*p=?(.*)', word) or re.fullmatch(r'--publish(?:=(.*))?', word)
            if flag:
                found.append(flag.group(1) or (words[at + 1] if at + 1 < len(words) else ''))
    return found


def given_the_host(commands):
    """
    Whether commands publish every port of a container (-P), or give it a
    network that is not a name written: the host's, another container's, a
    variable's.
    """
    for words in commands:
        for at, word in enumerate(words):
            if re.fullmatch(r'(?:-[a-zA-Z]*P[a-zA-Z]*|--publish-all)(?:=true)?', word):
                return True
            network = re.fullmatch(r'--net(?:work)?(?:=(.*))?', word)
            if network:
                value = network.group(1) or (words[at + 1] if at + 1 < len(words) else '')
                if not re.fullmatch(r'[\w.-]+', value) or value == 'host':
                    return True
    return False


#: The workflows, as paths of the checkout.
WORKFLOWS = sorted(os.path.relpath(path, ROOT) for path in glob.glob(os.path.join(ROOT, '.github', 'workflows', '*.y*ml')))


def services_of(workflow):
    """A workflow's services and job containers, by where they are."""
    for job_name, job in (load(workflow).get('jobs') or {}).items():
        for name, service in (job.get('services') or {}).items():
            yield '{} {} {}'.format(workflow, job_name, name), service
        if isinstance(job.get('container'), dict):
            yield '{} {} container'.format(workflow, job_name), job['container']


@pytest.mark.parametrize('workflow', WORKFLOWS)
def test_and_the_runners_services(workflow):
    for where, service in services_of(workflow):
        for port in ports_of(service, where):
            assert port.startswith('127.0.0.1:'), (where, port)
        # its options are a docker create's
        options = [['docker', 'create'] + shlex.split(service.get('options') or '')]
        assert not given_the_host(options), where
        for port in published(options):
            assert port.startswith('127.0.0.1:'), (where, port)


def test_of_which_each_is_found():
    services = {workflow: [where for where, _ in services_of(workflow)] for workflow in WORKFLOWS}
    assert len(services[os.path.join('.github', 'workflows', 'tests.yml')]) == 2
    assert len(services[os.path.join('.github', 'workflows', 'pack-check.yml')]) == 1


@pytest.mark.parametrize('options', ['-p 9300:9300 --health-cmd x', '--health-cmd "curl x || exit 1" --network host',
                                     '--publish=9300:9300', '--network container:x'])
def test_a_services_options_are_read_as_a_containers(tmp_path, monkeypatch, options):
    (tmp_path / 'w.yml').write_text(yaml.safe_dump({'jobs': {'j': {'services': {'s': {
        'image': 'x', 'ports': ['127.0.0.1:1:2'], 'options': options}}}}}))
    monkeypatch.setattr(sys.modules[__name__], 'ROOT', str(tmp_path))
    with pytest.raises(AssertionError):
        test_and_the_runners_services('w.yml')


def test_and_pack_checks_cluster_too():
    steps = load(os.path.join('.github', 'workflows', 'pack-check.yml'))
    runs = '\n'.join(step.get('run') or '' for job in steps['jobs'].values() for step in job.get('steps') or [])
    started = list(containers(runs))
    assert len(started) == 1 and not given_the_host(started)
    assert published(started) == ['127.0.0.1:59201:9200']


def test_and_the_readmes_trial_one():
    started = list(containers(open(os.path.join(ROOT, 'README.md')).read()))
    assert len(started) == 1 and not given_the_host(started)
    assert published(started) == ['127.0.0.1:9200:9200']


@pytest.mark.parametrize('text,ports', [
    ('docker run -d \\\n  --name x \\\n  -p 0.0.0.0:1:2 img', ['0.0.0.0:1:2']),
    ('docker run --publish=9200:9200 -p 127.0.0.1:1:2 img', ['9200:9200', '127.0.0.1:1:2']),
    ('docker run -dp 9200:9200 img', ['9200:9200']),
    ('docker run -p9200:9200 img', ['9200:9200']),
    ('docker run -d -p=9200:9200 img', ['9200:9200']),
    ('docker run -p $PORTS img', ['$PORTS']),
    ('docker run -e "X=a;b" -p 9200:9200 img', ['9200:9200']),
    ('docker run -d \\\r\n  -p 9200:9200 img', ['9200:9200']),
    ('docker run -d img\npsql -h 127.0.0.1 -p 55433 -U x', []),
])
def test_a_docker_run_is_read_as_a_shell_reads_it(text, ports):
    assert published(list(containers(text))) == ports


@pytest.mark.parametrize('text', ['docker run -dP img', 'docker run --publish-all=true img',
                                  'docker run --network="host" img', 'docker run --net host img',
                                  'docker run --network container:x img', 'docker run --network "${NET:-host}" img'])
def test_and_the_whole_host_is_seen(text):
    assert given_the_host(list(containers(text)))


def test_the_runner_reaches_it_at_127_0_0_1():
    # its own OpenSearch, from the runner: localhost is ::1 first
    workflow = open(os.path.join(ROOT, '.github', 'workflows', 'pack-check.yml')).read()
    assert 'localhost:5920' not in workflow and '127.0.0.1:59201/_cluster/health' in workflow


def test_the_scripts_reach_opensearch_at_127_0_0_1():
    # curl tries ::1 for localhost first, which Docker no longer holds
    for name in ('country-db.sh', 'repair-packs.sh', 'pack_check_ci.sh'):
        text = open(os.path.join(ROOT, 'scripts', name)).read()
        assert 'localhost:5920' not in text and '127.0.0.1:59201' in text, name
