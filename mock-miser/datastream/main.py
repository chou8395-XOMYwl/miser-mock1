"""datastream — reads DMSII audit files and publishes CDC events as JSONL."""
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).parent.parent

# shared.dmsii.* imports (datastream needs no core code: record formats come from layout files)
sys.path.insert(0, str(_REPO_ROOT))

from datastream.app.service import DatastreamService

if __name__ == "__main__":
    try:
        DatastreamService().run()
    except KeyboardInterrupt:
        pass
