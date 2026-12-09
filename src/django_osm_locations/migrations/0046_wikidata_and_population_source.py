"""
The Wikidata item OSM ties a division, place or district to, and where its
population came from.

A third of Belgium's municipalities and 234 of Britain's 564 towns of 20,000
have no population in OSM, on the border or on its point, and rank below
smaller neighbours that do. Wikidata has the figure; the item is how to ask
for it.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('locations', '0045_street_postal_names'),
    ]

    operations = [
        migrations.AddField(
            model_name='countrysubarea',
            name='population_source',
            field=models.CharField(blank=True, default='', max_length=16),
        ),
        migrations.AddField(
            model_name='countrysubarea',
            name='wikidata',
            field=models.CharField(blank=True, default='', max_length=32),
        ),
        migrations.AddField(
            model_name='place',
            name='population_source',
            field=models.CharField(blank=True, default='', max_length=16),
        ),
        migrations.AddField(
            model_name='place',
            name='wikidata',
            field=models.CharField(blank=True, default='', max_length=32),
        ),
        migrations.AddField(
            model_name='placesubarea',
            name='population_source',
            field=models.CharField(blank=True, default='', max_length=16),
        ),
        migrations.AddField(
            model_name='placesubarea',
            name='wikidata',
            field=models.CharField(blank=True, default='', max_length=32),
        ),
    ]
