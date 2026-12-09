"""Unit tests require the disposable source-only runner."""

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_EXPECTED = os.environ.get("LIULI_TEST_ROOT")
if (
    not _EXPECTED
    or Path(_EXPECTED).resolve() != _ROOT
    or not (_ROOT / ".liuli-test-sandbox").is_file()
    or (_ROOT / ".env").exists()
):
    raise RuntimeError(
        "Refusing tests outside a disposable checkout. "
        "Use: python tests/run.py [unittest arguments]"
    )