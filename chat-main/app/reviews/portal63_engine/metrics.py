import datetime
import duckdb
from common import read, write, MODEL, VERSION, Blocked
from app.reviews import analysis_worker as aw, llm_analysis as ll


def calculate_metrics(ctx):
    data = ctx.source
    t = read(ctx.root / "task.json")
    if set(ctx.checked) != {r["评价ID"] for r in data.reviews}:
        raise Blocked("尚未获得全量判断。")
    attribution, eligible = [], []
    records = []
    keywords = []
    for review in data.reviews:
        item = ctx.checked[review["评价ID"]]
        for op in item["topics"]:
            records.append(
                {
                    **review,
                    "句子序号": 1,
                    "大类": op["category"],
                    "主题": op["theme"],
                    "对象": op["theme"],
                    "极性": op["sentiment"],
                    "命中对象": op["evidence"],
                    "情感证据": op["evidence"],
                    "评价原句": op["evidence"],
                    "语义说明": "",
                    "置信状态": "大模型原文证据已校验",
                    "期间限定": False,
                    "规则来源": "大模型语义分析",
                }
            )
        decision = item.get("limited")
        if decision and decision["decision"] == "纳入":
            proof = decision["evidence"]
            eligible.append(review)
            hits = [s for s in ctx.config["terms"] if s in review["评价原文"]]
            attribution.append(
                {
                    **review,
                    "产品": ctx.config["product"],
                    "命中词": hits,
                    "归属判断": "纳入",
                    "产品原句": proof,
                    "原因": decision["reason"],
                }
            )
            records.append(
                {
                    **review,
                    "句子序号": 1,
                    "大类": "商品",
                    "主题": "期间限定-" + ctx.config["product"],
                    "对象": ctx.config["product"],
                    "极性": decision["sentiment"],
                    "命中对象": proof,
                    "情感证据": proof,
                    "评价原句": proof,
                    "语义说明": decision["reason"],
                    "置信状态": "大模型原文证据已校验",
                    "期间限定": True,
                    "规则来源": "负责人确认词与模型情感",
                }
            )
        for k in item["keywords"]:
            keywords.append(
                {**k, "brand": review["品牌"], "review_id": str(review["评价ID"])}
            )
    for row in records:
        key = (row["品牌"], row["大类"], row["主题"])
        if key in getattr(ctx, "mapping_topics", {}):
            row["大主题"], row["大主题顺序"] = ctx.mapping_topics[key]
    with duckdb.connect(str(ctx.root / "data/reviews.duckdb")) as db:
        db.execute(
            "create or replace table judgements(rid varchar primary key, opinions integer)"
        )
        db.executemany(
            "insert into judgements values (?,?)",
            [(k, len(x["topics"])) for k, x in ctx.checked.items()],
        )
        if db.execute(
            "select count(*) from reviews join judgements using(rid)"
        ).fetchone()[0] != len(data.reviews):
            raise Blocked("语义结果与原始记录不一致。")
    cfg = ctx.config
    result, stats, links = ll.build_analysis_result(
        data.reviews,
        cfg,
        records,
        keywords,
        attribution,
        eligible,
        len(ctx.checked),
        {
            "model": MODEL,
            "model_api_calls": t["calls"],
            "model_used": True,
            "skill_sha256": t["skill_hash"],
        },
    )
    if hasattr(ctx, "star_layout"):
        from review_agent.stores import monthly_stars
        from collections import Counter

        stars, count = monthly_stars(ctx, ctx.star_layout)
        name_col = data.headers.index("评价门店")
        brands = dict(
            Counter(
                ctx.mapping[aw.engine.normalise_name(str(row[name_col]).strip())][0]
                for row in ctx.star_rows
            )
        )
        result["meta"].update(
            star_template_version=ctx.star_layout["version"],
            star_template_sha256=ctx.star_layout["sha256"],
            star_roster_count=len(ctx.star_layout["stores"]),
            star_excluded_count=len(data.rows) - len(ctx.star_rows),
        )
    else:
        _, _, baseline = aw.engine.read_mapping_and_star(aw.ASSETS / "baseline.xlsx")
        stars, brands, count = aw.fixed_star_rows(
            data.headers, data.rows, data.month, ctx.mapping, baseline
        )
    unknown = sorted({v[2] for v in ctx.mapping.values() if v[1] == "未划分门店"})
    result["meta"].update(
        sync_at=datetime.datetime.now().astimezone().isoformat(),
        month=data.month,
        input_count=len(data.rows),
        **data.platform_report,
        all_brand_counts=brands,
        store_count=count,
        warnings=["未匹配区域的门店已保留。"] if unknown else [],
        unknown_region_stores=unknown,
        engine_version=VERSION,
        limited_mode="recomputed",
        limited_notice="",
        limited_status="calculated",
        limited_config=cfg,
        limited_stats=stats,
        sheets=aw.sheets_for(cfg),
        limited_sheet_name=aw.limited_sheet_name(cfg),
    )
    result["source"] = {
        "raw_headers": data.headers,
        "raw_rows": data.rows,
        "star_values": stars,
        "original_rows": {r["评价ID"]: r["原始行号"] for r in data.reviews},
    }
    result.update(mapping=ctx.mapping, limited_attribution=links)
    write(ctx.root / "analysis.json", result)
    write(ctx.root / "metrics.json", result["meta"])
