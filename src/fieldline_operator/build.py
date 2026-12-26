"""Which code is this? The number of a release does not change with every edit, so the health check
also tells a fingerprint of the source files, taken when the process started."""

import hashlib
from pathlib import Path

from fieldline_operator import __version__

_ROOT = Path(__file__).parent


def fingerprint(root: Path = _ROOT) -> str:
    """Over the name and content of every source file and migration, in a fixed order."""
    total = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.suffix in (".py", ".sql")):
        content = hashlib.sha256(path.read_bytes()).hexdigest()
        total.update(f"{path.relative_to(root).as_posix()} {content}\n".encode())
    return total.hexdigest()[:12]


RUNNING = f"{__version__}+src.{fingerprint()}"
