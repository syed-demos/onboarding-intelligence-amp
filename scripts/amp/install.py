"""AMP job: install the Python packages and download the two face models."""

import os
import sys

sys.path.insert(0, os.getcwd())

from scripts.amp.setup import step

step("install")
