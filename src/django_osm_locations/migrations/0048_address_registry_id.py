"""
Which of a country's registers added an address, where OSM had none.

Poland's register (PRG) holds about 493,000 houses OSM has not mapped; they
are added with the register's id for them, and replaced as a whole on each
import.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('locations', '0047_postcodes'),
    ]

    operations = [
        migrations.AddField(
            model_name='address',
            name='registry_id',
            field=models.CharField(blank=True, db_index=True, default='', max_length=64),
        ),
    ]
