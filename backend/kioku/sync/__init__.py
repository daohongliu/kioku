"""Syncing a collection between Kioku's server and its devices.

The server speaks Anki's sync protocol (``hub``, ``media``, ``routes``), so
the Kioku desktop app, and Anki's own apps, can keep a full copy of the
collection, study offline, and exchange changes later. ``client`` is the
device side, used by the desktop app.
"""
