# The station sequencer is a pytest plugin; loading it here makes
# `pytest eol_tests` run the end-of-line sequence with its options
# (--serial, --station, --limits, --db, --report-dir, ...).
from hilstation.pytest_plugin import *  # noqa: F401,F403
