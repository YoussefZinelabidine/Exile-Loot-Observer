"""Validation (P5-B1): label trade listings, score them with the snapshot of the day before,
tune thresholds on early days, test on later days, and write the result into the daily file.

``python -m backend.validation --league <id>``. See ``backend/validation/evaluate.py`` for the
rules and ``docs/decisions.md`` for the choices.
"""
