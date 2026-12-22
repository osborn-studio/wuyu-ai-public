"""Own keyword model requests in a process that the portal can terminate."""
from pathlib import Path
import sys

from .full_analysis import AnalysisService

if __name__ == '__main__':
    directory = Path(sys.argv[1]).resolve()
    service = AnalysisService(directory.parent, recover=False)
    service._suggest(directory.name)
