"""Pytest entry: isolate the database before any project module is imported."""

import os
import tempfile

os.environ['DATABASE_URL'] = f"sqlite:///{tempfile.mkdtemp(prefix='canopy-test-')}/test.db"
os.environ['SEED_DEMO'] = 'false'
