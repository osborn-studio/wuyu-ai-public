"""Only the fixed review tools are available to a job."""
import shutil
from common import Blocked, sources, read, digest


def skill_hash(folder):
    return digest({p.name: sources.file_hash(p) for p in sorted(folder.glob("*")) if p.is_file()})


class Context:
    def __init__(self, root, preflight=False):
        self.root = root
        self.task = read(root / "task.json")
        self.kind = self.task["profile"]
        self.preflight = preflight
        self.artifacts = {}
        self.skill_path = root / "skills" / self.kind

    def inspect_file(self):
        ext = ".xlsx" if self.kind == "reviews" else ".pdf"
        self.files = []
        for checksum in self.task["inputs"]:
            p = self.root / "inbound" / (checksum + ext)
            if sources.file_hash(p) != checksum:
                raise Blocked("原件校验失败。")
            self.files.append((checksum, p))
        (self.root / "data").mkdir(exist_ok=True)

    def load_skill(self):
        if skill_hash(self.skill_path) != self.task["skill_hash"]:
            raise Blocked("技能快照已变更，请重新提交。")
        self.skill = (self.skill_path / "SKILL.md").read_text(encoding="utf8")
        if not self.skill.strip():
            raise Blocked("未加载业务规则。")

    def publish(self):
        result = {}
        folder = self.root / "output"
        folder.mkdir(exist_ok=True)
        for label, (src, name) in self.artifacts.items():
            target = folder / name
            shutil.copyfile(src, target)
            result[label] = {
                "name": name,
                "size": target.stat().st_size,
                "sha256": sources.file_hash(target),
            }
        if not result:
            raise Blocked("缺少可交付的文件。")
        self.delivery = result
