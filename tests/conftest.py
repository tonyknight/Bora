"""Give the whole test run a temporary home folder.

Tests run `bora dev upgrade`, which refreshes installed skills. With the real
home folder, that overwrites the developer's own copies. Bora resolves skill
folders on import, so this must happen here, before any test imports it.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

_home = tempfile.mkdtemp(prefix="bora-tests-")
atexit.register(shutil.rmtree, _home, ignore_errors=True)
os.environ["HOME"] = _home
os.environ["USERPROFILE"] = _home
os.environ["XDG_CONFIG_HOME"] = os.path.join(_home, ".config")
