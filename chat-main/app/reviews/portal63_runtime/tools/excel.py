"""Read all source rows, reconcile counts and validate the workbook before publishing."""
import duckdb
import polars as pl

from common import sources, read, write, update, Blocked
from app.reviews import analysis_worker as aw
from app.reviews.workbook import ReviewInputError


def read_excel(ctx):
    try:
        data = sources.import_sources(ctx.files, ctx.task["month"])
        ctx.source = data
        write(ctx.root / "source-ledger.json", data.ledger)
        update(ctx.root, counts=data.counts, total=len(data.reviews))
        if data.counts["anomaly"]:
            issues = [
                f"第 {r.get('row', '?')} 行 · {r.get('reason', '来源异常')}"
                for r in data.ledger
                if r["outcome"] == "anomaly"
            ]
            update(ctx.root, issues=issues[:30])
            raise Blocked("原件有 ID 冲突或异常，请修正后重新上传。")
        aw.validate_rows(data.headers, data.rows, data.month)
        if not data.reviews:
            raise Blocked("没有符合月份、平台和正文要求的点评。")
    except (ValueError, ReviewInputError) as e:
        raise Blocked(str(e)[:180]) from None
    # The worker binds the live star roster directly after this import.
    for r in data.rows:
        for name in ("评价ID", "门店美团ID"):
            if name in data.headers:
                i = data.headers.index(name)
                if r[i] is not None:
                    r[i] = str(r[i])
    # Preserve physical source IDs as strings, including leading zeros.
    frame = pl.DataFrame(
        {
            "rid": [str(r[data.headers.index("评价ID")]) for r in data.rows],
            "store": [str(r[data.headers.index("评价门店")]) for r in data.rows],
            "stars": [float(r[data.headers.index("星级分")]) for r in data.rows],
            "body": [str(r[data.headers.index("评价详情")] or "") for r in data.rows],
        }
    )
    frame.write_parquet(ctx.root / "data/reviews.parquet")


def query_data(ctx):
    with duckdb.connect(str(ctx.root / "data/reviews.duckdb")) as db:
        db.execute(
            "create or replace table reviews as select * from read_parquet(?)",
            [str(ctx.root / "data/reviews.parquet")],
        )
        n, ids, stores, five = db.execute(
            "select count(*),count(distinct rid),count(distinct store),count(*) filter(where stars=5) from reviews"
        ).fetchone()
        if ids != n or n != ctx.source.counts["imported"]:
            raise Blocked("全量对账未通过。")
        db.execute(
            "create or replace view store_stats as select store,count(*) as n,avg(stars) as avg_stars from reviews group by store"
        )
    update(ctx.root, f"{n} 条导入 · {stores} 家门店 · {five} 条五星", stores=stores, five=five)


def verify_result(ctx):
    aw.validate_result(ctx.root, staged=True)
    metrics = read(ctx.root / "metrics.json")
    if metrics["semantic_review_count"] != len(ctx.checked) or metrics["validated_sheet_count"] != 14:
        raise Blocked("工作簿页签或 ID 校验失败。")
    ctx.artifacts = {"report": (ctx.root / "delivery-staged.xlsx", ctx.task["month"] + "-点评总表.xlsx")}
    update(ctx.root, "原文、ID、评分、统计与 14 张表已核验", sheets=14)
