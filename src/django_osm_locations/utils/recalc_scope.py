"""
Restricting a recalculation to one country.

The recalculation is global: adding a country, or re-importing one, meant
recalculating every country already in the database -- ten hours for Poland
and Denmark, and more with each country added -- although slugs are already
unique per country and nothing in Poland changes when France arrives.

A scoped run lists the rows that belong to one country in a table, once, and
every step of the walk restricts itself to them. What belongs to the country
is decided without a schema change, because the country a row is in is
already written on it by the previous run -- except on rows that have never
been through one, such as those of a fresh import. So a row is in scope when

* its country array already names the country, or
* its country array is empty and its position lies inside the country's
  border, or
* its country array is empty, it lies inside no border at all -- a pier's
  centre after the border was clipped to the coastline -- and this is the
  nearest country in metres, within ORPHAN_METRES, or
* it is a place or a place subarea in the sea, and the country's land is
  what places it (claim_points_at_sea).

The last rule cannot pull in a neighbour's rows across a land border: those
lie inside the neighbour's border, so the nearest border to them is at distance
zero, and the rule takes only rows whose nearest border is further than that.

Both geometric rules run against the borders cut into small tiles, not against
the borders themselves. Norway's clipped border has millions of vertices, and
every fresh row tested against it whole -- and measured to every country's
border in turn to find the nearest -- kept the scope building for half an hour
before it reached the streets. A tile is a few hundred vertices, found through
its own index.
"""
from django.db import connection
from django.db.models.expressions import RawSQL

TABLE = 'locations_recalc_scope'

#: Every country's border cut into tiles, for the duration of a build.
TILES = 'locations_recalc_border_tiles'

#: Vertices per tile: ST_Subdivide's own default, and a size at which a
#: point-in-polygon test is no longer worth measuring.
TILE_VERTICES = 256

#: How far outside every border an unplaced row may be and still be claimed by
#: the nearest country: enough for a pier or a bridge off a clipped coastline,
#: and nowhere near enough to reach across a country. In metres, not degrees,
#: which shrink east to west towards the pole: 0.05 degrees, as this was, is
#: 5.6km north-south everywhere but 2.4km east-west at 65 degrees north.
ORPHAN_METRES = 5000

#: Metres in a degree of latitude, and of longitude on the equator: near
#: enough over the few kilometres it measures.
METRES_PER_DEGREE = 111320


def cos_lat(point):
    """How long a degree of longitude is at the point, in degrees of latitude."""
    # bounded away from zero for a point on a pole, which divides by it
    return 'greatest(cos(radians(ST_Y({}))), 0.01)'.format(point)


def flattened(geometry, at):
    """
    The geometry with its degrees of longitude shrunk to their length at the
    latitude of the point `at`, so that a distance between the two, in
    degrees, is a distance in metres over METRES_PER_DEGREE.

    The geometry stays planar, as ST_Intersects sees it, rather than becoming
    geography: a tile's edges in geography are great circles, which a cut
    line a degree long bows 100m off.
    """
    return 'ST_Scale({}, {}, 1)'.format(geometry, cos_lat(at))


def metres_between(geometry, point):
    """The distance from the point to the geometry, in metres; see flattened()."""
    return 'ST_Distance({}, {}) * {}'.format(
        flattened(geometry, point), flattened(point, point), METRES_PER_DEGREE)


def within_reach(point, metres=ORPHAN_METRES):
    """A box around the point that holds everything within `metres` of it."""
    degrees = metres / METRES_PER_DEGREE
    return 'ST_Expand({0}, {1} / {2}, {1})'.format(point, degrees, cos_lat(point))

#: The point that places a row, per model. Centres are written by the areas
#: phase, which a scoped run restricts too, so a freshly imported row may not
#: have one yet; its geometry stands in.
PLACED_BY = {
    'countrysubarea': 'coalesce(t.center, ST_PointOnSurface(t.border))',
    'place': 'coalesce(t.center, ST_PointOnSurface(t.border))',
    'placesubarea': 'coalesce(t.center, ST_PointOnSurface(t.border))',
    'street': 'coalesce(t.center, ST_PointOnSurface(t.lines))',
    'address': 't.center',
}

#: The country already written on a row, from element 1 or 2 -- a database
#: recalculated by the older walk may still hold a placeholder at 1.
ASSIGNED = "coalesce(nullif(t.country[1][2], ''), t.country[2][2])"

#: A row no recalculation has placed yet: one whose ASSIGNED is null, which
#: covers a NULL array, an empty one and the old ['',''] placeholder alike.
#: Written in terms of ASSIGNED rather than the array's shapes so the index on
#: that expression (migration 0042) answers it too: listing the fresh rows of
#: a country otherwise read the whole 12GB address table.
UNPLACED = '({} IS NULL)'.format(ASSIGNED)


def assigned(alias):
    """ASSIGNED for a table aliased other than t."""
    return ASSIGNED.replace('t.', alias + '.')


def unplaced(alias):
    """UNPLACED for a table aliased other than t."""
    return UNPLACED.replace('t.', alias + '.')


#: An address with no place written, from element 1 or 2 as ASSIGNED reads
#: the country. The clean step empties an address's place and keeps its
#: country (KEPT_ON_CLEAN), so on a second recalculation an address outside
#: every place is this and not UNPLACED until it is unplaced again.
PLACELESS = "(coalesce(nullif(t.place[1][2], ''), t.place[2][2]) IS NULL)"


def placeless(alias):
    """PLACELESS for a table aliased other than t."""
    return PLACELESS.replace('t.', alias + '.')


class RecalcScope:
    """
    The rows of one country, while a scoped recalculation runs.

    Class-level state, like the rest of the recalculation commands, because
    the walk is a chain of classmethods called through call_command; there is
    no instance to carry it. Unset, every clause below is empty and the walk is
    exactly the global one.
    """

    #: The Country row being recalculated, or None for a global run.
    country = None

    @classmethod
    def active(cls):
        return cls.country is not None

    @classmethod
    def sql_for_members(cls, model_name, table, country_id):
        """
        The three rules as one INSERT, reading the tiles build() made.

        The third rule asks the tile index for the nearest tile: if it is at
        distance zero the row lies inside some border and the rule is not for
        it. The few rows that are not are fenced off, and for each the tiles
        within reach are measured in metres: the nearest one's country is the
        one that claims it. The index's own nearest is in degrees, and at 65
        degrees north a border 3km east of a row is further, in degrees, than
        one 5km north.

        Its prefilter box is an uncorrelated subquery, so it is computed once.
        Written against a joined country row, ST_Expand(c.border) was
        evaluated per row -- Norway's 31MB border unpacked for every street.
        """
        placed_by = PLACED_BY[model_name]
        return """
            INSERT INTO "{scope}" (model, id)
            SELECT '{model}', t.id FROM "{table}" t, "locations_country" c
            WHERE c.id = {country_id}
              AND {assigned} = c.slug
            UNION
            SELECT '{model}', t.id FROM "{table}" t
            WHERE {unplaced}
              AND EXISTS (
                  SELECT 1 FROM "{tiles}" b
                  WHERE b.country_id = {country_id}
                    AND b.geom && {placed_by}
                    AND ST_Intersects(b.geom, {placed_by}))
            UNION
            SELECT '{model}', o.id
            FROM (
                SELECT t.id, {placed_by} AS at
                FROM "{table}" t
                CROSS JOIN LATERAL (
                    SELECT b.geom FROM "{tiles}" b
                    ORDER BY b.geom <-> {placed_by}
                    LIMIT 1
                ) n
                WHERE {unplaced}
                  AND {placed_by} && (
                      SELECT ST_Expand(e, {degrees} / cos(radians(
                                           least(greatest(abs(ST_YMin(e)), abs(ST_YMax(e))), 85))),
                                       {degrees})
                      FROM (SELECT ST_Envelope(border) AS e
                            FROM "locations_country" WHERE id = {country_id}) e)
                  AND NOT ST_Intersects(n.geom, {placed_by})
                OFFSET 0
            ) o
            CROSS JOIN LATERAL (
                SELECT b.country_id, {metres} AS far FROM "{tiles}" b
                WHERE b.geom && {reach}
                ORDER BY far
                LIMIT 1
            ) m
            WHERE m.country_id = {country_id}
              AND m.far <= {orphan}
            ON CONFLICT DO NOTHING;
        """.format(scope=TABLE, tiles=TILES, model=model_name, table=table,
                   country_id=int(country_id), assigned=ASSIGNED, unplaced=UNPLACED,
                   placed_by=placed_by, orphan=ORPHAN_METRES,
                   degrees=ORPHAN_METRES / METRES_PER_DEGREE,
                   metres=metres_between('b.geom', 'o.at'), reach=within_reach('o.at'))

    @classmethod
    def sql_for_tiles(cls):
        return [
            'DROP TABLE IF EXISTS "{}"'.format(TILES),
            'CREATE TEMPORARY TABLE "{tiles}" AS '
            'SELECT id AS country_id, ST_Subdivide(border, {n}) AS geom '
            'FROM "locations_country" WHERE border IS NOT NULL'.format(
                tiles=TILES, n=TILE_VERTICES),
            'CREATE INDEX ON "{}" USING gist (geom)'.format(TILES),
            'ANALYZE "{}"'.format(TILES),
        ]

    @classmethod
    def build(cls, country, models, report=None):
        """
        List the country's rows, and switch every clause on.

        UNLOGGED because it is derived and rebuilt at the start of every
        scoped run, so there is nothing to recover after a crash.
        """
        with connection.cursor() as cursor:
            cursor.execute('DROP TABLE IF EXISTS "{}"'.format(TABLE))
            cursor.execute(
                'CREATE UNLOGGED TABLE "{}" (model varchar(32) NOT NULL, id integer NOT NULL, '
                'PRIMARY KEY (model, id))'.format(TABLE))
            for statement in cls.sql_for_tiles():
                cursor.execute(statement)
            for model in models:
                name = model.__name__.lower()
                cursor.execute(cls.sql_for_members(name, model._meta.db_table, country.id))
                if report:
                    report('  {}: {} rows in {}'.format(model.__name__, cursor.rowcount, country.name))
            cursor.execute('DROP TABLE "{}"'.format(TILES))
        cls.claim_points_at_sea(country, models, report=report)
        with connection.cursor() as cursor:
            cursor.execute('ANALYZE "{}"'.format(TABLE))
        cls.country = country

    @classmethod
    def claim_points_at_sea(cls, country, models, report=None):
        """
        The fresh points at sea the country's land places, as a global run
        places them (get_sql_for_points_at_sea), so that its scoped run is
        the one that does.

        The third rule's nearest border can be another country's, one the
        clip left reaching over the water -- Bosnia's at Neum, for a Croatian
        hamlet drawn in the bay -- and the row was then in the scope of the
        country that cannot place it, and not in the one that does. The
        other country's scope still claims it, and its run leaves it alone.
        """
        from ..management.commands.locations_recalculate_denormalized_fields import (
            Command as Denorm,
        )
        at_sea = [model for model in models if model in Denorm.AT_SEA]
        if not at_sea or Denorm.find_points_at_sea(scoped=False) is None:
            return
        try:
            with connection.cursor() as cursor:
                for model in at_sea:
                    name = model.__name__.lower()
                    cursor.execute("""
                        INSERT INTO "{scope}" (model, id)
                        SELECT '{model}', t.id
                        FROM "{anchors}" a JOIN "{table}" t ON t.id = a.id
                        WHERE a.model = '{model}' AND {unplaced}
                          AND EXISTS (
                              SELECT 1 FROM "locations_country" k
                              WHERE k.id = {country_id}
                                AND k.border && a.point AND ST_Intersects(k.border, a.point))
                        ON CONFLICT DO NOTHING;
                    """.format(scope=TABLE, model=name, anchors=Denorm.SEA_ANCHORS,
                               table=model._meta.db_table, unplaced=UNPLACED,
                               country_id=int(country.id)))
                    if report:
                        report('  {}: {} more rows at sea in {}'.format(
                            model.__name__, cursor.rowcount, country.name))
        finally:
            Denorm.forget_points_at_sea()

    @classmethod
    def clear(cls):
        cls.country = None
        with connection.cursor() as cursor:
            cursor.execute('DROP TABLE IF EXISTS "{}"'.format(TABLE))

    @classmethod
    def sql(cls, model_name, alias):
        """
        ``AND <alias>.id IN (the scope)`` for raw SQL, or nothing when unscoped.

        The model name is written in literally rather than bound: these
        clauses go into statements that already carry bound parameters, and a
        %s here would shift them.
        """
        if not cls.active():
            return ''
        return ' AND {}.id IN (SELECT id FROM "{}" WHERE model = \'{}\')'.format(
            alias, TABLE, model_name)

    @classmethod
    def filter(cls, queryset):
        """The same restriction for an ORM queryset."""
        if not cls.active():
            return queryset
        model = queryset.model
        if model._meta.db_table == 'locations_country':
            return queryset.filter(pk=cls.country.pk)
        return queryset.filter(id__in=RawSQL(
            'SELECT id FROM "{}" WHERE model = %s'.format(TABLE),
            [model.__name__.lower()]))
