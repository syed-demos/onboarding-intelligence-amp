"""AMP job: create the database and the four Iceberg tables, load the data and verify it."""

import os
import sys

sys.path.insert(0, os.getcwd())

from scripts.amp.setup import step

step("load-warehouse")
