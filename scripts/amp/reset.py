"""AMP job, run between demos: clear live submissions, regenerate the data and reload the warehouse."""

import os
import sys

sys.path.insert(0, os.getcwd())

from scripts.amp.setup import step

step("reset")
