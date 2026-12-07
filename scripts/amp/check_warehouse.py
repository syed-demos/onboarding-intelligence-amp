"""AMP job: connect to the Impala virtual warehouse and test Iceberg create, insert, update and delete."""

import os
import sys

sys.path.insert(0, os.getcwd())

from scripts.amp.setup import step

step("check-warehouse")
