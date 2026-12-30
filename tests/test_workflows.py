"""
The workflows run what PyPI serves, on every pull request: with a token
that reads the code alone, and actions pinned by commit, which a tag moved
later does not change.
"""
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOWS = ['tests.yml', 'pack-check.yml']


def workflow(name):
    with open(os.path.join(ROOT, '.github', 'workflows', name)) as file:
        return file.read()


@pytest.mark.parametrize('name', WORKFLOWS)
def test_its_token_reads_and_no_more_unless_a_job_says(name):
    text = workflow(name)
    assert re.search(r'^permissions:\s*\n\s+contents:\s*read\s*$', text, re.M), name


@pytest.mark.parametrize('name', WORKFLOWS)
def test_every_action_by_commit(name):
    used = re.findall(r'uses:\s*(\S+)', workflow(name))
    assert used
    for action in used:
        assert re.fullmatch(r'[\w.-]+/[\w.-]+@[0-9a-f]{40}', action), action


@pytest.mark.parametrize('name', WORKFLOWS)
def test_no_checkout_keeps_its_credentials(name):
    text = workflow(name)
    for step in re.findall(r'uses:\s*actions/checkout@\S+.*?(?=\n\s+- |\Z)', text, re.S):
        assert 'persist-credentials: false' in step


def test_the_tests_end_and_run_once_for_a_pull_request():
    text = workflow('tests.yml')
    assert re.search(r'timeout-minutes:\s*\d+', text)
    assert re.search(r'^\s+push:\s*\n\s+branches:\s*\[master\]', text, re.M)


def test_and_for_a_code_releases_tag():
    # a filter of branches alone runs nothing for a tag: v0.4.28 would go out untested
    assert re.search(r"^\s+tags:\s*\['v\*'\]", workflow('tests.yml'), re.M)
