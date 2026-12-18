"""LS local handbook indexing and evidence retrieval."""
from pathlib import Path


def default_library() -> Path:
    # %LOCALAPPDATA% may resolve to an app-private volume for a packaged launcher.
    return Path.home() / "LocalSearch" / "manual-library"
