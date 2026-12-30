"""
The date of the data of each register a database's addresses were added
from, for the NOTICE of a pack made of it: a register under CC BY 4.0
(Finland's Ryhti) is credited with it.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('locations', '0048_address_registry_id'),
    ]

    operations = [
        migrations.CreateModel(
            name='RegistryEdition',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('code', models.CharField(max_length=16, unique=True)),
                ('data_date', models.DateField()),
                ('read', models.DateTimeField()),
                ('url', models.TextField(blank=True, default='')),
            ],
        ),
    ]
