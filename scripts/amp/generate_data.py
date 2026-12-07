"""AMP job: generate the synthetic data, then check OCR and face matching on it."""

import os
import sys

sys.path.insert(0, os.getcwd())

from scripts.amp.setup import step

step("data")
