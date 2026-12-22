"""Model-directed review analysis in one portal workspace, with resumable page commits."""

import json
import time
from collections import Counter

from common import Blocked, digest, read, write, sources
from tools import excel
from app.reviews import limited, analysis_worker as aw
from app.reviews.presentation import parent_theme
from metrics import calculate_metrics
from .protocol import RULE, page_policy, parse_page, rows_for, split_pages
from .transport import invoke
from .stores import build_report

LABELS = {
    "read_skill": "读取分析规则",
    "read_excel": "读取未完成的点评",
    "save_results": "校验并保存本页判断",
    "build_excel": "统计结果并生成 14 张表",
    "verify_and_publish": "核对明细、汇总和下载文件",
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class ReviewAgent:
    def __init__(self, ctx, status):
        self.ctx = ctx
        self.root = ctx.root
        self.status = status
        self.reviews = ctx.source.reviews
        self.total = len(self.reviews)
        self.ctx.checked = {}
        self.ctx.selected = limited.confirmed_matches(self.reviews, ctx.config)
        if not ctx.selected:
            raise Blocked("确认词没有命中本月的有效点评。")
        self.page = []
        self.batch_size, self.char_limit = page_policy(read(self.root / "task.json"))
        self.page_limit = self.batch_size
        self.planned = sum(
            1 for _ in split_pages(self.reviews, {}, self.batch_size, self.char_limit)
        )
        self.started = time.monotonic()
        self.previous = read(self.root / "status.json").get("elapsed", 0)
        self.calls = read(self.root / "task.json")["calls"]
        self.pages = 0
        self.rejected = 0
        self.loaded = False
        self.opened = False
        self.built = False
        self.published = False
        self.stage = "准备分析"
        self.restore()

    def restore(self):
        # Replay the accepted codes against the original text, never another job's answers.
        ctx = self.ctx
        for path in sorted((self.root / "pages").glob("*.json")):
            checkpoint = read(path)
            checksum = checkpoint.pop("checksum")
            if checksum != digest([ctx.fingerprint, checkpoint]):
                raise Blocked("已保存页面与原件、规则或限定词不符，请新建任务。")
            self.apply(checkpoint)
        self.show("已核对原件和保存进度")

    def apply(self, checkpoint):
        pending = checkpoint["indices"]
        if (
            not pending
            or len(set(pending)) != len(pending)
            or any(
                not 0 <= i < self.total or self.reviews[i]["评价ID"] in self.ctx.checked
                for i in pending
            )
        ):
            raise Blocked("保存的页面存在重复或越界编号。")
        accepted, failed = parse_page(self.ctx, pending, checkpoint["arguments"])
        if digest(accepted) != checkpoint["results"] or failed != checkpoint["failed"]:
            raise Blocked("已保存的点评未通过重新核对。")
        self.ctx.checked.update(accepted)
        self.rejected += sum(failed.values())
        self.pages += 1

    def state(self):
        saved = len(self.ctx.checked)
        return dict(
            saved=saved, remaining=self.total - saved, workbook_built=self.built
        )

    def show(self, message, **data):
        self.status(
            "running",
            message,
            engine="agent",
            page_limit=self.batch_size,
            planned_pages=self.planned,
            stage=self.stage,
            elapsed=round(self.previous + time.monotonic() - self.started, 1),
            calls=self.calls,
            processed=len(self.ctx.checked),
            total=self.total,
            matched=len(self.ctx.selected),
            pages=self.pages,
            rejected=self.rejected,
            current_size=len(self.page),
            **data,
        )

    def progress(self, step, attempt):
        self.calls = step
        self.stage = "逐条分析" if self.page else "选择下一步工具"
        label = (
            f"正在分析本页 {len(self.page)} 条点评"
            if self.page
            else "模型正在选择下一步工具"
        )
        if attempt:
            label += f"（重试 {attempt}/2）"
        self.show(label)

    def heartbeat(self, chars):
        self.show(f"已接收 {chars:,} 个字符，等待完整结果后逐条校验。")

    def read_page(self):
        # Keep the original indices in this process. The model sees page-local IDs only.
        if not self.page:
            self.page = next(
                split_pages(
                    self.reviews, self.ctx.checked, self.page_limit, self.char_limit
                ),
                [],
            )
        self.opened = True
        return dict(
            **self.state(),
            rows=rows_for(self.ctx, self.page),
            notice=f"本页{len(self.page)}条，按页内序号提交。",
        )

    def save(self, args, receipt):
        if not self.page:
            return {"error": "先读取未完成的点评。"}
        ctx = self.ctx
        accepted, failed = parse_page(ctx, self.page, args)
        if set(accepted) & set(ctx.checked):
            raise Blocked("重复提交的评价不能再次计入。")
        count = len(accepted)
        rejected = sum(failed.values())
        receipt.update(
            expected=len(self.page),
            submitted=len(args["rows"]),
            accepted=count,
            rejected=failed,
        )
        checkpoint = dict(
            indices=self.page, arguments=args, failed=failed, results=digest(accepted)
        )
        # One atomic file per call. A crash either commits the whole page or none of it.
        write(
            self.root / "pages" / f"{receipt['step']:06}.json",
            {**checkpoint, "checksum": digest([ctx.fingerprint, checkpoint])},
        )
        ctx.checked.update(accepted)
        self.pages += 1
        self.rejected += rejected
        if not count:
            self.page_limit = min(self.page_limit, 60)
        elif not rejected:
            self.page_limit = self.batch_size
        self.page = []
        return dict(
            **self.state(),
            saved_now=count,
            needs_retry=rejected,
            errors=failed,
            note="未通过的行会重回下一页。剩余为0则制表，否则先读下一页。",
        )

    def build(self):
        ctx = self.ctx
        if not self.opened or self.page or self.state()["remaining"]:
            return {"error": "必须先读原件并提交所有有效编号。", **self.state()}
        if self.built:
            return self.state()
        ctx.mapping_topics = {
            (r["品牌"], op["category"], op["theme"]): (parent_theme(op["theme"]), 0)
            for r in self.reviews
            for op in ctx.checked[r["评价ID"]]["topics"]
        }
        calculate_metrics(ctx)
        stats = read(self.root / "metrics.json")["limited_stats"]
        if (
            stats["included_count"] != len(ctx.selected)
            or stats["pending_count"]
            or stats.get("skipped")
        ):
            raise Blocked("限定产品数量与原件命中数不一致。")
        self.labels = dict(
            Counter(
                ctx.checked[self.reviews[i]["评价ID"]]["limited"]["sentiment"]
                for i in ctx.selected
            )
        )
        self.labels = {k: self.labels.get(k, 0) for k in ("好评", "中立", "差评")}
        totals = read(self.root / "analysis.json")["limited_overall"]
        if sum(self.labels.values()) != len(ctx.selected) or any(
            sum(r[k] for r in totals) != n for k, n in self.labels.items()
        ):
            raise Blocked("限定情感汇总与明细不符。")
        build_report(ctx)
        self.built = True
        return self.state()

    def verify(self):
        if not self.built:
            return {"error": "请先制表。", **self.state()}
        ctx = self.ctx
        excel.verify_result(ctx)
        if len(aw.sheets_for(ctx.config)) != 14:
            raise Blocked("工作表数量不符。")
        ctx.publish()
        for item in ctx.delivery.values():
            if sources.file_hash(self.root / "output" / item["name"]) != item["sha256"]:
                raise Blocked("下载文件完整性核验失败。")
        self.published = True
        return dict(verified=14, rows=len(ctx.checked))

    def handle(self, tool, args, receipt):
        if tool == "read_skill":
            self.ctx.load_skill()
            self.loaded = True
            return self.rules()
        if not self.loaded:
            return {"error": "请先读取 Skill。"}
        if tool == "read_excel":
            return self.read_page()
        if tool == "save_results":
            return self.save(args, receipt)
        if tool == "build_excel":
            return self.build()
        if tool == "verify_and_publish":
            return self.verify()
        raise Blocked("工具名称无效。")

    def rules(self):
        cfg = {
            k: self.ctx.config[k]
            for k in (
                "product",
                "brand",
                "terms",
                "month",
                "selection_mode",
                "confirmed",
            )
        }
        return dict(skill=self.ctx.skill, confirmed=cfg, wire=RULE, **self.state())

    def run(self):
        ctx = self.ctx
        initial = [
            dict(
                role="user",
                content=f"请操作本地工作区内唯一的{ctx.config['month']}点评原件，按已确认规则完成{self.total}条全部点评多观点分析，核验并交付14表。主动调用工具完成，不要只说明步骤。先读取Skill和原件，即使已全部保存也要读取一次原件。每页逐条判断并保存，根据剩余数继续，未完成不可制表。",
            )
        ]
        history = initial.copy()
        stalled = 0
        # Only a newly accepted ID resets the guard. Long reviews may require
        # more pages than a record-only estimate, so never cap at that estimate.
        while True:
            receipt, call, args = invoke(history, ctx, self.progress, self.heartbeat)
            name = call["name"]
            self.stage = LABELS[name]
            self.show(self.stage)
            t = time.monotonic()
            reply = self.handle(name, args, receipt)
            receipt.update(
                local_seconds=round(time.monotonic() - t, 2),
                total_saved=len(ctx.checked),
            )
            if name == "read_excel":
                receipt["count"] = len(self.page)
            if "error" in reply:
                receipt["failure"] = reply["error"]
            write(self.root / "receipts" / f"{receipt['step']:06}.json", receipt)
            self.show(self.stage + "完成" if "error" not in reply else reply["error"])
            if self.published:
                self.status(
                    "done",
                    "已核验 14 张工作表，请下载并复核。",
                    stage="完成",
                    elapsed=round(self.previous + time.monotonic() - self.started, 1),
                    files=ctx.delivery,
                    labels=self.labels,
                    sheets=14,
                )
                return
            stalled = 0 if receipt.get("accepted", 0) else stalled + 1
            if stalled >= 7:
                raise Blocked(
                    "多次调用未取得新结果，已暂停。继续时仅处理未通过的记录。"
                )
            if name == "save_results" and "error" not in reply:
                # Bound context growth: the local workspace, not an API conversation ID, owns progress.
                summary = dict(**self.rules(), last=reply)
                history = initial + [
                    dict(
                        role="user",
                        content="工作区已读规则。请按剩余量继续自主选择工具。当前进度和适用规则："
                        + encode(summary),
                    )
                ]
            else:
                history.extend(
                    [
                        call,
                        dict(
                            type="function_call_output",
                            call_id=call["call_id"],
                            output=encode(reply),
                        ),
                    ]
                )
