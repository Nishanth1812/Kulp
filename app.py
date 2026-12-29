"""Where Vercel finds the review page. On your own machine, use `kulp serve`."""

import sys
from pathlib import Path

# The host installs what the page needs, but perhaps not Kulp itself.
sys.path.insert(0, str(Path(__file__).parent / "src"))

from kulp.web.app import from_env  # noqa: E402

app = from_env()
