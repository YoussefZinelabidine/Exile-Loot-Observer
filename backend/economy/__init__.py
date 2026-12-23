"""poe.ninja economy importer (P4-B1): download, cache, store, and feed the daily file.

``python -m backend.economy --league <id>`` downloads (at most once per 60 minutes per league),
parses and stores the prices. The daily builder reads them back (``backend.economy.daily``).
"""
