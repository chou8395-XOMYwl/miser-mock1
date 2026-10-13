import sys
from pathlib import Path

# Add repo root to sys.path so tests can import from shared/
sys.path.insert(0, str(Path(__file__).parent.parent))
