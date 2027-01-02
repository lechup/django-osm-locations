import math
from datetime import datetime

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction, connection
from django.db.models import F
from django.utils.text import slugify
from ...utils.duplicates import SAME_HOUSE_METRES
from ...utils.progress import progress
from ...utils.bulk_writes import relax_durability
from ...utils.query_log import stop_logging_queries
from ...utils.recalc_scope import (
    METRES_PER_DEGREE, ORPHAN_METRES, RecalcScope, assigned, cos_lat, flattened, metres_between,
    placeless, within_reach,
)

from .. import Address, Country, CountrySubarea, Place, PlaceSubarea, Street
from ...registries import registry_token_sql
from .locations_clip_borders_to_land import SIMPLIFY_DEGREES, Command as Clip, land_polygons_table


class Command(BaseCommand):
    help = "Recalculate all denormalized fields for locations objects like CountrySubarea.country."

    #: The hierarchy, coarsest first. Address is last because nothing sits
    #: below a house number, and it is the level that lets a full parent path
    #: be printed: Polska > pomorskie > Gdansk > Lakowa > Lakowa 5.
    DENORMALIZED_MODEL_CLASSES = [
        Country, CountrySubarea, Place, PlaceSubarea, Street, Address,
    ]
    #: Sources for the point-in-polygon push-down, which needs a border.
    #: Street has none -- it has lines -- so an address gets its street by
    #: name (update_address_street_field) rather than by containment.
    MODEL_CLASSES_TO_UPDATE = DENORMALIZED_MODEL_CLASSES[:4]
    MODEL_CLASSES_TO_CLEAN = DENORMALIZED_MODEL_CLASSES[1:]
    MODEL_CASSES_TO_SEARCH_UPDATE = DENORMALIZED_MODEL_CLASSES
    #: Which descendants each ancestor is pushed onto by containment.
    #:
    #: Address and Street are absent from the top levels on purpose. Both used
    #: to be in all four, and measured on this data a street was rewritten 7.01
    #: times per row and an address 3.89 -- because a row in a place is in that
    #: place's country and country subarea by construction, so those passes were
    #: computing what a join already knew. inherit_address_ancestry_from_place
    #: and inherit_street_ancestry_from_place do the joins; after the first of
    #: them an address is rewritten 1.00 times. Their place subarea stays a
    #: containment test, because there is nothing above a place subarea to
    #: inherit from.
    DENORMALIZED_MODEL_CLASSES_TO_UPDATE_DICT = {
        'Country': [CountrySubarea, Place, PlaceSubarea],
        'CountrySubarea': [CountrySubarea, Place, PlaceSubarea],
        'Place': [Place, PlaceSubarea, Street],
        'PlaceSubarea': [PlaceSubarea, Street, Address],
    }

    def add_arguments(self, parser):
        parser.add_argument(
            'types', nargs='*',
            help='Ancestor models to push down. Defaults to all of them.',
        )
        parser.add_argument(
            '--one-pass', action='store_true', default=False,
            help='Push a whole ancestor level down in one statement instead of '
                 'one per ancestor row. Fewer row rewrites -- a street inside a '
                 'voivodeship, a county and a commune is rewritten once rather '
                 'than three times -- but it sorts every match and hash-joins '
                 'the whole table, which the planner costs as 21 million rows '
                 'for addresses. Off by default because it has not been shown '
                 'to be faster; turn it on to measure.',
        )
        parser.add_argument(
            '-a',
            '--all',
            action='store_true',
            default=False,
            help='Calculate all fields even those that currently have value. By default we select only those locations'
                 'that have all denorm fields unset (len = 0).'
        )
        parser.add_argument(
            '--no-clean-before', action='store_true', default=False,
            help='Do not blank the denormalised arrays first. For a caller that '
                 'cleans once around several partial runs.',
        )
        parser.add_argument(
            '--no-clean-after', action='store_true', default=False,
            help='Leave the placeholder element in place for a later pass to strip.',
        )
        parser.add_argument(
            '--no-search-vector', action='store_true', default=False,
            help='Skip rebuilding the search vectors, which are only correct '
                 'once every ancestor has been pushed down.',
        )
        parser.add_argument(
            '--search-vector-only', action='store_true', default=False,
            help='Only rebuild the search vectors, from the ancestry the rows '
                 'have: what a run on its own can still do right.',
        )

    @classmethod
    def selected_model_classes(cls, names):
        """
        The ancestor models to push down, by name, defaulting to all of them.

        Only the four that have descendants can be selected: nothing sits below
        a Street, so it is written to but never written from.
        """
        if not names:
            return list(cls.MODEL_CLASSES_TO_UPDATE)
        wanted = {name.lower() for name in names}
        chosen = [m for m in cls.MODEL_CLASSES_TO_UPDATE if m.__name__.lower() in wanted]
        unknown = wanted - {m.__name__.lower() for m in cls.MODEL_CLASSES_TO_UPDATE}
        if unknown:
            raise CommandError('not an ancestor model: {}. Choose from {}.'.format(
                ', '.join(sorted(unknown)),
                ', '.join(m.__name__ for m in cls.MODEL_CLASSES_TO_UPDATE),
            ))
        return chosen

    @classmethod
    def get_sql_for_update_denorm_fields(cls, model_name, field_name, ancestor_table):
        """
        Build the denormalisation UPDATE.

        Only table and column names are interpolated -- all from model class
        names, never from data. The name, slug and the ancestor's id travel as
        bound parameters.

        The border is read from the database rather than sent to it. It used
        to travel as ``obj.border.hexewkb``: the geometry was loaded into
        Python, hex-encoded to roughly twice its size, and shipped back for
        the server to parse again -- once per descendant table. That was
        tolerable while borders were small, and stopped being tolerable the
        moment they were clipped to the coastline, which took the United
        Kingdom's border from 67,000 vertices to 2.2 million: a single
        statement carrying a 72MB string, four times over, with the whole
        hierarchy amounting to about a gigabyte of transient strings per pass.
        The user session was killed by systemd-oomd under the resulting memory
        pressure. A subquery on the primary key costs three small parameters
        and resolves to an InitPlan, evaluated once.
        """
        return """
            UPDATE "locations_{model_name}" SET {field_name} =
            array_cat({field_name}, ARRAY[ARRAY[%(name)s, %(slug)s]]::varchar[]) WHERE
              ST_Intersects(center, (SELECT border FROM "{ancestor_table}" WHERE id = %(id)s)){same_level}{region}{scope}
            ;
        """.format(**{
            'model_name': model_name,
            'field_name': field_name,
            'ancestor_table': ancestor_table,
            'same_level': cls.sql_for_same_level(model_name, ancestor_table),
            'region': cls.sql_for_no_smaller_region(
                model_name, ancestor_table, 'area',
                '(SELECT area FROM "{}" WHERE id = %(id)s)'.format(ancestor_table)),
            'scope': RecalcScope.sql(model_name, '"locations_{}"'.format(model_name)),
        })

    #: How much larger than a region a place may measure and still be in it:
    #: the same border, read twice, can come out a hair apart.
    REGION_AREA_SLACK = 1.001

    @classmethod
    def sql_for_no_smaller_region(cls, model_name, ancestor_table, area, ancestor_area):
        """
        A region is no ancestor of a place larger than itself.

        A place is pushed under a region by its centre, and the centre of a
        city mapped as a region can lie in one of its own districts. Praha,
        496 km2 and a place since #31, has its centre in obvod Praha 1, a
        country subarea of 5.5 km2, so Praha and every street in it were in
        obvod Praha 1 (cz-2026-12-05). Across 51 packs it was so for six
        cities, and only those: Praha, Bratislava and Košice under one of
        their okresy, Sarajevo under Općina Centar, Gəncə under Nizami rayonu,
        and Шахтарське in Ukraine. A region holds its places, so it is at
        least as large as each of them.
        """
        if ancestor_table != 'locations_countrysubarea' or model_name not in ('place', 'placesubarea'):
            return ''
        return '\n              AND coalesce({}, 0) <= {} * coalesce({}, 0)'.format(
            area, cls.REGION_AREA_SLACK, ancestor_area)

    @staticmethod
    def sql_for_same_level(model_name, ancestor_table):
        """
        What a level pushed onto itself also has to check.

        A country subarea is pushed onto the country subareas inside it, a
        place onto places, a place subarea onto place subareas, and the test is
        only that the descendant's centre lies in the ancestor's border. Every
        row's centre lies in its own border, so every one of them listed itself
        as its own ancestor: Kazimierz under Kazimierz, "powiat krakowski" at
        the end of its own path. And a centre can lie in something smaller: the
        middle of powiat krakowski, which rings Kraków, is in gmina Zabierzów,
        so the gmina became the powiat's ancestor. An ancestor on the same
        level is a different row, and larger.
        """
        if ancestor_table != 'locations_{}'.format(model_name):
            return ''
        return (
            '\n              AND id <> %(id)s'
            '\n              AND coalesce(area, 0) < coalesce('
            '(SELECT area FROM "{}" WHERE id = %(id)s), 0)'.format(ancestor_table)
        )

    @classmethod
    def get_sql_for_update_denorm_fields_in_one_pass(cls, model_name, field_name,
                                                     ancestor_table):
        """
        Push one whole ancestor level down in a single statement.

        The per-ancestor version issues one UPDATE for every ancestor row:
        3,040 country subareas across five descendant tables is 15,200
        statements, and a descendant contained by a voivodeship, a county and
        a commune -- all three being CountrySubarea -- is rewritten three
        times. Every rewrite is a new row version, and because the table is
        packed at fillfactor 100 with seventeen indexes on it, none of which
        covers the denormalised arrays, each one also maintains all seventeen.

        Aggregating first rewrites each row once per level instead of once per
        matching ancestor. The order is what the slug pass depends on: it reads
        the first pair, and the ancestors were iterated largest-first, so the
        aggregate is ordered as ``ancestor_order`` orders them.

        ``array_agg`` of a two-element array builds the same N x 2 shape the
        column already holds, so ``array_cat`` appends it as further rows.
        """
        return """
            UPDATE "locations_{model_name}" AS d
            SET {field_name} = array_cat(d.{field_name}, a.pairs)
            FROM (
                SELECT d2.id,
                       array_agg(ARRAY[anc.name, anc.slug]::varchar[]
                                 ORDER BY anc.area DESC NULLS LAST{level}, anc.id) AS pairs
                FROM "locations_{model_name}" d2
                JOIN "{ancestor_table}" anc
                  ON anc.border IS NOT NULL
                 AND ST_Intersects(d2.center, anc.border){not_merged}{same_level}{region}
                GROUP BY d2.id
            ) AS a
            WHERE d.id = a.id;
        """.format(model_name=model_name, field_name=field_name, ancestor_table=ancestor_table,
                   **cls.one_pass_clauses(model_name, ancestor_table))

    @classmethod
    def one_pass_clauses(cls, model_name, ancestor_table):
        """What a level pushed down in one statement filters and orders by."""
        return {
            # as in the per-ancestor version: a merged duplicate is not an
            # ancestor, and a level is not its own
            'not_merged': ('' if ancestor_table == 'locations_country'
                           else '\n                 AND NOT anc.is_merged'),
            'same_level': ('' if ancestor_table != 'locations_{}'.format(model_name) else
                           '\n                 AND anc.id <> d2.id'
                           '\n                 AND coalesce(d2.area, 0) < coalesce(anc.area, 0)'),
            'region': cls.sql_for_no_smaller_region(model_name, ancestor_table, 'd2.area', 'anc.area'),
            # of one size, the higher level first, as ancestor_order has it;
            # a country has no level
            'level': ('' if ancestor_table == 'locations_country'
                      else ', anc.admin_level ASC NULLS LAST'),
        }

    @classmethod
    def get_sql_for_clean_denorm_fields(cls, model_name, field_names):
        """
        Strip the placeholder from every denormalised column in one pass.

        This used to be one UPDATE per column. A street has four of them, so
        cleaning up after a recalculation rewrote all 2.8 million rows four
        times over -- about twenty minutes each, and the slowest phase of the
        whole pipeline by a distance. The work per column is trivial; it was
        the repeated full-table rewrite that cost.
        """
        placeholder = "ARRAY[ARRAY['','']]::varchar[]"
        assignments = ',\n                '.join(
            "{field} = CASE WHEN {field} @> {placeholder} "
            "THEN {field}[2:array_upper({field}, 1)] ELSE {field} END".format(
                field=field, placeholder=placeholder,
            )
            for field in field_names
        )
        condition = '\n               OR '.join(
            '{field} @> {placeholder}'.format(field=field, placeholder=placeholder)
            for field in field_names
        )
        return """
            UPDATE "locations_{model_name}" SET
                {assignments}
            WHERE {condition};
        """.format(model_name=model_name, assignments=assignments, condition=condition)

    @classmethod
    @transaction.atomic
    def clean_denorm_fields_after_update(cls):
        """
        Remove dummy empty element {'', ''}, we are adding during cls.clean_denorm_fields_before_update() from all
        denorm fields.
        """
        for model_class_to_clean in cls.MODEL_CLASSES_TO_CLEAN:
            print("{} - cleaning denorm fields after update...".format(model_class_to_clean.__name__))
            sql = cls.get_sql_for_clean_denorm_fields(
                model_class_to_clean.__name__.lower(),
                model_class_to_clean.denorm_fields,
            )
            with connection.cursor() as cursor:
                cursor.execute(sql)

    @staticmethod
    def ancestor_order(model_class):
        """
        The order ancestors are pushed down in: the largest first, since the
        slug pass qualifies by the first pair; of one size, the higher level,
        then the id.

        Two divisions can share one border. Ireland maps six counties twice,
        the county at level 6 and its council's area at 7, and Limerick and
        Galway cities at 7 and 8. By area alone they came in whatever order
        Postgres returned them, so two recalculations of one import gave 414
        townlands their slugs the other way round: the two Carrowreaghs of
        County Roscommon traded carrowreagh-county-roscommon and
        carrowreagh-county-roscommon-eire-ireland.
        """
        order = [F('area').desc(nulls_last=True)]
        if any(field.name == 'admin_level' for field in model_class._meta.get_fields()):
            order.append(F('admin_level').asc(nulls_last=True))
        return order + ['id']

    @classmethod
    def update_denorm_fields_for_model_class(cls, model_class_to_update, one_pass=False,
                                             report=None):
        """
        Recaltulate all denorm fields for :param model_class_to_update:. We iterate throught other location models
        defined in `cls.DENORMALIZED_MODEL_CLASSES_TO_UPDATE_DICT` and update proper fields for
        :param model_class_to_update:. So for `Country` model we set `country` field on `[CountrySubarea, Place,
        PlaceSubarea, Street]` models and so on.

        :param model_class_to_update: model class
        """
        # border deliberately not deferred-in: it is read server-side now, and
        # loading it here pulled half a gigabyte of geometry through Python
        if one_pass:
            return cls._update_denorm_fields_in_one_pass(model_class_to_update, report)

        # Merged rows are duplicates the import resolved -- the same district
        # drawn twice -- and kept only so a re-import can match them. Pushed
        # down too, they put every street of Kazimierz under Kazimierz twice.
        ancestors = model_class_to_update.objects.exclude(border=None)
        if hasattr(model_class_to_update.objects, 'not_merged'):
            ancestors = ancestors.filter(is_merged=False)
        ancestors = RecalcScope.filter(ancestors)
        objects = ancestors.only('name', 'slug').order_by(*cls.ancestor_order(model_class_to_update)).iterator()
        objects_count = ancestors.count()
        if report:
            report('{} - pushing down from {} ancestors, one statement each'.format(
                model_class_to_update.__name__, objects_count))
        for obj in progress(objects, total=objects_count, desc=model_class_to_update.__name__):
            model_name = model_class_to_update.__name__
            denormalized_model_classes = progress(
                cls.DENORMALIZED_MODEL_CLASSES_TO_UPDATE_DICT[model_name],
                leave=False,
                desc=slugify(
                    'Updating {}'.format(
                        obj.name
                    )
                )
            )
            ancestor_started = datetime.now()
            ancestor_rows = 0
            for denormalized_model_class in denormalized_model_classes:
                field_name = model_class_to_update.__name__.lower()
                model_name = denormalized_model_class.__name__.lower()
                sql = cls.get_sql_for_update_denorm_fields(
                    model_name, field_name, model_class_to_update._meta.db_table,
                )
                with connection.cursor() as cursor:
                    cursor.execute(sql, {'name': obj.name, 'slug': obj.slug, 'id': obj.id})
                    cls._tally(model_class_to_update, denormalized_model_class,
                               cursor.rowcount)
                    ancestor_rows += max(cursor.rowcount, 0)
            # Per ancestor, not only per level: at this level there are three
            # countries and the United Kingdom's border carries 2.2 million
            # vertices against Poland's 103,000, so a level total cannot say
            # which of them the time went on. Printed only for the levels small
            # enough for it to be readable -- 3,040 country subareas would bury
            # the log.
            if objects_count <= cls.REPORT_EACH_ANCESTOR_UP_TO and report:
                report('    {} ({} vertices): {} rows in {}'.format(
                    obj.name, cls._border_vertices(model_class_to_update, obj.id),
                    ancestor_rows, datetime.now() - ancestor_started))

    #: rows rewritten per (ancestor model, descendant model), so a pass can say
    #: where its writes went rather than only how long it took. A descendant
    #: rewritten once per matching ancestor shows up here as a multiple of its
    #: row count, which is the thing worth noticing.
    written = None

    #: Above this many ancestors a per-ancestor line is noise, not information.
    REPORT_EACH_ANCESTOR_UP_TO = 20

    @classmethod
    def _border_vertices(cls, model_class, pk):
        """How complex this ancestor's border is -- the cost driver per row."""
        with connection.cursor() as cursor:
            cursor.execute(
                'SELECT ST_NPoints(border) FROM "{}" WHERE id = %s'.format(
                    model_class._meta.db_table), [pk])
            row = cursor.fetchone()
        return row[0] if row and row[0] is not None else 0

    @classmethod
    def _tally(cls, ancestor_model, descendant_model, rows):
        if cls.written is None:
            cls.written = {}
        key = (ancestor_model.__name__, descendant_model.__name__)
        got = cls.written.setdefault(key, [0, 0])
        got[0] += 1
        got[1] += max(rows, 0)

    @classmethod
    def _update_denorm_fields_in_one_pass(cls, model_class_to_update, report=None):
        """One statement per descendant table; see the SQL builder for why."""
        for descendant in cls.DENORMALIZED_MODEL_CLASSES_TO_UPDATE_DICT[
                model_class_to_update.__name__]:
            field_name = model_class_to_update.__name__.lower()
            model_name = descendant.__name__.lower()
            sql = cls.get_sql_for_update_denorm_fields_in_one_pass(
                model_name, field_name, model_class_to_update._meta.db_table,
            )
            started = datetime.now()
            with connection.cursor() as cursor:
                cursor.execute(sql)
                rows = cursor.rowcount
                cls._tally(model_class_to_update, descendant, rows)
            if report:
                report('  {} -> {}: {} rows in {}'.format(
                    model_class_to_update.__name__, descendant.__name__,
                    rows, datetime.now() - started))

    #: The points at sea of one run, and the point on land that places each.
    SEA_ANCHORS = 'locations_sea_anchors'

    #: The levels whose rows can stand in the sea: those that are only a
    #: point. A row with a border has its centre inside it, and a clipped
    #: border is land. A country subarea the clip left with no border is the
    #: sea's own unit -- Mecklenburg-Vorpommern's coastal waters -- and is
    #: meant to claim nothing.
    AT_SEA = (Place, PlaceSubarea)

    #: How far off the land a point at sea may be and still be placed by it:
    #: as far as a scoped run lets the nearest country claim a row outside
    #: every border, so that a scoped run places what a global one does. All
    #: of the 82 points measured were within it.
    SEA_REACH_METRES = ORPHAN_METRES

    #: How far inland of the shore the point that places one at sea is, in
    #: metres: twice the clip's simplification of the coastline. The clip
    #: rewrites a coastal border only when cutting it changed it enough, so a
    #: border drawn along the coastline can keep its own coast, up to
    #: SIMPLIFY_DEGREES -- about 11m -- inland of the simplified land. A point
    #: further in is inside it, and so inside every border that holds that
    #: shore, by containment alone, as the push-down asks.
    INLAND_METRES = round(2 * SIMPLIFY_DEGREES * METRES_PER_DEGREE)

    #: The step that stands in where INLAND_METRES does not do, and the
    #: distance from the tip of a spit to the point of land that stands in
    #: there: 10cm, off the shore itself, on which whether a point is inside
    #: is a coin a rounding error tosses.
    EDGE_METRES = 0.1

    #: How many shores are tried for one row, nearest first, before it is
    #: left as it is: a row in a border over the water that no land near it
    #: is in would otherwise try every stretch of coast within reach, tens
    #: of thousands off a skerry coast, in every listing.
    SEA_SHORES_TRIED = 1000

    #: How near a place of its own name a place at sea is the same place
    #: drawn again, in metres: the importer folds a point into another of
    #: its name within SAME_SPOT, about 50m, and the one in the harbour is
    #: further out. A kilometre, not the 25km the importer once used, which
    #: swallowed 14 Polish towns into hamlets of their name.
    NAMESAKE_METRES = 1000

    #: Rows at sea in this run, per model, or None when there are no land
    #: tiles to say what is sea: borders that were never clipped reach over
    #: the water and contain such rows already.
    at_sea = None

    @classmethod
    def ancestors_of(cls, model):
        """The levels pushed onto a model, in the order the walk pushes them."""
        return [ancestor for ancestor in cls.MODEL_CLASSES_TO_UPDATE
                if model in cls.DENORMALIZED_MODEL_CLASSES_TO_UPDATE_DICT[ancestor.__name__]]

    @classmethod
    def _borders_of(cls, ancestor, alias, scoped=True):
        """The borders of a level the push-down matches, as raw SQL filters."""
        if ancestor is Country:
            scope = (' AND {}.id = {}'.format(alias, int(RecalcScope.country.id))
                     if scoped and RecalcScope.active() else '')
            return '{0}.border IS NOT NULL{1}'.format(alias, scope)
        return '{0}.border IS NOT NULL AND NOT {0}.is_merged{1}'.format(
            alias, RecalcScope.sql(ancestor.__name__.lower(), alias) if scoped else '')

    @classmethod
    def _within_all(cls, model, point, of):
        """
        SQL: the point is inside every border, of a level pushed onto the
        model, that contains the point `of` -- in any country, scoped or not.
        """
        return ' AND '.join(
            'NOT EXISTS (SELECT 1 FROM "{table}" b WHERE {borders} AND b.border && {of}'
            ' AND ST_Intersects(b.border, {of}) AND NOT ST_Intersects(b.border, {point}))'.format(
                table=ancestor._meta.db_table, borders=cls._borders_of(ancestor, 'b', scoped=False),
                of=of, point=point)
            for ancestor in cls.ancestors_of(model))

    @classmethod
    def _holders_on_land(cls, model, tiles):
        """
        SQL: every border that contains the row has land within reach, so
        that a point on land can be inside it. A buoy in a fairway's border,
        wholly over the water, is left as it is without trying every shore.
        """
        return ' AND '.join(
            'NOT EXISTS (SELECT 1 FROM "{table}" b WHERE {borders} AND b.border && t.center'
            ' AND ST_Intersects(b.border, t.center) AND NOT EXISTS (SELECT 1 FROM "{tiles}" l'
            ' WHERE l.geom && {reach} AND l.geom && b.border AND ST_Intersects(l.geom, b.border)))'.format(
                table=ancestor._meta.db_table, borders=cls._borders_of(ancestor, 'b', scoped=False),
                tiles=tiles, reach=within_reach('t.center'))
            for ancestor in cls.ancestors_of(model))

    @classmethod
    def get_sql_for_points_at_sea(cls, model, tiles, scoped=True):
        """
        Each point at sea, and the point on land that places it.

        Borders are clipped to the coastline, and the push-down asks which
        borders contain a row's centre, so a place whose point stands in the
        water -- a harbour village drawn at the quay's edge, a hamlet named
        for its cove and put in it -- was inside no border at all. It had no
        country, and the country's index, which takes the rows of its
        country, left it out: Port Bannatyne, a village on Bute mapped since
        2008, is 27m off the land and was in no pack of the United Kingdom.
        Across 43 countries 79 of 82 such points were in no pack; 69 of them
        are within 100m of the shore, and all within 5km.

        A row at sea is a point row on no land tile. A row on land is ruled
        out by the tile under it, which is the whole of the cost: France's
        275,023 place points are looked through in 28s, 15 of them at sea --
        once for each level the walk pushes down, so four times in a
        recalculation of hours.

        Each is placed by a shore within SEA_REACH_METRES, nearest first in
        metres: by a point on the land along the line from the row,
        INLAND_METRES inland of the shore, else EDGE_METRES; else, where that
        line runs on into the water past the tip of a spit, a point of the
        land within EDGE_METRES of the tip; else the shore itself -- the
        first of them that

        * is inside a country of the database;
        * is inside every border that contains the row itself: a border the
          clip left as it was can reach over the water, and the row in it is
          in it -- the point on land only adds the levels that border does
          not answer, and never another bank's;
        * for the step inland, is reached over land and is inside every
          border the point at the edge is in: deeper, not across the water to
          a quay beyond, nor sideways over a border.

        A shore is the nearest point of a stretch of coast -- a segment of a
        tile -- so that both banks of an estuary are shores, in one tile or
        two. A shore none of them does for is passed over for the next one if
        it is in a country of the database: the near bank of an estuary is the
        other county's, and the row is in the county of its own bank. A shore
        that is in none ends the search: the nearest land, not the nearest
        border, places a row, and a Swedish hamlet off Helsingborg in a
        Danish database is nearer to Denmark's border than to any other the
        database holds, but its nearest land is Sweden's.

        A place whose point on land is in a town of its own name, or within
        NAMESAKE_METRES of a place of its name, is that place drawn again in
        its harbour: the importer folds a point of a place's name into it
        when it is inside the border or within SAME_SPOT (_merge_places), and
        one further out at sea is left out, as it was, rather than put under
        itself -- "Port X, Port X" -- or next to itself.

        Only points are at sea: an area the clip found next to no land in
        (NO_LAND_BELOW) keeps its centre, out in the water, and is meant to
        claim nothing. And a row in a border no land within reach is in, or
        that SEA_SHORES_TRIED shores do not place, is left as it is.

        All of this is asked as of the whole database, scoped or not, so a
        scoped run places a row where a global one does; it then keeps only
        the rows its own country places (RecalcScope.build claims those).
        A row nothing places is left as the push-down has it.
        """
        name = model.__name__.lower()

        def in_a_country(point):
            return ('EXISTS (SELECT 1 FROM "locations_country" k WHERE k.border IS NOT NULL'
                    ' AND k.border && {point} AND ST_Intersects(k.border, {point}))').format(point=point)

        def placed(point):
            return '{} AND {}'.format(in_a_country(point), cls._within_all(model, point, 't.center'))

        def over_land(line):
            # every metre or so of it on some tile, across the seams of the
            # tiles land is cut into; by predicates alone, as GEOS 3.9's
            # ST_Intersection of a polygon and a north-south line inside it
            # is empty
            return ('NOT EXISTS (SELECT 1 FROM ST_DumpPoints(ST_LineInterpolatePoints({line}, 0.05)) d'
                    ' WHERE NOT {on_land})').format(line=line, on_land=on_land('d.geom'))

        def on_land(point):
            return 'EXISTS (SELECT 1 FROM "{tiles}" l WHERE l.geom && {point} AND ST_Intersects(l.geom, {point}))'.format(
                tiles=tiles, point=point)

        if scoped and RecalcScope.active():
            own = ('\n              AND EXISTS (SELECT 1 FROM "locations_country" k WHERE k.id = {}'
                   ' AND k.border && w.point AND ST_Intersects(k.border, w.point))').format(
                       int(RecalcScope.country.id))
        else:
            own = ''
        return """
            INSERT INTO "{anchors}" (model, id, point)
            SELECT '{name}', t.id, w.point
            FROM (
                SELECT t.id, t.name, t.center, {k} AS k
                FROM "locations_{name}" t
                WHERE t.border IS NULL AND t.center IS NOT NULL{scope}
                  -- only a point: an area the clip found no land in keeps its
                  -- centre and claims nothing (NO_LAND_BELOW)
                  AND t.way_osm_id IS NULL AND t.relation_osm_id IS NULL
                  AND NOT {on_centre}
                OFFSET 0
            ) t
            CROSS JOIN LATERAL (
                SELECT p.point
                FROM (
                    -- the shores within reach, nearest first in metres: the
                    -- nearest point of each stretch of coast, as the two banks
                    -- of an estuary can be one tile
                    SELECT n.* FROM (
                        SELECT l.geom, ST_ClosestPoint(g.geom, {flat_centre}) AS shore,
                               ST_Distance(g.geom, {flat_centre}) * {per_degree} AS far
                        FROM "{tiles}" l
                        CROSS JOIN LATERAL ST_DumpSegments({flat_tile}) g
                        WHERE l.geom && {reach}
                    ) n
                    WHERE n.far <= {reach_metres}
                    ORDER BY n.far
                    LIMIT {shores}
                ) n
                CROSS JOIN LATERAL (
                    -- on from the shore, away from the row, in flattened degrees
                    SELECT (ST_X(n.shore) - ST_X(t.center) * t.k) / nullif(n.far / {per_degree}, 0) AS dx,
                           (ST_Y(n.shore) - ST_Y(t.center)) / nullif(n.far / {per_degree}, 0) AS dy
                ) u
                CROSS JOIN LATERAL (
                    SELECT ST_Scale(n.shore, 1 / t.k, 1) AS shore,
                           ST_Scale(ST_Translate(n.shore, u.dx * {deep}, u.dy * {deep}), 1 / t.k, 1) AS deep,
                           ST_Scale(ST_Translate(n.shore, u.dx * {edge}, u.dy * {edge}), 1 / t.k, 1) AS edge
                ) i
                LEFT JOIN LATERAL (
                    -- off the tip of a spit the line from the row runs on into
                    -- the water: the point of the land around the tip nearest
                    -- the row, then, of 128 at EDGE_METRES from it
                    SELECT d.geom AS tip
                    FROM ST_DumpPoints(ST_ExteriorRing(ST_Buffer(i.shore, {edge}, 'quad_segs=32'))) d
                    WHERE ST_Intersects(n.geom, d.geom)
                    ORDER BY ST_Distance(d.geom, t.center)
                    LIMIT 1
                ) e ON true
                CROSS JOIN LATERAL (
                    SELECT CASE
                        WHEN {over_land} AND {deeper} AND {placed_deep} THEN i.deep
                        WHEN {on_edge} AND {placed_edge} THEN i.edge
                        WHEN {on_tip} AND {placed_tip} THEN e.tip
                        WHEN {placed_shore} THEN i.shore
                    END AS point
                ) p
                -- the first shore that places it, or the first in no country
                WHERE p.point IS NOT NULL
                   OR NOT ({owned_deep} OR {owned_edge} OR {owned_tip} OR {owned_shore})
                ORDER BY n.far
                LIMIT 1
            ) w
            WHERE {holders_on_land}
              AND w.point IS NOT NULL{namesake}{own};
        """.format(
            anchors=cls.SEA_ANCHORS, name=name, tiles=tiles,
            scope=RecalcScope.sql(name, 't') if scoped else '',
            on_centre=on_land('t.center'), k=cos_lat('t.center'),
            flat_centre=flattened('t.center', 't.center'), flat_tile=flattened('l.geom', 't.center'),
            reach=within_reach('t.center'),
            per_degree=METRES_PER_DEGREE,
            deep=cls.INLAND_METRES / METRES_PER_DEGREE, edge=cls.EDGE_METRES / METRES_PER_DEGREE,
            deeper=cls._within_all(model, 'i.deep', 'i.edge'),
            placed_deep=placed('i.deep'), on_edge=on_land('i.edge'), placed_edge=placed('i.edge'),
            over_land=over_land('ST_MakeLine(i.edge, i.deep)'),
            on_tip='e.tip IS NOT NULL', placed_tip=placed('e.tip'),
            placed_shore=placed('i.shore'), reach_metres=cls.SEA_REACH_METRES,
            owned_deep='({} AND {})'.format(over_land('ST_MakeLine(i.edge, i.deep)'), in_a_country('i.deep')),
            owned_edge='({} AND {})'.format(on_land('i.edge'), in_a_country('i.edge')),
            owned_tip=in_a_country('e.tip'), owned_shore=in_a_country('i.shore'), own=own,
            shores=cls.SEA_SHORES_TRIED, holders_on_land=cls._holders_on_land(model, tiles),
            namesake='' if model is not Place else (
                '\n              AND NOT EXISTS (SELECT 1 FROM "locations_place" b'
                ' WHERE NOT b.is_merged AND b.id <> t.id AND b.name = t.name'
                ' AND (b.border && w.point AND ST_Intersects(b.border, w.point)'
                ' OR b.center && {box} AND {metres} <= {near}))').format(
                    box=within_reach('t.center', cls.NAMESAKE_METRES),
                    metres=metres_between('b.center', 't.center'), near=cls.NAMESAKE_METRES))

    @classmethod
    def find_points_at_sea(cls, report=None, scoped=True):
        """
        List this run's points at sea; see get_sql_for_points_at_sea.
        Unscoped, every point at sea of the database is listed, for the
        scope to claim those its country places.
        """
        cls.at_sea = None
        table = land_polygons_table()
        if not table:
            return None
        tiles = Clip.subdivided_name(table)
        with connection.cursor() as cursor:
            cursor.execute('SELECT to_regclass(%s)', [tiles])
            if cursor.fetchone()[0] is None:
                return None
            cursor.execute('DROP TABLE IF EXISTS "{}"'.format(cls.SEA_ANCHORS))
            cursor.execute(
                'CREATE TEMPORARY TABLE "{}" (model varchar(32) NOT NULL, id integer NOT NULL, '
                'point geometry(Point, 4326) NOT NULL, PRIMARY KEY (model, id))'.format(cls.SEA_ANCHORS))
            cls.at_sea = {}
            for model in cls.AT_SEA:
                cursor.execute(cls.get_sql_for_points_at_sea(model, tiles, scoped=scoped))
                cls.at_sea[model.__name__] = cursor.rowcount
        if report:
            report('at sea, placed by the nearest land: {}'.format(', '.join(
                '{} {}'.format(rows, name) for name, rows in cls.at_sea.items())))
        return cls.at_sea

    @classmethod
    def forget_points_at_sea(cls):
        if cls.at_sea is None:
            return
        cls.at_sea = None
        with connection.cursor() as cursor:
            cursor.execute('DROP TABLE IF EXISTS "{}"'.format(cls.SEA_ANCHORS))

    @classmethod
    def get_sql_for_update_denorm_fields_at_sea(cls, model_name, field_name, ancestor_model):
        """
        One ancestor level for the points at sea, by what contains the point
        on land: the push-down's own test, at another point, with its filters.

        The whole array is written. The point is inside every border the
        row's centre is, so what the push-down gave it is all in it again.
        """
        ancestor_table = ancestor_model._meta.db_table
        return """
            UPDATE "locations_{model_name}" AS d
            SET {field_name} = a.pairs
            FROM (
                SELECT d2.id,
                       array_agg(ARRAY[anc.name, anc.slug]::varchar[]
                                 ORDER BY anc.area DESC NULLS LAST{level}, anc.id) AS pairs
                FROM "{anchors}" s
                JOIN "locations_{model_name}" d2 ON d2.id = s.id
                JOIN "{ancestor_table}" anc
                  ON {borders}
                 AND anc.border && s.point AND ST_Intersects(anc.border, s.point){not_merged}{same_level}{region}
                WHERE s.model = '{model_name}'
                GROUP BY d2.id
            ) AS a
            WHERE d.id = a.id;
        """.format(model_name=model_name, field_name=field_name, ancestor_table=ancestor_table,
                   anchors=cls.SEA_ANCHORS, borders=cls._borders_of(ancestor_model, 'anc'),
                   **cls.one_pass_clauses(model_name, ancestor_table))

    @classmethod
    def place_points_at_sea(cls, model_class_to_update, report=None):
        """Push one ancestor level onto this run's points at sea."""
        if not cls.at_sea:
            return
        for descendant in cls.DENORMALIZED_MODEL_CLASSES_TO_UPDATE_DICT[
                model_class_to_update.__name__]:
            if descendant not in cls.AT_SEA or not cls.at_sea.get(descendant.__name__):
                continue
            sql = cls.get_sql_for_update_denorm_fields_at_sea(
                descendant.__name__.lower(), model_class_to_update.__name__.lower(),
                model_class_to_update)
            with connection.cursor() as cursor:
                cursor.execute(sql)
                rows = cursor.rowcount
            cls._tally(model_class_to_update, descendant, rows)
            if report:
                report('  {} -> {} at sea: {} rows'.format(
                    model_class_to_update.__name__, descendant.__name__, rows))

    #: Fields left as they are when the arrays are emptied, per model.
    #:
    #: An address's country is indexed (migration 0042), so emptying it made
    #: every one of a country's addresses a non-HOT update of all seventeen of
    #: the table's indexes -- and the inheritance step then wrote it back,
    #: the same again. For Germany's 20.6 million addresses the two took
    #: 4h57m and over 12h. Nothing needs it emptied: the inheritance step
    #: overwrites it for every address inside a place, a fresh import has it
    #: empty already, and an address outside every place keeps what the last
    #: run worked out for it. Its place is still emptied -- inheritance
    #: appends to that one -- and its country subarea: the street link and
    #: the nearest place fill them again for an address with a country but
    #: no place (PLACELESS), as for one with none.
    KEPT_ON_CLEAN = {'Address': ('country',)}

    @classmethod
    @transaction.atomic
    def clean_denorm_fields_before_update(cls):
        """
        Empty every denormalised array before the walk fills them again.

        These used to be set to a placeholder, [['', '']], because the walk
        appended each ancestor as a one-dimensional pair, and appending that to
        an empty array gives a one-dimensional result rather than a first row.
        The placeholder made the array two-dimensional from the start, and a
        whole pass at the end rewrote every row again to take it back out --
        1h28m of the last recalculation, most of it on 11 million addresses.

        Every append is a two-dimensional row now, ARRAY[ARRAY[name, slug]],
        and PostgreSQL makes an empty array into a one-row matrix from that
        directly. So empty is enough, and nothing has to be stripped.
        """
        for model_class_to_clean in cls.MODEL_CLASSES_TO_CLEAN:
            print("{} - cleaning denorm fields before update...".format(model_class_to_clean.__name__))
            kept = cls.KEPT_ON_CLEAN.get(model_class_to_clean.__name__, ())
            update_dict = {}
            for field_name in model_class_to_clean.denorm_fields:
                if field_name not in kept:
                    update_dict[field_name] = []
            if not update_dict:
                continue

            if hasattr(model_class_to_clean, 'objects_all'):
                model_class_to_clear_all = model_class_to_clean.objects_all
            else:
                model_class_to_clear_all = model_class_to_clean.objects

            # Only rows with something to empty. A country fresh from its
            # import has nothing in these yet, and rewriting every row anyway
            # -- each one through every index on the table -- kept the
            # Netherlands' 9.9 million addresses busy for over an hour to
            # change none of them.
            RecalcScope.filter(model_class_to_clear_all.all()).exclude(
                **update_dict
            ).update(
                **update_dict
            )

    @classmethod
    def update_denorm_fields(cls):
        """
        Recalculate all denormalized fields for locations models.
        """
        for model_class_to_update in cls.MODEL_CLASSES_TO_UPDATE:
            print("{} - updating denorm fields...".format(model_class_to_update.__name__))
            cls.update_denorm_fields_for_model_class(model_class_to_update)

    #: How far a street will reach for a place to belong to. Matches the
    #: radius Place.near_bbox already uses. Uncapped, a road in open country
    #: is attributed to whatever town is nearest even at 40km, which says
    #: less than saying nothing.
    NEAREST_PLACE_KM = 25

    #: How near an address has to be to count as being on a street.
    #: Generous enough for a building set back from the road, tight enough
    #: that the next street over does not vote.
    #: How close an address has to be to a street of its name, measured to the
    #: street's line.
    #:
    #: It used to be measured to the street's centre, which is one point in the
    #: middle of what can be a road several kilometres long: most addresses on
    #: a long street are further than this from its middle, so they never
    #: linked. On a 1% sample of Polish and Danish addresses, 36.3% linked by
    #: centre and 92.5% by line. The settlement vote had the same flaw -- the
    #: same sample of streets drew 29,088 votes by centre and 73,757 by line,
    #: and 12% more streets got a settlement from their addresses rather than
    #: from the nearest-place guess.
    ADDRESS_MATCH_METRES = 100

    #: A box, in degrees, around which to look before matching by name.
    #:
    #: Matching an address to a street by name first means matching it against
    #: every street of that name in the country: 7,964 streets called Polna
    #: against 49,368 addresses on one, 393 million pairs for that name alone,
    #: each paying for a geography distance -- and the planner put the whole
    #: settlement query at 5.7 billion cost units. Looking in a small box first
    #: lets the GiST index on the address centre do the narrowing, and the name
    #: and exact distance then check a few dozen candidates: 27.9 million, a
    #: 200th of it.
    #:
    #: 0.005 degrees must contain ADDRESS_MATCH_METRES in every direction, or
    #: the box would drop genuine matches. It is 556m north-south everywhere,
    #: and east-west still 181m at 71 degrees north, the top of Norway -- so
    #: nothing within 100m is lost anywhere this package imports.
    MATCH_BOX_DEGREES = 0.005

    @classmethod
    def get_sql_for_address_street_link(cls):
        """
        Point each address at the street it names, and give it that ancestry.

        The match is by name within a settlement, because that is what an
        address states: addr:street says which street, addr:city or addr:place
        says which settlement. Geometry only breaks ties -- the nearest street
        of that name, within ADDRESS_MATCH_METRES.

        An address that no place contains takes its country, country subarea
        and place from that street. Containment is how an address gets them,
        and a village is a place node with no border, so an address in one is
        contained by nothing: 1,635,466 of Poland's 8.5 million addresses,
        418,762 of Austria's, had no country at all, and the per-country index
        -- which picks rows by country -- left every one of them out. The
        street has an answer for all three: its own, or failing that the
        settlement its addresses name, or the nearest place in its country.

        An address with a country and no place too: a second recalculation
        emptied its place and country subarea and kept its country
        (KEPT_ON_CLEAN), and taken for placed it lost the two. It takes all
        three from the street, as on a fresh build: nothing is written in
        between that a run stopped here would leave behind.
        """
        unplaced = '({} IS NULL OR {})'.format(assigned('a'), placeless('a'))
        return """
            UPDATE "locations_address" AS a SET
                street = x.pair,
                country = CASE WHEN {unplaced} THEN x.country ELSE a.country END,
                countrysubarea = CASE WHEN {unplaced} THEN x.countrysubarea
                                      ELSE a.countrysubarea END,
                place = CASE WHEN {unplaced} THEN x.place ELSE a.place END
            FROM (
                SELECT a2.id, ARRAY[ARRAY[s.name, s.slug]]::varchar[] AS pair,
                       s.country, s.countrysubarea, s.place
                -- OFFSET 0 keeps the filter inside: without it the planner
                -- ran the lookup below for every row of the table and joined
                -- the scope afterwards -- 16 million addresses walked for
                -- Poland's 8.5 million.
                FROM (
                    SELECT * FROM "locations_address" a2
                    WHERE a2.street_name <> '' AND a2.center IS NOT NULL{scope}
                    OFFSET 0
                ) a2
                CROSS JOIN LATERAL (
                    SELECT name, slug, country, countrysubarea, place
                    FROM "locations_street"
                    WHERE NOT is_merged
                      AND lines && ST_Expand(a2.center, {box})
                      AND name = a2.street_name
                      AND lines IS NOT NULL
                      AND ST_DWithin(lines::geography, a2.center::geography, %s)
                    ORDER BY lines <-> a2.center
                    LIMIT 1
                ) s
            ) AS x
            WHERE a.id = x.id;
        """.format(box=cls.MATCH_BOX_DEGREES, scope=RecalcScope.sql('address', 'a2'),
                   unplaced=unplaced)

    #: How many of the nearest places an address outside every place looks
    #: through for one in its own country. Near a border the nearest few can
    #: all be across it; 32 is a wide margin for that, and still an index
    #: walk rather than a scan.
    NEAREST_PLACES_CONSIDERED = 32

    @classmethod
    def get_sql_for_address_outside_places(cls):
        """
        Place the addresses neither a place nor a street placed.

        Those with no street name, or one no street within reach bears: a
        farm, a hamlet's houses along an unnamed track. The country is the one
        whose border contains the address, tested against the borders cut into
        tiles; the place is the nearest one in that country, within
        NEAREST_PLACE_KM, as for a street no place contains; the country
        subarea is that place's. An address beyond any place in reach still
        gets its country, so the country's index carries it.

        An address with a country and no place too, as in the street link:
        what a second recalculation leaves of one outside every place. It is
        placed as on a fresh build, by the tile's country, so a second run
        gives what the first gave -- unless the street link has just placed
        it, by a street with no place: that one keeps the street's country,
        as on a fresh build.

        Where two borders overlap, the tile as tile_order() picks it.
        """
        return """
            UPDATE "locations_address" AS a SET
                country = ARRAY[ARRAY[x.country_name, x.country_slug]]::varchar[],
                countrysubarea = coalesce(x.countrysubarea, a.countrysubarea),
                place = coalesce(x.place, a.place)
            FROM (
                SELECT a2.id, c.name AS country_name, c.slug AS country_slug,
                       p.countrysubarea,
                       -- none in reach: no place, not a pair of nulls
                       CASE WHEN p.slug IS NOT NULL
                            THEN ARRAY[ARRAY[p.name, p.slug]]::varchar[] END AS place
                FROM (
                    SELECT * FROM "locations_address" a2
                    WHERE ({unplaced} OR ({placeless} AND {unlinked}))
                      AND a2.center IS NOT NULL{scope}
                    OFFSET 0
                ) a2
                CROSS JOIN LATERAL (
                    SELECT t.country_id FROM "address_country_tiles" t
                    WHERE t.geom && a2.center AND ST_Intersects(t.geom, a2.center)
                    {tile_order}
                    LIMIT 1
                ) t
                JOIN "locations_country" c ON c.id = t.country_id
                -- The nearest places first, by the spatial index alone, and
                -- the country and the distance tested on those. Put in the
                -- same WHERE, the country let the planner answer from the
                -- country index instead: every place in the country read and
                -- sorted for each address, 20 addresses a second for Austria's
                -- 22,830 places and hopeless for Poland's 533,820.
                LEFT JOIN LATERAL (
                    SELECT near.name, near.slug, near.countrysubarea
                    FROM (
                        SELECT pl.name, pl.slug, pl.countrysubarea, pl.country, pl.center,
                               pl.center <-> a2.center AS distance,
                               pl.id, pl.border IS NOT NULL AS bordered
                        FROM "locations_place" pl
                        WHERE pl.center IS NOT NULL AND NOT pl.is_merged
                        ORDER BY pl.center <-> a2.center
                        LIMIT {nearest}
                    ) near
                    WHERE {place_country} = c.slug
                      AND ST_DWithin(near.center::geography, a2.center::geography, %s)
                    -- a town and its kommune can share a point: the kommune,
                    -- which holds the town
                    ORDER BY near.distance, NOT near.bordered, near.id
                    LIMIT 1
                ) p ON true
            ) AS x
            WHERE a.id = x.id;
        """.format(unplaced='{} IS NULL'.format(assigned('a2')), placeless=placeless('a2'),
                   unlinked=cls.UNLINKED, tile_order=cls.tile_order(),
                   place_country=assigned('near'), nearest=cls.NEAREST_PLACES_CONSIDERED,
                   scope=RecalcScope.sql('address', 'a2'))

    #: The town a name the houses give stands for, where no place has the name.
    #:
    #: A name no place has, of more than one word, is read as the places whose
    #: name is the same but for the last word, which the house cut short --
    #: "Nykøbing F" is Nykøbing Falster, not Nykøbing Mors; "Nowy Dwór Gd." is
    #: Nowy Dwór Gdański -- and then as the place named without that word,
    #: if the word is three letters or fewer and no dot cuts it short: a
    #: postal district or a region, "Aarhus C", "Viby J", "Aalborg Øst",
    #: "Hurup Thy". A longer word is part of a name, and "Dąbrowa Górna" is
    #: no Dąbrowa; nor is "Brzeg Dln." Brzeg. A lookup takes a candidate
    #: where the street is: the place without the word (``bare``) first --
    #: "Esbjerg Ø" is Esbjerg, not a hamlet Esbjerg Østerby -- and failing
    #: it the nearest of those cut short. A name a place has is taken as it
    #: is: Vallensbæk Strand has its own place. Formatted with
    #: ``address_scope``; it adds no parameter.
    POST_TOWNS = """
            -- the names the houses give that no place has, of more than one word
            unknown AS MATERIALIZED (
                SELECT n.said,
                       substring(n.said from '^(.*\\S)\\s+\\S+$') AS town,
                       substring(n.said from '(\\S+?)\\.?$') AS cut
                FROM (
                    SELECT DISTINCT a.settlement_name AS said
                    FROM "locations_address" a
                    WHERE a.settlement_name <> ''{address_scope}
                ) n
                WHERE n.said ~ '\\S\\s+\\S'
                  AND NOT EXISTS (SELECT 1 FROM "locations_place" q
                                  WHERE q.name = n.said AND NOT q.is_merged)
            ),
            -- places named the same but for the last word, cut short in the house's
            cut_short AS MATERIALIZED (
                SELECT u.said, array_agg(DISTINCT q.name)::varchar[] AS towns
                FROM unknown u
                JOIN "locations_place" q
                  ON substring(q.name from '^(.*\\S)\\s+\\S+$') = u.town
                 AND starts_with(substring(q.name from '(\\S+)$'), u.cut)
                WHERE NOT q.is_merged
                GROUP BY u.said
            ),
            said_towns AS MATERIALIZED (
                SELECT said, coalesce(towns, ARRAY[]::varchar[]) || coalesce(ARRAY[bare], ARRAY[]::varchar[])
                       AS towns, bare
                FROM (
                    SELECT u.said, c.towns,
                           -- the place without a short last word
                           -- ("Brzeg Dln." is no Brzeg: a dot cuts a word short)
                           CASE WHEN char_length(u.cut) <= 3 AND right(u.said, 1) <> '.'
                                 AND EXISTS (
                                     SELECT 1 FROM "locations_place" q
                                     WHERE q.name = u.town AND NOT q.is_merged)
                                THEN u.town::varchar END AS bare
                    FROM unknown u
                    LEFT JOIN cut_short c ON c.said = u.said
                ) candidates
                WHERE towns IS NOT NULL OR bare IS NOT NULL
            )"""

    @classmethod
    def get_sql_for_street_settlement_from_addresses(cls):
        """
        Give a street the settlement its own addresses name.

        This is the one place here that reads rather than infers. 64% of
        Poland's addressed features and 80% of Britain's name both a street
        and a settlement, against 0.6% of roads carrying addr:city themselves,
        so for most streets the answer is written down -- and a street whose
        addresses say Gdansk is in Gdansk, whatever happens to be nearest.

        The modal settlement wins, because a long road can carry addresses
        from more than one village and the majority is the better answer.

        The settlement has to be where the street is. A street the border
        pass put in a place takes that place, or a place inside it, and
        nothing else: its houses are in that place by the same borders. Of
        several, the smallest: a street in Linköpings kommun takes a
        Linköping inside the kommun, at any distance, and one in a town with
        a border of its own a hamlet in that town, not one elsewhere in the
        kommun. A street in no place takes the nearest namesake within
        NEAREST_PLACE_KM, as the nearest-place guess does.

        Unbounded, the nearest namesake could be anywhere in the country.
        Sweden's addresses name their post town, and where the town was a
        point merged into its kommun, the nearest place left with its name was
        a hamlet. Västerås's 981 streets went to a Västerås in Sollefteå,
        408km north, and took its county with them; Göteborg's 1,430 went
        617km to a Göteborg in Sundsvall. 11,612 of Sweden's streets in
        se-2026-11-20 were more than 25km from their place, 8,092 of them more
        than 100km. A distance alone would still let a street take a town of
        the neighbouring kommun, and its houses would not be in it. A street
        with no such settlement keeps the place its position gave it.
        Distances are in metres, not degrees, which in Sweden count a
        kilometre east as nearly two north.

        The street goes into the settlement and into the places the
        settlement is in. Linköping is a point inside Linköpings kommun, and a
        street that took Linköping alone left the kommun out of its ancestry,
        while its houses -- placed by the kommun's border -- kept it: asked
        for with the kommun's name, the street was not found and its houses
        were. The kommun comes first in the array, as the containment pass
        orders it, largest first, so the slug and the street's other lookups,
        which read the first pair, see what they saw before the town was a
        place of its own.

        One settlement is where the street is without holding it: a city
        drawn as a point whose body is a region, not a municipality. London
        is a point in the City of Westminster and the seat of Greater London,
        whose 32 boroughs are the places; the addresses of all of them name
        London. Held to its borough alone, a street in Southwark lost London,
        and "Barry Road London" no longer found it in London (gb-2026-12-05).
        So a street in a place also takes the seat of the smallest region
        that place is in, if the seat is a point inside that region and no
        place's seat -- Stockholm is the seat of Stockholms kommun, which is
        its body, and a street of Huddinge naming its post town Stockholm
        stays in Huddinge. Such a street keeps its own places and the city
        comes after them, since the city's own place is a borough the street
        is not in.

        A house may name its town as the post does, and the post adds to it.
        Denmark's addresses say "Aarhus C", "Viby J", "Aalborg Øst" or
        "Nykøbing F": a district, a region, a word of the town's name cut
        short. 15% of Denmark's 2.6 million addresses gave a name no place
        has, and their streets took no town -- København's 613,288 people
        and not one street. Such a name is read as its town: see POST_TOWNS.
        Its candidates are tried as the name's are, where the street is.
        """
        return """
            WITH {post_towns}
            UPDATE "locations_street" AS s SET place = x.pair
            FROM (
                SELECT ranked.street_id,
                       -- the settlement's own places, then the settlement; a
                       -- place in none, or holding only the old placeholder,
                       -- adds nothing before it. The seat of the street's
                       -- region comes after the street's own places instead.
                       array_cat(CASE WHEN p.by_seat THEN own.places
                                      WHEN p.place[1][2] <> '' THEN p.place
                                      ELSE ARRAY[]::varchar[] END,
                                 ARRAY[ARRAY[p.name, p.slug]]::varchar[]) AS pair
                FROM (
                    SELECT DISTINCT ON (v.street_id)
                           v.street_id, v.settlement_name,
                           coalesce(t.towns, ARRAY[v.settlement_name]::varchar[]) AS towns, t.bare
                    FROM (
                        SELECT st.id AS street_id, a.settlement_name, count(*) AS votes
                        FROM "locations_street" st
                        JOIN "locations_address" a
                          ON a.center && ST_Expand(st.lines, {box})
                         AND a.street_name = st.name
                         AND a.settlement_name <> ''
                         AND ST_DWithin(a.center::geography, st.lines::geography, %s)
                        WHERE NOT st.is_merged AND st.center IS NOT NULL
                          AND st.lines IS NOT NULL{scope}
                        GROUP BY st.id, a.settlement_name
                    ) v
                    -- what a name no place has stands for: see POST_TOWNS
                    LEFT JOIN said_towns t ON t.said = v.settlement_name
                    ORDER BY v.street_id, v.votes DESC, v.settlement_name
                ) ranked
                JOIN "locations_street" st2 ON st2.id = ranked.street_id
                -- the smallest place the border pass put the street in, the
                -- last of them (it orders them largest first); the old
                -- placeholder is none
                CROSS JOIN LATERAL (
                    SELECT o.slugs[cardinality(o.slugs)] AS slug,
                           -- and all of them, without the placeholder
                           coalesce((SELECT array_agg(ARRAY[st2.place[i][1], st2.place[i][2]] ORDER BY i)
                                     FROM generate_subscripts(st2.place, 1) i
                                     WHERE st2.place[i][2] <> ''), ARRAY[]::varchar[]) AS places
                    FROM (SELECT array_remove(ARRAY(SELECT unnest(st2.place[:][2:2])), '')::varchar[]
                                 AS slugs) o
                ) own
                -- A name alone does not pick a place: nearly half of Polish
                -- places share theirs with another, and a plain join on the
                -- name matched every Kowale there is. The nearest namesake
                -- wins. Keep this comment free of the percent character:
                -- psycopg2 scans the whole string for placeholders, comments
                -- included, and a stray one shifts the parameter count.
                -- By name first, then distance: most place names belong to a
                -- handful of places, so reading those few through the name
                -- index beats walking the spatial index outward until the
                -- name turns up. ST_Distance rather than the KNN operator,
                -- because the operator would steer the planner back to the
                -- spatial walk. Only a namesake where the street is, and
                -- distances in metres on the ground.
                CROSS JOIN LATERAL (
                    SELECT p.name, p.slug, p.place, NOT here.holds AS by_seat
                    FROM "locations_place" p
                    CROSS JOIN LATERAL (
                        SELECT CASE
                               -- in a place: that place, or one inside it
                               WHEN own.slug IS NOT NULL THEN
                                   p.slug = own.slug
                                   OR own.slug = ANY(ARRAY(SELECT unnest(p.place[:][2:2])))
                               -- in none: the nearest within reach
                               ELSE ST_DWithin(p.center::geography, st2.center::geography, %s)
                               END AS holds
                    ) here
                    WHERE p.name = ANY(ranked.towns)
                      AND NOT p.is_merged AND p.center IS NOT NULL
                      AND (here.holds
                           -- or, for a street in a place, a city that is a
                           -- point, the seat of the smallest region the
                           -- place is in, inside it, and no place's seat
                           OR (own.slug IS NOT NULL AND p.border IS NULL
                               AND EXISTS (
                                   SELECT 1 FROM "locations_countrysubarea" cs
                                   WHERE cs.seat_osm_node_id = p.node_osm_id
                                     AND NOT cs.is_merged
                                     AND cs.slug = (
                                         SELECT op.countrysubarea[array_length(op.countrysubarea, 1)][2]
                                         FROM "locations_place" op
                                         WHERE op.slug = own.slug AND NOT op.is_merged
                                           AND op.center IS NOT NULL
                                         ORDER BY ST_Distance(op.center, st2.center), op.id
                                         LIMIT 1)
                                     AND ST_Covers(cs.border, p.center))
                               AND NOT EXISTS (
                                   SELECT 1 FROM "locations_place" q
                                   WHERE q.seat_osm_node_id = p.node_osm_id
                                     AND NOT q.is_merged)
                               -- nor a place's own town, its centre: Malmö
                               -- labels Malmö kommun, which need not name
                               -- it its admin_centre
                               AND NOT EXISTS (
                                   SELECT 1 FROM "locations_place" q
                                   WHERE q.center && p.center AND ST_Equals(q.center, p.center)
                                     AND q.border IS NOT NULL AND NOT q.is_merged)))
                    -- one where the street is before the seat of its region,
                    -- and a post town's place without its short last word
                    -- before those whose last word only begins with it
                    ORDER BY NOT here.holds, p.name IS DISTINCT FROM ranked.bare,
                             ST_Distance(p.center::geography, st2.center::geography), p.id
                    LIMIT 1
                ) p
            ) AS x
            WHERE s.id = x.street_id;
        """.format(box=cls.MATCH_BOX_DEGREES, scope=cls.street_scope('st'),
                   post_towns=cls.POST_TOWNS.format(address_scope=RecalcScope.sql('address', 'a')))

    #: A street with no place yet, in any of the shapes the array can take.
    PLACELESS = """(s.place IS NULL
                   OR array_length(s.place, 1) IS NULL
                   OR s.place = ARRAY[ARRAY['','']]::varchar[])"""

    @classmethod
    def get_sql_for_placeless_street_country(cls):
        """
        Give a street that is in no place its country, by its own border.

        A street takes its country from its place, and a place is inside its
        country by construction -- except where the place was only the nearest
        one, which the fallback below chooses from up to 25km away. Near a
        border that can be across it, and the street would inherit the wrong
        country. So the streets that will take the fallback are placed in a
        country first, by containment, and the fallback then looks only
        within that country.

        Only those streets: everything else already has a place, and testing
        all 2.8 million against the country borders is the pass inheritance
        exists to avoid.
        """
        # Against the borders cut into tiles (SQL_FOR_COUNTRY_TILES), not
        # the borders whole: a join on the whole borders tested each street
        # against every country in turn, the prepared-geometry cache never
        # held, and Britain's 537,135-vertex border was re-read per street --
        # half an hour and counting for one country's strays.
        return """
            UPDATE "locations_street" AS s
            SET country = ARRAY[ARRAY[c.name, c.slug]]::varchar[]
            FROM (
                SELECT s2.id, t.country_id
                FROM "locations_street" s2
                CROSS JOIN LATERAL (
                    SELECT t.country_id FROM "address_country_tiles" t
                    WHERE t.geom && s2.center AND ST_Intersects(t.geom, s2.center)
                    {tile_order}
                    LIMIT 1
                ) t
                WHERE {placeless2}
                  AND s2.center IS NOT NULL AND NOT s2.is_merged{scope}
            ) AS m
            JOIN "locations_country" c ON c.id = m.country_id
            WHERE s.id = m.id;
        """.format(placeless2=cls.PLACELESS.replace('s.', 's2.'),
                   scope=cls.street_scope('s2'), tile_order=cls.tile_order())

    @classmethod
    def tile_order(cls):
        """
        Which tile a point in two takes, where two borders overlap.

        The one of the country a scoped run rebuilds, which would otherwise
        lose the row from its index, and else the lowest id: the same one on
        every run. A street's country is its houses' too, by the street link.
        """
        if RecalcScope.active():
            return 'ORDER BY t.country_id <> {}, t.country_id'.format(int(RecalcScope.country.pk))
        return 'ORDER BY t.country_id'

    @classmethod
    def get_sql_for_street_place_field(cls):
        """
        Give a street with no place the nearest one.

        A street only gets a place from the point-in-polygon pass if it falls
        inside a place's border, and 771,253 of Poland's and the UK's live
        streets fall inside none -- rural roads, trunk roads between towns.
        They keep their country and country subarea, so they are findable,
        but they have no town in their ancestry and nothing to qualify a
        duplicate slug against.

        This used to be a Python loop doing a nearest-place query and a
        ``save()`` per street, which measured about three rows a second: some
        seventy hours for the streets that need it, which is presumably why
        it was written and never called. One statement with a lateral join
        does the same work, and ``<->`` on the GiST index over Place.center
        makes each lookup an index walk rather than a scan.
        """
        return """
            UPDATE "locations_street" AS s SET place = x.pair
            FROM (
                SELECT s2.id, ARRAY[ARRAY[p.name, p.slug]]::varchar[] AS pair
                -- OFFSET 0 keeps the filter inside: without it the planner
                -- ran the lookup below for every row of the table and joined
                -- the scope afterwards -- 16 million addresses walked for
                -- Poland's 8.5 million.
                FROM (
                    SELECT * FROM "locations_street" s2
                    WHERE s2.center IS NOT NULL{scope}
                      AND (s2.place IS NULL
                           OR array_length(s2.place, 1) IS NULL
                           -- an array holding only the old placeholder is an
                           -- empty one
                           OR s2.place = ARRAY[ARRAY['','']]::varchar[])
                    OFFSET 0
                ) s2
                CROSS JOIN LATERAL (
                    SELECT center
                    FROM "locations_place" pl
                    WHERE center IS NOT NULL AND NOT is_merged
                      -- The nearest place in the street's own country, where
                      -- the street has one: without this a street near a
                      -- border takes a place across it and inherits that
                      -- country. See get_sql_for_placeless_street_country.
                      AND (array_length(s2.country, 1) IS NULL
                           OR pl.country[1][2] = s2.country[1][2])
                    ORDER BY center <-> s2.center
                    LIMIT 1
                ) nearest
                -- A town and its kommune can share a point: the kommune,
                -- which holds the town, then the first imported -- taken
                -- alone, the town would leave the kommune out. Of those at
                -- that very point, as the spatial index orders by the
                -- distance alone.
                CROSS JOIN LATERAL (
                    SELECT name, slug, center
                    FROM "locations_place" pl
                    WHERE center && nearest.center AND ST_Equals(center, nearest.center)
                      AND NOT is_merged
                      AND (array_length(s2.country, 1) IS NULL
                           OR pl.country[1][2] = s2.country[1][2])
                    ORDER BY border IS NULL, id
                    LIMIT 1
                ) p
                WHERE ST_DWithin(p.center::geography, s2.center::geography, %s)
            ) AS x
            WHERE s.id = x.id;
        """.format(scope=cls.street_scope('s2'))

    @classmethod
    def get_sql_for_address_slugs(cls):
        """
        Derive each address's slug from what it now knows it is on.

        _presave_slug writes a slug only when there is none, which is at
        import -- before the street array exists -- so every address came out
        as "lakowa-5": 8.5 million rows, and nothing later touched them,
        because Address is deliberately kept out of the disambiguation pass.
        Derived is still derived; it just has to be derived after the street
        is linked. Mirrors Address.slugify exactly, so the two never drift.

        Runs last, after the street link, because it reads the linked street
        from element [1].
        """
        # Only the rows whose slug actually changes. slug carries two indexes,
        # so a rewrite of it can never be HOT: every one maintains all
        # seventeen indexes on the table. Writing all 11 million rows took
        # 2h02m, a quarter of the whole recalculation, and on a re-run of the
        # same data almost none of them change.
        return """
            UPDATE "locations_address" AS a SET slug = n.slug
            FROM (
                -- left(): a street slug near the limit plus a house number
                -- runs past the column
                SELECT id, left(CASE
                    WHEN street[1][2] IS NOT NULL AND street[1][2] <> ''
                        THEN slugify(street[1][2] || '-' || house_number)
                    WHEN place[1][2] IS NOT NULL AND place[1][2] <> ''
                        THEN slugify(place[1][2] || '-' || house_number)
                    ELSE slugify(name)
                END, 255) AS slug
                FROM "locations_address" a0
                WHERE true{scope}
            ) AS n
            WHERE a.id = n.id AND a.slug IS DISTINCT FROM n.slug;
        """.format(scope=RecalcScope.sql('address', 'a0'))

    @classmethod
    @transaction.atomic
    def update_address_slugs(cls):
        print("Address - deriving slugs from the linked street...")
        with connection.cursor() as cursor:
            cursor.execute(cls.get_sql_for_address_slugs())
            print("  {} derived".format(cursor.rowcount))

    #: The country an address's slug is unique in, as the slugs are scoped.
    ADDRESS_SCOPE = "coalesce(nullif({a}.country[1][2], ''), {a}.country[2][2])"

    @classmethod
    def get_sql_for_shared_address_slugs(cls):
        """
        Every live address whose slug another in its country has, with what
        may tell it apart (see utils.shared_slugs): by slug, and by id within
        one, as the repair takes them.
        """
        return """
            SELECT {scope_a}, a.slug, a.id, NOT {unlinked} AS linked,
                   a.street_name, a.settlement_name,
                   a.placesubarea[array_length(a.placesubarea, 1)][1],
                   -- the smallest of its places with a border, or failing
                   -- one its last: the town its street took is a point,
                   -- with no place inside it
                   coalesce((SELECT a.place[i][2] FROM generate_subscripts(a.place, 1) i
                             WHERE EXISTS (SELECT 1 FROM "locations_place" b
                                           WHERE b.slug = a.place[i][2] AND NOT b.is_merged
                                             AND b.border IS NOT NULL
                                             AND {scope_b} IS NOT DISTINCT FROM {scope_a})
                             ORDER BY i DESC LIMIT 1),
                            a.place[array_length(a.place, 1)][2]),
                   -- a register's house by its id there, as utils.shared_slugs
                   -- reads it: a row's id is another in every database
                   coalesce(a.way_osm_id::text, a.node_osm_id::text, a.relation_osm_id::text,
                            {registered}, a.id::text),
                   ST_X(a.center), ST_Y(a.center)
            FROM "locations_address" a
            JOIN (
                SELECT {scope_a2} AS scope, a2.slug
                FROM "locations_address" a2
                WHERE NOT a2.is_merged{restrict}
                GROUP BY {scope_a2}, a2.slug
                HAVING count(*) > 1
            ) shared ON shared.slug = a.slug AND shared.scope IS NOT DISTINCT FROM {scope_a}
            WHERE NOT a.is_merged
            ORDER BY 1, a.slug, a.id
        """.format(scope_a=cls.ADDRESS_SCOPE.format(a='a'),
                   scope_b=cls.ADDRESS_SCOPE.format(a='b'),
                   scope_a2=cls.ADDRESS_SCOPE.format(a='a2'),
                   unlinked=cls.UNLINKED.replace('a2.', 'a.'),
                   restrict=RecalcScope.sql('address', 'a2'),
                   registered=registry_token_sql('a.registry_id'))

    #: What the query above is planned with. It groups every address by its
    #: slug and joins the groups back: on Germany's 20 million that is several
    #: hashes and sorts, each allowed work_mem times hash_mem_multiplier, in
    #: the leader and in every parallel worker. At the 256MB of a tuned server
    #: it took a 14 GB machine to 84% and 92% memory pressure -- the import
    #: guard stopped one run there and systemd-oomd killed another, both
    #: eight minutes into this step. Without workers and at 64MB the step ran
    #: under 2% pressure, and in 7h17 where it had taken 9h: its time is the
    #: per-house lookups that follow, not this query. SET LOCAL ends with the
    #: transaction.
    SHARED_SLUGS_SETTINGS = (
        'SET LOCAL max_parallel_workers_per_gather = 0',
        "SET LOCAL work_mem = '64MB'",
    )

    #: The nearest place within a house's own, as utils.shared_slugs names it.
    #: Within a box first (nearest_place_params): a geography is no
    #: geometry's index, and without one the planner read every place for
    #: each house, 700 ms of them -- Poland's 105,000, past JIT's threshold
    #: as well -- which was the 3 to 6 hours this step took there, and 7h17
    #: in Germany. Within the box it is 1 ms.
    SQL_FOR_NEAREST_PLACE_WITHIN = """
        SELECT p.name FROM "locations_place" p
        WHERE NOT p.is_merged AND p.center IS NOT NULL
          AND p.place[array_length(p.place, 1)][2] = %s
          AND p.center && ST_Expand(ST_SetSRID(ST_MakePoint(%s, %s), 4326), %s, %s)
          AND ST_DWithin(p.center::geography,
                         ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s)
        ORDER BY p.center <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        LIMIT 1
    """

    @staticmethod
    def nearest_place_params(within, lon, lat, metres):
        """SQL_FOR_NEAREST_PLACE_WITHIN's, for a house at ``lon``, ``lat``."""
        # a degree of latitude is up to 0.7% shorter than METRES_PER_DEGREE:
        # the box holds all that is within reach, and the test tells
        degrees = metres * 1.01 / METRES_PER_DEGREE
        across = degrees / max(math.cos(math.radians(lat)), 0.01)
        # a box of degrees does not wrap: across the 180th meridian, or near a
        # pole, every longitude, and the latitude still narrows it
        if abs(lon) + across > 180 or abs(lat) + degrees > 89:
            across = 360
        return [within, lon, lat, across, degrees, lon, lat, metres, lon, lat]

    @classmethod
    @transaction.atomic
    def qualify_shared_address_slugs(cls):
        """
        Give each house that shares its slug with another one of its own.

        The slug they shared stays theirs as the index's shared_slug, the
        difference between the slug and the one derived (Address.slugify).
        """
        from itertools import groupby

        from psycopg2.extras import execute_values

        from ...utils.shared_slugs import NEAREST_PLACE_METRES, qualifiers, qualify

        print("Address - telling apart the houses that share a slug...")
        written, shared = [], 0
        with connection.cursor() as cursor:
            for setting in cls.SHARED_SLUGS_SETTINGS:
                cursor.execute(setting)
            cursor.execute(cls.get_sql_for_shared_address_slugs())
            rows = cursor.fetchall()
            for (scope, base), group in groupby(rows, key=lambda row: (row[0], row[1])):
                group = list(group)
                shared += 1
                houses = [{'linked': row[3], 'street_name': row[4], 'settlement': row[5],
                           'district': row[6], 'osm_id': row[8]} for row in group]
                told = [tuple(list(qualifiers(house))[:-1]) for house in houses]
                if len(set(told)) < len(told):
                    for house, row in zip(houses, group):
                        lon, lat = row[9], row[10]
                        if lon is None or not row[7]:
                            continue
                        cursor.execute(cls.SQL_FOR_NEAREST_PLACE_WITHIN,
                                       cls.nearest_place_params(row[7], lon, lat, NEAREST_PLACE_METRES))
                        found = cursor.fetchone()
                        house['nearest'] = found and found[0]
                cursor.execute(
                    'SELECT slug FROM "locations_address" a WHERE a.slug LIKE %s '
                    'AND NOT a.id = ANY(%s) AND {} IS NOT DISTINCT FROM %s'.format(
                        cls.ADDRESS_SCOPE.format(a='a')),
                    [base + '-%', [row[2] for row in group], scope])
                taken = {found[0] for found in cursor.fetchall()}
                written.extend((row[2], slug) for row, slug in zip(group, qualify(base, houses, taken)))
            for start in range(0, len(written), 1000):
                execute_values(cursor, """
                    UPDATE "locations_address" AS a SET slug = v.slug
                    FROM (VALUES %s) AS v (id, slug)
                    WHERE a.id = v.id
                """, written[start:start + 1000])
        print("  {} slugs shared by {} houses".format(shared, len(written)))

    #: What an address inherits from the place that contains it rather than
    #: working out for itself. Its place subarea is not here: those borders are
    #: small and there is nothing above them to inherit.
    ADDRESS_INHERITS = ('country', 'countrysubarea')

    @classmethod
    def get_sql_for_address_place_map(cls):
        """
        Which place contains each address, in one spatial join.

        This replaces three point-in-polygon passes over the whole address
        table with one. Measured on this data: pushing Place down onto 11
        million addresses one ancestor at a time is 27,993 statements at 1.88s
        each, extrapolating to 14h36m, and Country and CountrySubarea each cost
        another pass over the same rows against much larger borders.
        Aggregating the statement did not help -- a single statement for the
        level and batches of 2,000 ancestors both ran past generous timeouts --
        because the cost is the containment test itself, not the shape of the
        statement issuing it.

        An address inside a place is inside that place's country and country
        subarea by construction, so those two never needed testing. Only the
        place has to be found; everything above it is a join.

        No sort and no DISTINCT here: every match is kept, and choosing among
        them happens once the table is indexed, where it sorts two integers
        rather than eleven million wide rows.

        A merged place is named as the place it went into, for the houses
        that one holds too: ``named_id``. It keeps its border, and as the
        smaller of two -- a town drawn twice, the smaller folded into the
        larger by _merge_places -- it was the addresses' place, under a slug
        no indexed place carries. Only the name and slug: which place an
        address takes, by its border and size, and the country and country
        subarea it has from it are as they were -- the other's may span two
        counties and be its centre's. Where it reaches past the other --
        folded for its centre on the other's border -- the houses are as
        they were, as their streets, which skip merged borders, do not take
        the other either. One merged into nothing -- a British place
        retired as a country subarea, a US designated place left out on an
        update -- is named by nothing else, and is as it was.
        """
        return """
            DROP TABLE IF EXISTS "address_place";
            CREATE TEMPORARY TABLE "address_place" AS
            SELECT a.id AS address_id, p.id AS place_id, coalesce(live.id, p.id) AS named_id,
                   p.area AS place_area
            FROM "locations_address" a
            JOIN "locations_place" p
              ON p.border IS NOT NULL AND ST_Intersects(a.center, p.border)
            LEFT JOIN "locations_place" live
              ON p.is_merged AND live.id = p.merged_into_id AND NOT live.is_merged
             AND live.border IS NOT NULL AND ST_Intersects(a.center, live.border)
            WHERE true{scope};
            CREATE INDEX "address_place_idx" ON "address_place" (address_id, place_area);
            ANALYZE "address_place";
        """.format(scope=RecalcScope.sql('address', 'a'))

    @classmethod
    def get_sql_for_address_inherited_ancestry(cls):
        """
        Copy the place's ancestry onto its addresses, and name the place.

        The smallest containing place wins. A point inside two places is a
        boundary anomaly rather than a fact about the world, and the more
        specific one is the better answer -- where the old pass appended both,
        ordered by size.

        The place's arrays are copied as they are: they hold only real
        ancestors, since the walk no longer writes a placeholder, so the copy
        is already in its final shape.
        """
        return """
            UPDATE "locations_address" AS d SET
                country = p.country,
                countrysubarea = p.countrysubarea,
                place = array_cat(d.place, ARRAY[ARRAY[n.name, n.slug]]::varchar[])
            FROM (
                SELECT DISTINCT ON (address_id) address_id, place_id, named_id
                FROM "address_place"
                ORDER BY address_id, place_area ASC NULLS LAST, place_id
            ) AS m
            JOIN "locations_place" p ON p.id = m.place_id
            -- named as the place a merged one went into: get_sql_for_address_place_map
            JOIN "locations_place" n ON n.id = m.named_id
            WHERE d.id = m.address_id;
        """

    @classmethod
    def get_sql_for_street_inherited_ancestry(cls):
        """
        Copy the place's country and country subarea onto its streets.

        Same reasoning as for addresses, and the measurements say the same: a
        street was rewritten 7.01 times per row against an address's 1.00,
        because it still went through all four levels by containment while an
        address went through one. A street in a place is in that place's
        country and country subarea, so two of those four were computing what a
        join already knew.

        The street records its place by name and slug, and a slug is unique
        within a country, not across countries -- 84 place slugs are shared
        between Poland, Denmark and Britain, "centrum" and "berlin" between the
        first two. Joined on the slug alone, an UPDATE ... FROM that matched two
        places took whichever came first: a run that did so left 674 streets
        outside Denmark labelled Danish, 55 outside Poland labelled Polish and
        183 outside Britain labelled British, and the per-country index picks
        its rows by exactly that label. So of the places bearing the slug the
        nearest one is taken, which is right however the street got its place
        -- the one containing it, the nearest namesake the vote chose, or the
        nearest place in its country the fallback chose; a namesake in another
        country is hundreds of kilometres further off.

        The slug is read from element 1 or 2 of the array, for data written by
        the older walk that still carried a placeholder at 1.
        """
        slug = "coalesce(nullif(s2.place[1][2], ''), s2.place[2][2])"
        return """
            UPDATE "locations_street" AS s SET
                country = m.country,
                countrysubarea = m.countrysubarea
            FROM (
                SELECT s2.id, pl.country, pl.countrysubarea
                FROM (
                    SELECT * FROM "locations_street" s2
                    WHERE {slug} IS NOT NULL AND s2.center IS NOT NULL{scope}
                    OFFSET 0
                ) s2
                CROSS JOIN LATERAL (
                    SELECT p.country, p.countrysubarea
                    FROM "locations_place" p
                    WHERE p.slug = {slug}
                      AND p.center IS NOT NULL
                    ORDER BY ST_Distance(p.center, s2.center), p.id
                    LIMIT 1
                ) pl
            ) AS m
            WHERE s.id = m.id;
        """.format(slug=slug, scope=cls.street_scope('s2'))

    @classmethod
    @transaction.atomic
    def inherit_street_ancestry_from_place(cls):
        """One join, replacing two point-in-polygon passes over 2.8m streets."""
        started = datetime.now()
        print("Street - inheriting country and country subarea from its place...")
        with connection.cursor() as cursor:
            cursor.execute(cls.get_sql_for_street_inherited_ancestry())
            print("  {} streets in {}".format(
                cursor.rowcount, datetime.now() - started))

    @classmethod
    @transaction.atomic
    def inherit_address_ancestry_from_place(cls):
        """One spatial pass, then joins. See the two SQL builders for why."""
        started = datetime.now()
        with connection.cursor() as cursor:
            print("Address - finding the place that contains each address...")
            # No shared hash for this join. A parallel hash lives in the
            # dynamic shared memory under /dev/shm, and Germany's 20.6 million
            # addresses grew it past the container's 1GB in seven seconds:
            # "could not resize shared memory segment ... No space left on
            # device". Without it the workers still run in parallel, each
            # with its own private hash. SET LOCAL ends with the transaction.
            cursor.execute('SET LOCAL enable_parallel_hash = off')
            cursor.execute(cls.get_sql_for_address_place_map())
            cursor.execute('SELECT count(*) FROM "address_place"')
            matches = cursor.fetchone()[0]
            print("  {} address-place matches in {}".format(
                matches, datetime.now() - started))

            print("Address - inheriting country and country subarea from it...")
            inherited = datetime.now()
            cursor.execute(cls.get_sql_for_address_inherited_ancestry())
            print("  {} addresses in {}".format(
                cursor.rowcount, datetime.now() - inherited))

    #: Country borders cut into tiles, for testing many points against them.
    #: Norway's border is 1.95 million vertices; a tile is at most 256.
    SQL_FOR_COUNTRY_TILES = [
        'DROP TABLE IF EXISTS "address_country_tiles"',
        'CREATE TEMPORARY TABLE "address_country_tiles" AS '
        'SELECT id AS country_id, ST_Subdivide(border, 256) AS geom '
        'FROM "locations_country" WHERE border IS NOT NULL',
        'CREATE INDEX ON "address_country_tiles" USING gist (geom)',
        'ANALYZE "address_country_tiles"',
    ]

    @classmethod
    @transaction.atomic
    def place_addresses_outside_places(cls):
        print("Address - placing those no place or street placed...")
        started = datetime.now()
        with connection.cursor() as cursor:
            for statement in cls.SQL_FOR_COUNTRY_TILES:
                cursor.execute(statement)
            cursor.execute(cls.get_sql_for_address_outside_places(),
                           [cls.NEAREST_PLACE_KM * 1000])
            placed = cursor.rowcount
            cursor.execute('DROP TABLE "address_country_tiles"')
            print("  {} placed in {}".format(placed, datetime.now() - started))

    @classmethod
    @transaction.atomic
    def update_address_street_field(cls):
        print("Address - linking addresses to the street they name...")
        with connection.cursor() as cursor:
            cursor.execute(
                cls.get_sql_for_address_street_link(), [cls.ADDRESS_MATCH_METRES],
            )
            print("  {} linked".format(cursor.rowcount))

    #: A table of street ids the street steps are held to while the streets
    #: joined in this run are placed again; None otherwise.
    streets_only = None

    @classmethod
    def street_scope(cls, alias):
        """RecalcScope's clause for streets, and the joined ones alone while they are placed again."""
        scope = RecalcScope.sql('street', alias)
        if cls.streets_only:
            scope += ' AND {}.id IN (SELECT id FROM "{}")'.format(alias, cls.streets_only)
        return scope

    #: The pieces of one street: a name in a place more than once.
    SQL_FOR_NAMESAKE_STREETS = """
        CREATE TEMPORARY TABLE "namesake_streets" ON COMMIT DROP AS
        SELECT min(id) AS keeper, array_agg(id) AS ids,
               ST_Multi(ST_LineMerge(ST_Multi(ST_Union(lines)))) AS lines
        FROM "locations_street" s
        WHERE NOT is_merged AND lines IS NOT NULL
          AND place[1][2] IS NOT NULL AND place[1][2] <> ''{scope}
        GROUP BY name, place[1][2]
        HAVING count(*) > 1
    """

    @classmethod
    def get_sql_for_namesake_streets(cls):
        """
        One street of each name in each place, its pieces joined.

        A gap in the line is still the same street. The import joined the
        pieces only inside a place's border, as it read them, and a village
        drawn as a point has none: 21,973 names stood as 64,647 streets in
        Poland, and 177 of a sample of 200 were in places with no border. Run
        once every street's place is final, and before the slugs, which then
        see one street where there were several.

        The pieces keep their rows, marked as merged, as the import's own
        merge leaves them. The one that stays is measured again, as the area
        and length pass would have: geodesic length and the extent. Its centre
        stays the piece's, a point on the joined line too: its country, region
        and place were read there, and its place subareas are, next. Moved to
        a point on the whole line, the next run read them anew there, and on
        the Isle of Man 12 streets and 19 houses changed their place from one
        run to the next. The nearest point of the joined line to it, which is
        itself unless a union that had to snap moved the vertex. Each joined
        street is placed again, along its whole line, at that point: see
        place_joined_streets_again.
        """
        return [
            cls.SQL_FOR_NAMESAKE_STREETS.format(scope=RecalcScope.sql('street', 's')),
            """
            CREATE TEMPORARY TABLE "namesake_pieces" ON COMMIT DROP AS
            SELECT piece AS id, keeper
            FROM "namesake_streets", unnest(ids) AS piece
            WHERE piece <> keeper
            """,
            """
            UPDATE "locations_street" AS s SET
                lines = g.lines,
                length = ST_Length(g.lines::geography),
                center = ST_ClosestPoint(g.lines, coalesce(s.center, ST_PointOnSurface(s.lines))),
                bbox = ARRAY[ST_XMin(g.lines), ST_YMin(g.lines),
                             ST_XMax(g.lines), ST_YMax(g.lines)]
            FROM "namesake_streets" g
            WHERE s.id = g.keeper
            """,
            # what the import had merged into a piece goes on with it
            """
            UPDATE "locations_street" AS s SET merged_into_id = p.keeper
            FROM "namesake_pieces" p
            WHERE s.merged_into_id = p.id
            """,
            """
            UPDATE "locations_street" AS s SET is_merged = true, merged_into_id = p.keeper
            FROM "namesake_pieces" p
            WHERE s.id = p.id
            """,
        ]

    #: The joined streets, each placed by the pieces it was joined from.
    SQL_FOR_JOINED_TO_PLACE_AGAIN = """
        CREATE TEMPORARY TABLE "namesake_again" ON COMMIT DROP AS
        SELECT keeper AS id FROM "namesake_streets"
    """

    @classmethod
    def get_sql_for_border_places_again(cls):
        """
        The places a joined street's centre is in, as the walk gave them before the vote.

        Ordered and filtered as the walk pushes places down: see
        get_sql_for_update_denorm_fields_in_one_pass. Its country and region
        are emptied, as the walk empties them first: the vote, the country
        tiles and the place's ancestry give them again, and a street left in
        no place keeps none from the piece's place.
        """
        return """
            UPDATE "locations_street" AS d2 SET country = '{{}}', countrysubarea = '{{}}', place = coalesce((
                SELECT array_agg(ARRAY[anc.name, anc.slug]::varchar[]
                                 ORDER BY anc.area DESC NULLS LAST{level}, anc.id)
                FROM "locations_place" anc
                WHERE anc.border IS NOT NULL
                  AND ST_Intersects(d2.center, anc.border){not_merged}{same_level}{region}{ancestors}
            ), ARRAY[]::varchar[])
            WHERE d2.id IN (SELECT id FROM "namesake_again")
        """.format(ancestors=RecalcScope.sql('place', 'anc'),
                   **cls.one_pass_clauses('street', 'locations_place'))

    @classmethod
    def place_joined_streets_again(cls, cursor):
        """
        Place a joined street again, along its whole line, as the next run will.

        The vote on a street's settlement reads the houses along it, and ran
        on the pieces before they were joined: the street that stays kept its
        own piece's. Douglas Road on the Isle of Man stayed in Malew alone,
        its piece having no houses near it, while the houses along the rest
        of it say Ballasalla; the next run read them all and put it in
        Ballasalla, and its houses with it. So a joined street goes back to
        the places its centre is in, and through the vote, the nearest place
        and its place's ancestry again.

        Every one of them, not only those with a piece placed otherwise: a
        house near two pieces counts for each, and the whole line counts it
        once, so pieces that agreed can make a street the whole of it ties
        on, which the next run gives the name first in the alphabet. Poland
        joins about 22,000 streets of 64,647 pieces in a run.
        """
        cursor.execute(cls.get_sql_for_border_places_again())
        cls.streets_only = 'namesake_again'
        try:
            cls.update_street_place_field()
            cls.inherit_street_ancestry_from_place()
        finally:
            cls.streets_only = None

    @classmethod
    def split_namesakes_by_settlement(cls, cursor):
        """
        One street of each name in each place -- and in each settlement of it.

        Where the place is a municipality of villages, each has its own
        Østergade, and their houses say which: see utils.settlements. A group
        of pieces whose houses name more than one settlement is joined as the
        streets it is, and a street of one piece is left as it is.
        """
        from ...utils.settlements import streets_of

        cursor.execute('SELECT keeper, ids FROM "namesake_streets" ORDER BY keeper')
        split = 0
        for keeper, ids in cursor.fetchall():
            groups = streets_of(ids, cls.ADDRESS_MATCH_METRES, cls.MATCH_BOX_DEGREES)
            if len(groups) < 2:
                continue
            split += 1
            cursor.execute('DELETE FROM "namesake_streets" WHERE keeper = %s', [keeper])
            for group in groups:
                if len(group) > 1:
                    cursor.execute("""
                        INSERT INTO "namesake_streets" (keeper, ids, lines)
                        SELECT min(id), array_agg(id ORDER BY id),
                               ST_Multi(ST_LineMerge(ST_Multi(ST_Union(lines))))
                        FROM "locations_street" WHERE id = ANY(%s)
                    """, [group])
        return split

    @classmethod
    @transaction.atomic
    def merge_namesake_streets(cls):
        print("Street - joining the pieces of each street...")
        with connection.cursor() as cursor:
            groups, pieces, joined, onwards, merged = cls.get_sql_for_namesake_streets()
            # dropped at commit, which a test's transaction never reaches
            cursor.execute('DROP TABLE IF EXISTS "namesake_streets"')
            cursor.execute('DROP TABLE IF EXISTS "namesake_pieces"')
            cursor.execute('DROP TABLE IF EXISTS "namesake_again"')
            cursor.execute(groups)
            split = cls.split_namesakes_by_settlement(cursor)
            if split:
                print("  {} names in more than one settlement of their place".format(split))
            cursor.execute(pieces)
            cursor.execute(joined)
            names = cursor.rowcount
            cursor.execute(onwards)
            cursor.execute(merged)
            print("  {} streets from {} more pieces".format(names, cursor.rowcount))
            cursor.execute(cls.SQL_FOR_JOINED_TO_PLACE_AGAIN)
            cursor.execute('SELECT count(*) FROM "namesake_again"')
            again = cursor.fetchone()[0]
            if again:
                print("  {} placed again, along the whole street".format(again))
                cls.place_joined_streets_again(cursor)

    #: An address with no street yet, in any of the shapes the array can take.
    UNLINKED = """(a2.street IS NULL
                   OR array_length(a2.street, 1) IS NULL
                   OR a2.street = ARRAY[ARRAY['','']]::varchar[])"""

    @classmethod
    def get_sql_for_address_street_in_place(cls):
        """
        Point an address at the street it names in its own place, however far.

        The first link looks no further than ADDRESS_MATCH_METRES, and in a
        city a house can stand further than that from the line of its street:
        a block set back across a courtyard, a building in an estate. 474,944
        of Poland's addresses naming a street had none, and of a sample of
        420 of them 371 had a street of exactly that name in their own place,
        362 of those 100-500 m away. With the pieces of each street joined,
        one name in one place is one street, so distance has nothing left to
        decide.
        """
        return """
            UPDATE "locations_address" AS a SET street = x.pair
            FROM (
                SELECT a2.id, ARRAY[ARRAY[s.name, s.slug]]::varchar[] AS pair
                -- OFFSET 0 keeps the filter inside, as in the first link
                FROM (
                    SELECT * FROM "locations_address" a2
                    WHERE a2.street_name <> '' AND a2.center IS NOT NULL
                      AND a2.place[1][2] IS NOT NULL AND a2.place[1][2] <> ''
                      AND {unlinked}{scope}
                    OFFSET 0
                ) a2
                CROSS JOIN LATERAL (
                    SELECT name, slug
                    FROM "locations_street"
                    WHERE NOT is_merged AND lines IS NOT NULL
                      AND name = a2.street_name
                      AND place[1][2] = a2.place[1][2]
                    ORDER BY lines <-> a2.center
                    LIMIT 1
                ) s
            ) AS x
            WHERE a.id = x.id;
        """.format(unlinked=cls.UNLINKED, scope=RecalcScope.sql('address', 'a2'))

    #: For the lookup above: by name and place, where the name alone would
    #: read every Polna in the country -- 7,964 of them in Poland.
    SQL_FOR_STREET_NAME_PLACE_INDEX = (
        'CREATE INDEX IF NOT EXISTS "locations_street_name_place_tmp" '
        'ON "locations_street" (name, (place[1][2])) WHERE NOT is_merged')

    @classmethod
    @transaction.atomic
    def link_addresses_to_streets_in_their_place(cls):
        print("Address - linking the rest to the street they name in their place...")
        with connection.cursor() as cursor:
            cursor.execute(cls.SQL_FOR_STREET_NAME_PLACE_INDEX)
            cursor.execute('ANALYZE "locations_street"')
            cursor.execute(cls.get_sql_for_address_street_in_place())
            linked = cursor.rowcount
            cursor.execute('DROP INDEX "locations_street_name_place_tmp"')
            print("  {} linked".format(linked))

    @classmethod
    def get_sql_for_address_in_its_streets_town(cls):
        """
        Put a house in the town its street took, where the house names it.

        A house is placed by the borders it is inside, and a town that is a
        point has none: Aarhus is a point in Aarhus Kommune, Linköping one in
        Linköpings kommun. Its streets take it by what their houses name
        (get_sql_for_street_settlement_from_addresses), and the houses were
        left in the kommune alone -- "Frederiks Allé 106" was in Aarhus
        Kommune and not in Aarhus, under a street that was.

        A house takes the street's town if the town is a point, if it is in
        the house's own smallest place -- the street's array has that next to
        last, as the vote writes it, and the town's own array has it -- and
        if the house names it, as it is or as a post town (POST_TOWNS). A
        house on a road between two villages stays out of the one it does
        not name, one outside a town with a border stays out of it, and one
        in a borough stays out of the city its street took as its region's
        seat: London is a point in Westminster, not in Southwark. The town
        comes last, and nothing a house is in is taken from it.
        """
        scope = cls.ADDRESS_SCOPE
        last = 'array_length(s.place, 1)'
        return """
            WITH {post_towns}
            UPDATE "locations_address" AS a
            SET place = array_cat(a.place, s.place[{last}:{last}])
            FROM "locations_street" s, "locations_place" t
            WHERE s.slug = a.street[1][2] AND NOT s.is_merged
              AND {street_country} IS NOT DISTINCT FROM {address_country}
              AND NOT a.is_merged AND a.settlement_name <> ''
              AND array_length(a.place, 1) >= 1 AND {last} >= 2
              -- the town is in the house's smallest place
              AND s.place[{last} - 1][2] = a.place[array_length(a.place, 1)][2]
              -- and is a point, which no border put the house in
              AND t.slug = s.place[{last}][2] AND NOT t.is_merged AND t.border IS NULL
              AND {town_country} IS NOT DISTINCT FROM {address_country}
              -- inside that place: not the seat of a region the street took
              -- by its borough's (London; a Swedish län's seat elsewhere)
              AND a.place[array_length(a.place, 1)][2] = ANY(ARRAY(SELECT unnest(t.place[:][2:2])))
              -- and the house names it
              AND (a.settlement_name = t.name
                   OR EXISTS (SELECT 1 FROM said_towns w
                              WHERE w.said = a.settlement_name AND t.name = ANY(w.towns))){scope}
        """.format(post_towns=cls.POST_TOWNS.format(address_scope=RecalcScope.sql('address', 'a')),
                   last=last, street_country=scope.format(a='s'), town_country=scope.format(a='t'),
                   address_country=scope.format(a='a'), scope=RecalcScope.sql('address', 'a'))

    @classmethod
    @transaction.atomic
    def place_addresses_in_their_streets_town(cls):
        print("Address - putting houses in the town their street is in...")
        with connection.cursor() as cursor:
            cursor.execute(cls.get_sql_for_address_in_its_streets_town())
            print("  {} put in it".format(cursor.rowcount))

    #: What an address's slug will be, as get_sql_for_address_slugs makes it:
    #: one number on one street, or in one place when there is no street.
    ADDRESS_SLUG = """left(CASE
        WHEN street[1][2] IS NOT NULL AND street[1][2] <> ''
            THEN slugify(street[1][2] || '-' || house_number)
        WHEN place[1][2] IS NOT NULL AND place[1][2] <> ''
            THEN slugify(place[1][2] || '-' || house_number)
        ELSE slugify(name)
    END, 255)"""

    @classmethod
    def get_sql_for_repeated_houses(cls):
        """
        Every address whose number comes more than once on its street.

        On its street by the slug it will have, and among the addresses with
        no street yet by the street they name as well, since their slug is
        their place's. Which of them are one house is distance, decided in
        Python: see utils.duplicates.
        """
        return """
            SELECT id, slug, named, ST_X(center), ST_Y(center), outline, postcode, registered,
                   postcode_from
            FROM (
                SELECT id, {slug} AS slug,
                       CASE WHEN {unlinked} THEN street_name ELSE '' END AS named,
                       center, (way_osm_id IS NOT NULL OR relation_osm_id IS NOT NULL) AS outline,
                       postcode, registry_id <> '' AS registered,
                       -- the register its postcode is from, '' where it is OSM's own
                       CASE WHEN registry_id <> '' THEN split_part(registry_id, ':', 1)
                            ELSE postcode_registry END AS postcode_from,
                       count(*) OVER (PARTITION BY {slug},
                                      CASE WHEN {unlinked} THEN street_name ELSE '' END) AS n
                FROM "locations_address" a2
                WHERE NOT is_merged AND center IS NOT NULL AND house_number <> ''{scope}
            ) t
            WHERE n > 1
            ORDER BY slug, named, id
        """.format(slug=cls.ADDRESS_SLUG, unlinked=cls.UNLINKED,
                   scope=RecalcScope.sql('address', 'a2'))

    @classmethod
    def resolve_repeated_houses(cls, rows):
        """
        ``rows`` as the query above returns them -> what to write.

        ``(kept, merged)``: for each house that stays, ``(id, lon, lat,
        postcode, the register it is from)``, and ``(id, kept id)`` for each
        row it stands for. A postcode OSM carries comes before one a register
        gave, on OSM's row or its own.
        """
        from itertools import groupby

        from ...utils.duplicates import clusters, keeper, merged_center, merged_postcode

        kept, merged = [], []
        for _, group in groupby(rows, key=lambda row: (row[1], row[2])):
            group = list(group)
            points = [(row[3], row[4]) for row in group]
            for members in clusters(points):
                if len(members) < 2:
                    continue
                rows_ = [group[i] for i in members]
                outlines = [row[5] for row in rows_]
                # a register's row stands for no house OSM has (registries)
                registered = [bool(row[7]) if len(row) > 7 else False for row in rows_]
                given = [row[8] if len(row) > 8 else '' for row in rows_]
                stays = rows_[keeper(outlines, registered)]
                lon, lat = merged_center([(row[3], row[4]) for row in rows_], outlines, registered)
                postcode = merged_postcode([row[6] for row in rows_],
                                           [bool(code) or added for code, added in zip(given, registered)])
                # its register's where no row carries it as OSM's own
                sources = [code for row, code in zip(rows_, given) if postcode and row[6] == postcode]
                kept.append((stays[0], lon, lat, postcode, '' if '' in sources else (sources or [''])[0]))
                merged.extend((row[0], stays[0]) for row in rows_ if row is not stays)
        return kept, merged

    @classmethod
    @transaction.atomic
    def merge_repeated_houses(cls):
        """
        One address for each house, where the extract has several.

        Mostly a shop or an office carrying the address of the building it is
        in, several buildings under one number, or an address point and the
        outline of its building: see utils.duplicates. The rest keep their
        rows, marked as merged, and the index leaves them out. Then a house
        of no street that is a street's goes into it, whole
        (get_sql_for_houses_of_no_street).
        """
        from django.contrib.gis.geos import Point
        from psycopg2.extras import execute_values

        print("Address - one row for each house...")
        with connection.cursor() as cursor:
            cursor.execute(cls.get_sql_for_repeated_houses())
            kept, merged = cls.resolve_repeated_houses(cursor.fetchall())
            if kept:
                # the box around the point, as the model's own hook makes it
                rows = [(pk, lon, lat, postcode, given, Address(center=Point(lon, lat)).near_bbox())
                        for pk, lon, lat, postcode, given in kept]
                execute_values(cursor, """
                    UPDATE "locations_address" AS a SET
                        center = ST_SetSRID(ST_MakePoint(v.lon, v.lat), 4326),
                        postcode = v.postcode,
                        postcode_registry = v.given,
                        bbox = v.bbox::double precision[]
                    FROM (VALUES %s) AS v(id, lon, lat, postcode, given, bbox)
                    WHERE a.id = v.id
                """, rows, page_size=1000)
            if merged:
                # what was merged into a row goes on with it, then the row
                execute_values(cursor, """
                    UPDATE "locations_address" AS a SET merged_into_id = v.keeper
                    FROM (VALUES %s) AS v(id, keeper)
                    WHERE a.merged_into_id = v.id
                """, merged, page_size=1000)
                execute_values(cursor, """
                    UPDATE "locations_address" AS a SET is_merged = true, merged_into_id = v.keeper
                    FROM (VALUES %s) AS v(id, keeper)
                    WHERE a.id = v.id
                """, merged, page_size=1000)
            print("  {} houses from {} more rows".format(len(kept), len(merged)))
            # once each house is one: those of no street that are a street's
            cursor.execute(cls.get_sql_for_houses_of_no_street())
            taken = cursor.fetchall()
            if taken:
                # for each street's house the one postcode it may take: OSM's own before a
                # register's, then the least id, whatever page of the update it is on
                given = {}
                for gone, into, postcode, source in sorted(
                        (row for row in taken if row[2]), key=lambda row: (row[1], row[3] != '', row[0])):
                    given.setdefault(into, (into, postcode, source))
                execute_values(cursor, cls.HOUSE_OF_NO_STREET_POSTCODE, list(given.values()), page_size=1000)
                pairs = [(gone, into) for gone, into, *_ in taken]
                execute_values(cursor, """
                    UPDATE "locations_address" AS a SET merged_into_id = v.keeper
                    FROM (VALUES %s) AS v(id, keeper)
                    WHERE a.merged_into_id = v.id
                """, pairs, page_size=1000)
                execute_values(cursor, """
                    UPDATE "locations_address" AS a SET is_merged = true, merged_into_id = v.keeper
                    FROM (VALUES %s) AS v(id, keeper)
                    WHERE a.id = v.id
                """, pairs, page_size=1000)
            print("  {} of no street into the house of a street of their name".format(len(taken)))

    #: How far, in degrees, the house of a street is looked for that one of no
    #: street of its name may be: SAME_HOUSE_METRES east at 80 degrees north,
    #: and more of a metre elsewhere; measured in metres after.
    REACH_DEGREES = round(SAME_HOUSE_METRES / (111320 * math.cos(math.radians(80))), 6)

    @classmethod
    def get_sql_for_houses_of_no_street(cls):
        """
        ``(id, id of the house it is, its postcode, the register that is
        from)`` of each house of no street at all that is the house of a
        street in its place, of its name in any case and its number as it
        is, and within
        SAME_HOUSE_METRES of it -- the nearest of them, in metres, flat, as
        utils.duplicates measures them.

        "Plac Defilad 1" of addr:place=Plac Defilad, twice, beside Plac
        Defilad 1 of addr:street in Warsaw: three of one score, answered in
        any order. 874 of Poland's houses had one (pl-2027-01-01), a square's
        or a village's of its name ("Czechy 239d" in Czechy), or a register's
        house of none beside OSM's of a street. Once merge_repeated_houses has
        made each house one, and of each whole: the house of the street stays
        as it is, where it is. OSM's house of no street does not go into a
        register's (a register's stands for none OSM has).
        """
        metres = """sqrt(power((ST_X(s.center) - ST_X(l.center))
                                * cos(radians((ST_Y(s.center) + ST_Y(l.center)) / 2)) * 111320, 2)
                          + power((ST_Y(s.center) - ST_Y(l.center)) * 110540, 2))"""
        houses = """
                SELECT a2.id, a2.place[1][2] AS place_slug, lower(a2.name) AS lowered, a2.house_number,
                       a2.center,
                       a2.registry_id <> '' AS registered, a2.postcode,
                       -- the register its postcode is from, '' where it is OSM's own
                       CASE WHEN a2.registry_id <> '' THEN split_part(a2.registry_id, ':', 1)
                            ELSE a2.postcode_registry END AS postcode_from
                FROM "locations_address" a2
                WHERE NOT a2.is_merged AND a2.center IS NOT NULL AND a2.house_number <> ''
                  AND a2.place[1][2] <> ''{scope}""".format(scope=RecalcScope.sql('address', 'a2'))
        return """
            WITH streetless AS MATERIALIZED ({houses} AND a2.street_name = '' AND {unlinked}),
            of_a_street AS MATERIALIZED ({houses} AND NOT {unlinked}),
            near AS (
                SELECT s.id, l.id AS into_id, {metres} AS metres, s.postcode, s.postcode_from
                FROM streetless s
                -- its number as it is: a link to its slug is kept by OSM id and number
                -- (search.former_slugs), which 239D and 239d are two of
                JOIN of_a_street l ON l.place_slug = s.place_slug AND l.lowered = s.lowered
                                  AND l.house_number = s.house_number
                                  AND ST_DWithin(s.center, l.center, {reach})
                                  AND (s.registered OR NOT l.registered)
            )
            SELECT DISTINCT ON (id) id, into_id, postcode, postcode_from
            FROM near WHERE metres <= {same}
            ORDER BY id, metres, into_id
        """.format(houses=houses, unlinked=cls.UNLINKED, metres=metres, reach=cls.REACH_DEGREES,
                   same=SAME_HOUSE_METRES)

    #: The postcode of the house of no street given to the street's, with the
    #: register it is from, where that has none, or has a register's and this
    #: is OSM's own: as merged_postcode has them, OSM's before a register's.
    HOUSE_OF_NO_STREET_POSTCODE = """
        UPDATE "locations_address" AS a SET postcode = v.postcode, postcode_registry = v.given
        FROM (VALUES %s) AS v(into_id, postcode, given)
        WHERE a.id = v.into_id AND (a.postcode = '' OR (a.postcode_registry <> '' AND v.given = ''))
    """

    #: How many settlements a street keeps from its addresses, and how many of
    #: its houses have to name one: one house may be a typo.
    POSTAL_NAMES = 3
    POSTAL_NAME_HOUSES = 2

    @classmethod
    def get_sql_for_street_postal_names(cls):
        """
        Give each street the settlements its addresses name, the most named first.

        A house says which town it is in by its post office, in America and in
        Sweden: Lehigh Avenue is in Lackawanna and Basswood Drive in
        Cheektowaga, and their houses say Buffalo. us-ny-2026-11-25 put them in
        Buffalo by that, and us-ny-2026-12-07 in the places their borders put
        them in (#29), where "Lehigh Avenue Buffalo" no longer found them. The
        street stays where it is; the names are searched as well. Most are
        the street's own place, and the index leaves those out.
        """
        return """
            UPDATE "locations_street" AS s SET postal_names = x.names
            FROM (
                SELECT slug, array_agg(name ORDER BY houses DESC, name) AS names
                FROM (
                    SELECT a.street[1][2] AS slug, a.settlement_name AS name, count(*) AS houses,
                           row_number() OVER (PARTITION BY a.street[1][2]
                                              ORDER BY count(*) DESC, a.settlement_name) AS rank
                    FROM "locations_address" a
                    WHERE NOT a.is_merged AND a.settlement_name <> '' AND cardinality(a.street) > 0
                    GROUP BY a.street[1][2], a.settlement_name
                    HAVING count(*) >= %(houses)s
                ) named
                WHERE rank <= %(most)s
                GROUP BY slug
            ) x
            WHERE s.slug = x.slug AND NOT s.is_merged
        """

    @classmethod
    @transaction.atomic
    def update_street_postal_names(cls):
        print("Street - the settlements its addresses name...")
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE "locations_street" SET postal_names = '{}' WHERE cardinality(postal_names) > 0""")
            cursor.execute(cls.get_sql_for_street_postal_names(),
                           {'houses': cls.POSTAL_NAME_HOUSES, 'most': cls.POSTAL_NAMES})
            print("  {} streets".format(cursor.rowcount))

    #: The share of a street's, a place's or a district's houses with a
    #: postcode that have to carry one for it to have it, and of all its
    #: houses; or of the houses carrying the postcode. A postcode alone is
    #: found by what carries it, the biggest first: the few houses of
    #: Kraków's 30,000 with Wieliczka's 32-020 -- typos, or the city's edge --
    #: are neither, and would have put Kraków before Wieliczka for it. One
    #: house of a street of fifty is the first, where an Eircode is each
    #: house's own, and a town's few houses with a postcode have its codes by
    #: it; three of a city of 30,000 where 300 carry one are no thousandth of
    #: it. The 230 of Luxembourg's 1420, under 1% of the city's houses, are
    #: every house of the second, and the 25 of Wieliczka's 2,000 within
    #: Kraków's border no half of it.
    POSTCODE_SHARE = 0.01
    POSTCODE_ALL_SHARE = 0.001
    POSTCODE_CODE_SHARE = 0.5
    #: The houses a postcode needs for the second: a code of a street's piece
    #: -- Britain's SW1A 1AA, the Netherlands' 1012 LG, an Eircode, a house's
    #: own -- is its street's and its houses', and not Amsterdam's, which
    #: would carry 26,000 of them.
    POSTCODE_CODE_HOUSES = 50
    #: A postcode of digits as one typed alone is read (api.queries.ALONE:
    #: 31-019, 10115, 8001, 111 51), a country's letters before them or not,
    #: needs none: Poland's are small (the median one is 13 houses in Warsaw,
    #: 27 in Kraków), and under the floor Warsaw carried 565 of its 3,749 and
    #: Kraków 322 of its 1,107, so 31-019 alone, 27 houses of Floriańska and
    #: św. Tomasza, found its streets and not Kraków. Still half of the
    #: postcode's houses: Wieliczka's twelve within Kraków's border are not.
    #: Not America's ZIP+4 nor Portugal's 1000-001, a block's or a street
    #: piece's, which are not read alone and would fill Lisbon.
    POSTCODE_DIGITS = r'^([[:alpha:]]{1,2}-)?([0-9]{2}-[0-9]{3}|[0-9]{4,5}|[0-9]{3} [0-9]{2})$'
    #: And in a form POSTCODE_SHAPE_SHARE of the country's houses with a
    #: postcode have, its digits as any: a house of Kraków tagged 2024 or
    #: 31-91, which no other house carries, has half of its postcode's houses,
    #: and Poland's are 99-999. Czechia's addresses carry 110 00 and 11000.
    POSTCODE_SHAPE_SHARE = 0.1
    #: And the most any one carries, the most carried first, whatever the
    #: country's postcodes are like: each is in its document and on its
    #: detail endpoint. Warsaw's 3,749 within it.
    POSTCODES_MOST = 5000

    #: What carries the postcodes of its addresses, and the address's array
    #: that names it.
    POSTCODE_HOLDERS = (('street', 'street'), ('place', 'place'), ('placesubarea', 'placesubarea'))

    @classmethod
    def get_sql_for_postcodes(cls, model_name, field):
        """
        Give each street, place or district the postcodes its addresses carry.

        Only an address carried a postcode, so "31-019" typed alone found
        nothing: the query was looked for in names. Each of the address's
        own -- its street, every place and every district it is in -- takes
        the postcode, the most carried first. One in the country of the
        address, since a slug is unique within a country, and one carried by
        POSTCODE_SHARE of its houses with a postcode and POSTCODE_ALL_SHARE of
        all of them, or by POSTCODE_CODE_SHARE of the country's houses with
        the postcode where it has POSTCODE_CODE_HOUSES, or is POSTCODE_DIGITS
        in a form of POSTCODE_SHAPE_SHARE of them; POSTCODES_MOST at most.
        Written only where it changes.
        """
        return """
            WITH carried AS (
                -- with the houses that carry none, as one more postcode ''
                SELECT coalesce({country}, '') AS country, u.slug, a.postcode, count(*) AS houses
                FROM "locations_address" a
                -- the slug of each: a place in a town, or a district in another
                CROSS JOIN LATERAL unnest(a.{field}[:][2:2]) AS u(slug)
                WHERE NOT a.is_merged AND u.slug <> ''{address_scope}
                GROUP BY 1, 2, 3
            ), coded AS (
                -- the houses of the country that carry each postcode
                SELECT coalesce({country}, '') AS country, a.postcode, count(*) AS houses
                FROM "locations_address" a
                WHERE NOT a.is_merged AND a.postcode <> ''{address_scope}
                GROUP BY 1, 2
            ), forms AS (
                -- the houses of the country that carry each form, 99-999,
                -- its letters before it or not
                SELECT country, {shape} AS shape, sum(houses) AS houses,
                       sum(sum(houses)) OVER (PARTITION BY country) AS every
                FROM coded
                GROUP BY 1, 2
            ), kept AS (
                SELECT c.country, c.slug,
                       (array_agg(c.postcode ORDER BY c.houses DESC, c.postcode))[1:%(most)s] AS codes
                FROM (
                    SELECT c.*, sum(houses) OVER (PARTITION BY country, slug) AS every,
                           sum(houses) FILTER (WHERE postcode <> '') OVER (PARTITION BY country, slug) AS coded
                    FROM carried c
                ) c
                JOIN coded d ON d.country = c.country AND d.postcode = c.postcode
                JOIN forms f ON f.country = d.country AND f.shape = {shape_d}
                WHERE (c.houses >= %(share)s * c.coded AND c.houses >= %(all_share)s * c.every)
                   OR (c.houses >= %(code_share)s * d.houses
                       AND (d.houses >= %(code_houses)s
                            OR (d.postcode ~ %(digits)s AND f.houses >= %(shape_share)s * f.every)))
                GROUP BY c.country, c.slug
            )
            UPDATE "locations_{model}" AS t SET postcodes = coalesce(k.codes, ARRAY[]::varchar[])
            FROM "locations_{model}" AS t2
            LEFT JOIN kept k ON k.slug = t2.slug AND k.country = coalesce({row_country}, '')
            WHERE t.id = t2.id AND NOT t2.is_merged{scope}
              AND t.postcodes IS DISTINCT FROM coalesce(k.codes, ARRAY[]::varchar[])
        """.format(model=model_name, field=field, address_scope=RecalcScope.sql('address', 'a'),
                   scope=RecalcScope.sql(model_name, 't2'),
                   # from element 2 where an older walk left ['',''] in 1
                   country=assigned('a'), row_country=assigned('t2'),
                   shape=cls.POSTCODE_SHAPE_SQL.format(code='postcode'),
                   shape_d=cls.POSTCODE_SHAPE_SQL.format(code='d.postcode'))

    #: A postcode's form: its digits as 9, the country's letters before it off.
    POSTCODE_SHAPE_SQL = r"""regexp_replace(regexp_replace({code}, '^[[:alpha:]][[:alpha:]]?-', ''), '[0-9]', '9', 'g')"""

    @classmethod
    def update_postcodes(cls):
        """The postcodes of the addresses of each street, place and district; see get_sql_for_postcodes."""
        for model_name, field in cls.POSTCODE_HOLDERS:
            print("{} - the postcodes its addresses carry...".format(model_name))
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(cls.get_sql_for_postcodes(model_name, field),
                               {'share': cls.POSTCODE_SHARE, 'all_share': cls.POSTCODE_ALL_SHARE,
                                'code_share': cls.POSTCODE_CODE_SHARE, 'code_houses': cls.POSTCODE_CODE_HOUSES,
                                'digits': cls.POSTCODE_DIGITS, 'shape_share': cls.POSTCODE_SHAPE_SHARE,
                                'most': cls.POSTCODES_MOST})
                print("  {} rows changed".format(cursor.rowcount))

    @classmethod
    @transaction.atomic
    def update_street_place_field(cls):
        """
        Give every street a settlement, best evidence first.

        An address states which settlement a street is in; a nearest-place
        search guesses. So the addresses go first and the guess only fills
        what they leave.
        """
        with connection.cursor() as cursor:
            print("Street - reading the settlement from its own addresses...")
            cursor.execute(
                cls.get_sql_for_street_settlement_from_addresses(),
                [cls.ADDRESS_MATCH_METRES, cls.NEAREST_PLACE_KM * 1000],
            )
            print("  {} from addresses".format(cursor.rowcount))

            print("Street - placing the rest in a country by its border...")
            for statement in cls.SQL_FOR_COUNTRY_TILES:
                cursor.execute(statement)
            cursor.execute(cls.get_sql_for_placeless_street_country())
            print("  {} placed".format(cursor.rowcount))
            cursor.execute('DROP TABLE "address_country_tiles"')

            print("Street - attaching what is left to the nearest place...")
            cursor.execute(
                cls.get_sql_for_street_place_field(),
                [cls.NEAREST_PLACE_KM * 1000],
            )
            print("  {} by proximity".format(cursor.rowcount))

    @classmethod
    def get_sql_for_search_vector(cls, model_class):
        search_concat_args = []
        if hasattr(model_class, 'denorm_fields'):
            for denorm_field in model_class.denorm_fields:
                search_concat_args.append(
                    """replace(
                        slugify(
                            array_to_string(
                                {denorm_field}[1:array_length({denorm_field}, 1)][1],
                                ' '
                            )
                        ),
                        '-',
                        ' '
                    )""".format(**{
                        'denorm_field': denorm_field
                    })
                )
                search_concat_args.append("' '")
        search_concat_args.append("replace(slugify(name), '-', ' ')")
        return """
            UPDATE "locations_{model_name}" SET search_vector = to_tsvector('english', concat({search_concat_args}));
            UPDATE "locations_{model_name}" SET search_vector_name = to_tsvector('english', slugify(name));
        """.format(**{
            'model_name': model_class.__name__.lower(),
            'search_concat_args': ", ".join(search_concat_args)
        })

    @classmethod
    @transaction.atomic
    def update_search_vector_field(cls):
        for denormalized_model_class in cls.DENORMALIZED_MODEL_CLASSES:
            print("{} - updating search vector field...".format(denormalized_model_class.__name__))
            sql = cls.get_sql_for_search_vector(denormalized_model_class)
            with connection.cursor() as cursor:
                cursor.execute(sql)

    #: Why a run on its own is refused: since the inheritance steps, containment
    #: no longer gives a street its country and country subarea, nor an
    #: address its country subarea, place and street. Emptied here, nothing
    #: here refills them, and locations_reindex --country picks rows by country.
    #: With or without cleaning first: on rows that have their ancestry it is
    #: appended a second time, and on fresh ones what the walk inherits is
    #: never given. The walk, locations_recalculate_all, says it is the caller.
    ON_ITS_OWN = (
        'The ancestry is pushed down by locations_recalculate_all, a level at a time between '
        'steps of its own: a street\'s country and country subarea, and an address\'s place and '
        'street, come from those steps, and on its own this would leave streets without a '
        'country, which drops them out of the next index. Run locations_recalculate_all for the '
        'ancestry, or this with --search-vector-only for the search vectors.')

    #: Passed by locations_recalculate_all alone, never on the command line.
    stealth_options = ('in_the_walk',)

    def handle(self, *args, **options):
        if options.get('search_vector_only'):
            if options.get('types') or options.get('no_search_vector'):
                raise CommandError('--search-vector-only takes no types, nor --no-search-vector')
            stop_logging_queries(self.stdout)
            relax_durability(self.stdout)
            self.update_search_vector_field()
            return
        if not options.get('in_the_walk'):
            raise CommandError(self.ON_ITS_OWN)
        stop_logging_queries(self.stdout)
        relax_durability(self.stdout)
        model_classes = self.selected_model_classes(options.get('types'))

        if not options.get('no_clean_before'):
            self.clean_denorm_fields_before_update()
        self.written = {}
        self.find_points_at_sea(report=self.stdout.write)
        try:
            for model_class in model_classes:
                started = datetime.now()
                print("{} - updating denorm fields...".format(model_class.__name__))
                self.update_denorm_fields_for_model_class(
                    model_class, one_pass=options.get('one_pass'),
                    report=self.stdout.write,
                )
                self.place_points_at_sea(model_class, report=self.stdout.write)
                self.stdout.write('  {} pushed down in {}'.format(
                    model_class.__name__, datetime.now() - started))
        finally:
            self.forget_points_at_sea()
        self.report_writes()
        if not options.get('no_clean_after'):
            self.clean_denorm_fields_after_update()
            # only meaningful once every place has been pushed down, and the
            # placeholder element stripped
            self.update_street_place_field()
        if not options.get('no_search_vector'):
            self.update_search_vector_field()

    def report_writes(self):
        """
        How many row rewrites each level cost, and how many rows that is per
        row of the table.

        Where the time goes is not the statements, it is the writes: every
        rewrite is a new row version, and with the table packed at fillfactor
        100 and no index covering the denormalised arrays, each one maintains
        every index on the table. A ratio well above 1 is the signal that a
        level is rewriting the same rows repeatedly.
        """
        if not self.written:
            return
        self.stdout.write('\nrows rewritten:')
        for (ancestor, descendant), (statements, rows) in sorted(self.written.items()):
            live = apps.get_model('locations', descendant).objects.count() or 1
            self.stdout.write('  {:>14} -> {:<14} {:>12} rows in {:>6} statement(s)'
                              '  ({:.2f} per row)'.format(
                                  ancestor, descendant, rows, statements, rows / live))
