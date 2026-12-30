"""
The stacks' ports, published on this machine alone: their credentials are
fixed and OpenSearch asks for none, and Docker's publishing goes around the
host's firewall.
"""
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def published(path):
    """
    The ports a compose file publishes, as written: of block lists, the only
    form these files use -- a flow list, or the host's network, fails here.
    """
    text = open(os.path.join(ROOT, path)).read()
    assert not re.search(r'^[ \t]+ports:[ \t]*[^ \t\n#]', text, re.MULTILINE), 'ports: as a flow list in ' + path
    assert not re.search(r'network_mode:\s*["\']?host', text), 'network_mode: host in ' + path
    found, within, keys = [], False, 0
    for line in text.splitlines(True):
        if re.match(r'^\s+ports:\s*(#.*)?$', line):
            within, keys = True, keys + 1
            continue
        # a port's form: a number, an address, a variable -- not a folded scalar
        item = re.match(r'^\s+-\s+["\']?([0-9$\[][^"\'#\s]*)["\']?\s*(#.*)?$', line) if within else None
        if item:
            found.append(item.group(1))
        elif within and not re.match(r'^\s*(#.*)?$', line):
            within = False
    # every ports: key read as a list above, of one item at least
    assert keys == len(re.findall(r'^\s+ports:', text, re.MULTILINE)), 'a ports: key not read in ' + path
    assert keys <= len(found), 'a ports: list not read in ' + path
    return found


@pytest.mark.parametrize('path', ['docker-compose.local.yml', 'docker-compose.test.yml'])
def test_every_port_of_a_stack_is_this_machines_alone(path):
    ports = published(path)
    assert len(ports) == 2
    for port in ports:
        assert port.startswith('${LOCATIONS_BIND:-127.0.0.1}:'), port


def run_published(text):
    """What docker run publishes in a workflow or a script, however written: -p, --publish, -P."""
    joined = re.sub(r'\\\n\s*', ' ', text)
    assert not re.search(r'docker (?:container )?(?:run|create)\b[^\n]*\s(?:-P|--publish-all)\b', joined), \
        'every port published'
    return [match.group(1) for match in re.finditer(
        r'docker (?:container )?(?:run|create)\b[^\n]*?\s(?:-p|--publish)(?:\s+|=)(\S+)', joined)] + \
        [match.group(1) for line in joined.splitlines() if re.search(r'docker (?:container )?(?:run|create)\b', line)
         for match in list(re.finditer(r'\s(?:-p|--publish)(?:\s+|=)(\S+)', line))[1:]]


def test_and_the_runners_opensearch_too():
    workflow = open(os.path.join(ROOT, '.github', 'workflows', 'pack-check.yml')).read()
    assert run_published(workflow) == ['127.0.0.1:59201:9200']


def test_and_whatever_else_runs_a_container():
    paths = [os.path.join('.github', 'workflows', name) for name in os.listdir(os.path.join(ROOT, '.github', 'workflows'))]
    paths += [os.path.join('scripts', name) for name in os.listdir(os.path.join(ROOT, 'scripts'))
              if os.path.isfile(os.path.join(ROOT, 'scripts', name))]
    paths += ['Makefile']
    for path in paths:
        for port in run_published(open(os.path.join(ROOT, path), errors='replace').read()):
            assert port.startswith('127.0.0.1:'), (path, port)


@pytest.mark.parametrize('text,ports', [
    ('docker run -d \\\n  --name x \\\n  -p 0.0.0.0:1:2 img', ['0.0.0.0:1:2']),
    ('docker run --publish=9200:9200 -p 127.0.0.1:1:2 img', ['9200:9200', '127.0.0.1:1:2']),
])
def test_a_docker_run_is_read_however_written(text, ports):
    assert sorted(run_published(text)) == sorted(ports)
    with pytest.raises(AssertionError):
        run_published('docker run -d -P img')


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
])
def test_a_port_published_otherwise_is_not_missed(tmp_path, text):
    (tmp_path / 'c.yml').write_text(text)
    with pytest.raises(AssertionError):
        published(str(tmp_path / 'c.yml'))


def test_nor_one_after_a_comment(tmp_path):
    (tmp_path / 'c.yml').write_text('services:\n  a:\n    ports:  # kibana\n      - "5601:5601"  # x\n'
                                    '      # more\n      - 127.0.0.1:1:2\n    image: x\n')
    assert published(str(tmp_path / 'c.yml')) == ['5601:5601', '127.0.0.1:1:2']


def test_the_scripts_reach_opensearch_at_127_0_0_1():
    # curl tries ::1 for localhost first, which Docker no longer holds
    for name in ('country-db.sh', 'repair-packs.sh', 'pack_check_ci.sh'):
        text = open(os.path.join(ROOT, 'scripts', name)).read()
        assert 'localhost:5920' not in text and '127.0.0.1:59201' in text, name
