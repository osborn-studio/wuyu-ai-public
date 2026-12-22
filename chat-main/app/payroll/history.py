from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
from zipfile import BadZipFile, ZipFile
from .notices import compact_pending, attention_items, mpf_people
from .filesystem import remove_directory


RETENTION_SECONDS = 7 * 24 * 60 * 60
RUN_ID = re.compile(r"[0-9a-f]{32}")


def iso_time(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


class PayrollHistory:
    def __init__(self, root: Path):
        self.root = root

    def folders(self):
        if not self.root.is_dir():
            return []
        return [p for p in self.root.iterdir() if p.is_dir() and not p.is_symlink() and RUN_ID.fullmatch(p.name)]

    def cleanup(self):
        cutoff = time.time() - RETENTION_SECONDS
        for folder in self.folders():
            report = folder / "result.json"
            artifact = folder / "payroll.zip"
            timestamp = report if report.is_file() else artifact if artifact.is_file() else folder
            completed = timestamp.stat().st_mtime
            if report.is_file():
                try:
                    completed = datetime.fromisoformat(json.loads(report.read_text(encoding='utf-8'))['completedAt']).timestamp()
                except (ValueError, KeyError, TypeError):
                    pass
            if completed <= cutoff:
                remove_directory(folder)

    def save(self, run_id, report):
        completed = time.time()
        report.update({"runId": run_id, "completedAt": iso_time(completed),
                       "expiresAt": iso_time(completed + RETENTION_SECONDS),
                       "downloadUrl": f"/api/payroll/runs/{run_id}/download"})
        folder = self.root / run_id
        pending = folder / "result.tmp"
        pending.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        pending.chmod(0o600)
        pending.replace(folder / "result.json")
        (folder / "payroll.zip").chmod(0o600)

    def read(self, run_id):
        if not RUN_ID.fullmatch(run_id):
            return None
        folder = self.root / run_id
        if folder.is_symlink() or not (folder / "payroll.zip").is_file():
            return None
        path = folder / "result.json"
        if path.is_file():
            report = json.loads(path.read_text(encoding="utf-8"))
            completed = datetime.fromisoformat(report['completedAt']).timestamp()
            report['expiresAt'] = iso_time(completed + RETENTION_SECONDS)
        else:
            # Earlier versions retained only a ZIP. Its original date remains the expiry basis.
            path = folder / "payroll.zip"
            with ZipFile(path) as package:
                info = package.getinfo("核验报告.json")
                if info.file_size > 8 * 1024 * 1024:
                    raise ValueError("oversized payroll report")
                report = json.loads(package.read(info))
            completed = path.stat().st_mtime
            report.update({"runId": run_id, "completedAt": iso_time(completed),
                           "expiresAt": iso_time(completed + RETENTION_SECONDS),
                           "downloadUrl": f"/api/payroll/runs/{run_id}/download"})
        if datetime.fromisoformat(report["expiresAt"]).timestamp() <= time.time():
            return None
        if "pending" in report:
            pending=report["pending"]
            report["mpfNames"]=list(dict.fromkeys([*report.get("mpfNames", []), *mpf_people(pending)]))
            report["pending"]=compact_pending(pending)
            report["attentionItems"]=attention_items(report["pending"])
        return report

    def list(self):
        items = []
        for folder in self.folders():
            try:
                report = self.read(folder.name)
                if report:
                    items.append({key: report.get(key) for key in
                                  ("runId", "period", "people", "completedAt", "expiresAt")})
            except (ValueError, KeyError, BadZipFile):
                continue
        return sorted(items, key=lambda entry: entry["completedAt"], reverse=True)

    def clear(self):
        for folder in self.folders():
            remove_directory(folder)
