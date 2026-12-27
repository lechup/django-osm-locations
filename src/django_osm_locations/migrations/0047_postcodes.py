"""
The postcodes of a street's, a place's and a district's addresses.

A postcode typed alone found nothing: only an address carries one, and the
query was searched for in names. With these the street, the town and the
district of a postcode are found as well as its houses.
"""
import django.contrib.postgres.fields
from django.db import migrations, models


def postcodes():
    return django.contrib.postgres.fields.ArrayField(
        base_field=models.CharField(max_length=32), blank=True, default=list, size=None)


class Migration(migrations.Migration):

    dependencies = [
        ('locations', '0046_wikidata_and_population_source'),
    ]

    operations = [
        migrations.AddField(model_name='place', name='postcodes', field=postcodes()),
        migrations.AddField(model_name='placesubarea', name='postcodes', field=postcodes()),
        migrations.AddField(model_name='street', name='postcodes', field=postcodes()),
    ]
