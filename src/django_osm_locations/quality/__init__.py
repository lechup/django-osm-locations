"""
Is a pack fit to publish? The checks a new pack is put through against the
pack it replaces, and the numbers each published pack leaves behind.

Two packs of a country are restored in turn and asked the same questions:

- ``locations_check_pack`` asks the loaded pack every endpoint and parameter
  of the API (``api_check``) and a person's searches (``search_check``). The
  first pack checked draws the sample, a city's districts, streets and
  addresses; the second is asked the same of its own data (``samples``).
- ``locations_dump_pack`` writes the loaded pack's places, place subareas and
  country subareas, small, for ``locations_check_geonames`` to look for every
  town of GeoNames in (``geonames``).
- ``locations_compare_packs`` judges the new pack against the old one
  (``judge``), and writes what it measured of each as ``quality.json``
  (``report``): the numbers a release carries and the history keeps.

These were scripts beside the run until 0.4.8, out of the repository; the
rules the judge holds a pack by are as they were then.
"""
