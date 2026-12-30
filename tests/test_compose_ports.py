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
    """The ports a compose file publishes, as written."""
    found, within = [], False
    for line in open(os.path.join(ROOT, path)):
        if re.match(r'^\s+ports:\s*$', line):
            within = True
            continue
        item = re.match(r'^\s+-\s+"?([^"#]+?)"?\s*$', line) if within else None
        if item:
            found.append(item.group(1))
        elif within and not re.match(r'^\s+#', line):
            within = False
    return found


@pytest.mark.parametrize('path', ['docker-compose.local.yml', 'docker-compose.test.yml'])
def test_every_port_of_a_stack_is_this_machines_alone(path):
    ports = published(path)
    assert len(ports) == 2
    for port in ports:
        assert port.startswith('${LOCATIONS_BIND:-127.0.0.1}:'), port


def test_and_the_runners_opensearch_too():
    workflow = open(os.path.join(ROOT, '.github', 'workflows', 'pack-check.yml')).read()
    assert re.findall(r'docker run [^\n]*?\s-p\s+(\S+)', workflow) == ['127.0.0.1:59201:9200']


@pytest.mark.parametrize('name,count', [('tests.yml', 2), ('pack-check.yml', 1)])
def test_and_the_runners_services(name, count):
    ports = published(os.path.join('.github', 'workflows', name))
    assert len(ports) == count
    for port in ports:
        assert port.startswith('127.0.0.1:'), port


def test_the_scripts_reach_opensearch_at_127_0_0_1():
    # curl tries ::1 for localhost first, which Docker no longer holds
    for name in ('country-db.sh', 'repair-packs.sh', 'pack_check_ci.sh'):
        text = open(os.path.join(ROOT, 'scripts', name)).read()
        assert 'localhost:5920' not in text and '127.0.0.1:59201' in text, name
