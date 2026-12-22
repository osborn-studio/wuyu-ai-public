from __future__ import annotations

import subprocess
from pathlib import Path

from automation import SourceFiles


SKILL_ROOT = Path(__file__).resolve().parent.parent
WHOLE_DAY_SCRIPT = SKILL_ROOT / "whole_day_reconcile.py"
ITEM_DETAIL_SCRIPT = SKILL_ROOT / "reconcile_item_detail.py"


def build_pipeline_commands(
    source_files: SourceFiles,
    result_path: Path,
    python_executable: Path,
) -> list[list[str]]:
    result_path = Path(result_path)
    return [
        [
            str(python_executable),
            str(WHOLE_DAY_SCRIPT),
            "--delivery-detail",
            str(source_files.supplier_file),
            "--payable-detail",
            str(source_files.system_file),
            "--output",
            str(result_path),
        ],
        [
            str(python_executable),
            str(ITEM_DETAIL_SCRIPT),
            "--workbook",
            str(result_path),
            "--system",
            str(source_files.supplier_file),
            "--supplier",
            str(source_files.system_file),
        ],
    ]


def run_pipeline(
    source_files: SourceFiles,
    result_path: Path,
    python_executable: Path,
    *,
    timeout_seconds: int = 900,
) -> None:
    result_path = Path(result_path)
    result_path.parent.mkdir(parents=True, exist_ok=True)
    for command in build_pipeline_commands(source_files, result_path, python_executable):
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"对账脚本执行失败: {Path(command[1]).name}: {completed.stderr[-1000:]}")
    if not result_path.is_file():
        raise RuntimeError("对账脚本未生成结果工作簿")
