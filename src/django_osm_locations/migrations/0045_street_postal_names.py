"""
The settlements a street's addresses name.

America addresses by post office, and so does Sweden: a road in Cheektowaga
has houses addressed to Buffalo. The street stays in the place its border
puts it, and is found by the names its houses give as well.
"""
import django.contrib.postgres.fields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('locations', '0044_merged_into'),
    ]

    operations = [
        migrations.AddField(
            model_name='street',
            name='postal_names',
            field=django.contrib.postgres.fields.ArrayField(
                base_field=models.CharField(max_length=255), blank=True, default=list, size=None),
        ),
    ]
