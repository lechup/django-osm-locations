"""
Judge a new pack against the old one, and write what was measured of both.

    locations_compare_packs <iso> <old pack> <new pack> <check dir> [--verdicts verdicts.jsonl]

Reads what the checks wrote into the directory (see quality.judge), prints
PUBLISH or HOLD with the reasons, appends the verdict to ``--verdicts`` when
given, and writes ``quality.json`` beside the checks (see quality.report).
Exits 0 to publish and 1 to hold, as judge.py did.
"""
import json
import os
import subprocess
import sys

from django.core.management.base import BaseCommand

import django_osm_locations

from ...quality import judge, report


def source_commit():
    """The commit of the code running, when it runs from a git checkout; None otherwise."""
    here = os.path.dirname(os.path.abspath(django_osm_locations.__file__))
    try:
        found = subprocess.run(['git', '-C', here, 'rev-parse', 'HEAD'], capture_output=True, text=True,
                               timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = found.stdout.strip()
    return sha if found.returncode == 0 and len(sha) == 40 else None


class Command(BaseCommand):
    help = 'Judge a new pack against the old one, and write quality.json.'

    def add_arguments(self, parser):
        parser.add_argument('iso', help="The pack's country token: pl, us-ny.")
        parser.add_argument('old', help='The pack it replaces: pl-2026-11-29.')
        parser.add_argument('new', help='The pack judged: pl-2026-12-07.')
        parser.add_argument('dir', help='Where the checks wrote their results.')
        parser.add_argument('--verdicts', help='A JSON lines file the verdict is appended to.')
        parser.add_argument('--quality', help='Where quality.json goes; the check directory by default.')
        parser.add_argument('--built-with', default=django_osm_locations.__version__,
                            help='The version that built the pack; the one running by default.')
        parser.add_argument('--commit', help='The commit that built it; the checkout running by default.')

    def handle(self, *args, **options):
        iso, old, new, here = options['iso'], options['old'], options['new'], options['dir']
        verdict = judge.judge(iso, old, new, here)
        if options['verdicts']:
            with open(options['verdicts'], 'a', encoding='utf-8') as f:
                f.write(json.dumps(verdict, ensure_ascii=False) + '\n')
        quality = report.build(iso, old, new, here, verdict, built_with=options['built_with'],
                               commit=options['commit'] or source_commit())
        report.write(quality, options['quality'] or os.path.join(here, 'quality.json'))
        self.stdout.write(judge.verdict_line(verdict))
        if not verdict['publish']:
            sys.exit(1)
