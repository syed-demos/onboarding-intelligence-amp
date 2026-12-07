"""AMP Application: start Onboarding Intelligence on CDSW_APP_PORT."""

import os
import sys

sys.path.insert(0, os.getcwd())

from scripts.amp.setup import start_application

start_application()
