"""One fresh subprocess per job. Bind all worker imports to its frozen model."""
import json
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    runtime, root, phase = sys.argv[1:]
    worker = Path(__file__).with_name("portal63_engine") / "worker.py"
    sys.path[:0] = [str(worker.parent), runtime]
    import common

    job = Path(root) / "task.json"
    if job.exists():
        model = json.loads(job.read_text(encoding="utf8"))["model"]
        if not isinstance(model, str) or not model.startswith("gpt-"):
            raise ValueError("Invalid task model")
        common.MODEL = model
    runpy.run_path(str(worker), run_name="__main__")
