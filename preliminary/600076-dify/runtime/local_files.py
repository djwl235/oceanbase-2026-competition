"""Commit complete local files while preserving the previous version on failure."""
from pathlib import Path
import os
import tempfile


def atomic_write_text(path: Path, text: str, *, overwrite: bool = True) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                dir=path.parent, prefix="." + path.name + ".", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temporary, path)
            temporary = None
        elif os.name == "nt":
            # Windows rename is atomic and refuses an existing destination.
            os.rename(temporary, path)
            temporary = None
        else:
            # Linking a complete same-directory temporary file is an atomic
            # create-only operation: a concurrent initializer cannot replace it.
            os.link(temporary, path)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
