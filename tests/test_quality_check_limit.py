"""
The search limit the API check asks with: the API's own raised to 10 s, never cut.
"""
import pytest

from django_osm_locations.quality import api_check


@pytest.mark.parametrize('configured, asked', [
    ('2s', '10s'),          # the API's default: de's listing past it under load
    ('500ms', '10s'),
    ('30s', '30s'),         # longer is kept
    ('1m', '1m'),
    ('10s', '10s'),
    (None, None),           # no limit is kept
    ('', ''),
    ('soon', 'soon'),       # not understood: kept, as the API sends it
])
def test_the_limit_is_only_raised(configured, asked):
    assert api_check.check_limit(configured) == asked


def test_time_units():
    assert api_check.seconds('2s') == 2
    assert api_check.seconds('1500ms') == 1.5
    assert api_check.seconds('2m') == 120
    assert api_check.seconds(None) is None
