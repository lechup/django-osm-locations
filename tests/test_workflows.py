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


def test_and_for_a_code_releases_tag_not_a_packs():
    # a filter of branches alone runs nothing for a tag: v0.4.28 would go out
    # untested; and v* is the Vatican's pack too, va-2026-12-12
    import fnmatch

    # the line's whole list: a pattern holds brackets of its own
    patterns = re.search(r"^\s+tags:\s*\[(.*)\]\s*$", workflow('tests.yml'), re.M).group(1)
    patterns = [p.strip().strip("'\"") for p in patterns.split(',')]
    tested = [tag for tag in ('v0.4.28', 'v1.0.0', 'va-2026-12-12', 'vn-2027-01-01', 'pl-2026-12-17', 'packs')
              if any(fnmatch.fnmatchcase(tag, p) for p in patterns)]
    assert tested == ['v0.4.28', 'v1.0.0']


def test_the_pins_are_moved_by_pull_requests_of_the_actions_alone():
    # alerts cover no action pinned by commit: Dependabot's updates do
    with open(os.path.join(ROOT, '.github', 'dependabot.yml')) as file:
        text = file.read()
    assert re.findall(r'package-ecosystem:\s*(\S+)', text) == ['github-actions']
