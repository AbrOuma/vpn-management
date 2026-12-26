import os
import secrets
from pathlib import Path


def stored_key(folder, name):
    """Read a key from a file, or create it on the first start. None without a folder."""
    if not folder:
        return None
    path = Path(folder) / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Fails when another process created the file a moment ago
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as file:
                file.write(secrets.token_urlsafe(48))
        except FileExistsError:
            pass
    return path.read_text().strip() or None
