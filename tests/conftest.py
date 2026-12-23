"""Both test files in one pytest process (python -m pytest tests).

tests/test_api.py replaces soc.keys and soc.content with two sample chapters when it is imported, and pytest imports
it first, so test_soc.py's checks on the 23 real chapters would read the samples. This file is imported before either,
keeps the real loaders, and gives them back to every test in test_soc.py for the length of that test. A test that
swaps them itself (test_soc does, twice) is undone the same way. Run alone, each file behaves as before.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The tests write and delete accounts. Set DATABASE_URL to run them on Postgres, but only ever one on this computer:
#   DATABASE_URL=postgresql://postgres@127.0.0.1:5432/scratch python -m pytest tests/test_soc.py   (a new, empty database per file)
_url = os.environ.get("DATABASE_URL", "")
assert not _url or "@127.0.0.1" in _url or "@localhost" in _url, "DATABASE_URL is not on this computer: the tests refuse to run"

from app import soc  # noqa: E402  (stdlib only, so nothing reads the environment before test_api.py sets it)

REAL = soc.keys, soc.content


@pytest.fixture(autouse=True)
def _real_content_in_test_soc(request):
    was = soc.keys, soc.content
    if request.module.__name__ == "test_soc":
        soc.keys, soc.content = REAL
    yield
    soc.keys, soc.content = was
