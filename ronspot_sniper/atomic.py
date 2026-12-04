"""Writing a JSON file so a crash or a concurrent reader never sees half of it."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def write_json_private(path: Path, data: Any, *, indent: int | None = None) -> None:
    handle, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "w") as stream:
            json.dump(data, stream, indent=indent)
        Path(tmp).replace(path)
        path.chmod(0o600)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
