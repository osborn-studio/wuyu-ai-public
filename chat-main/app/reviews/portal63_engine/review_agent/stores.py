"""Use the portal's monthly star roster without changing the shared star database."""

import json
import re
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import openpyxl
from app.reviews import analysis_worker as aw
from app.reviews.report_layout import apply
from app.reviews.workbook import canonical, is_active, validate_archive
from app.reviews.xlsx_writer import write as write_workbook
from common import Blocked, NODE, child_env, read, sources, write

REVIEWS = Path(__file__).resolve().parents[2]
PLANNER = REVIEWS / "analysis_engine/build_dianping_semantic_split_workbook.mjs"


def verified_counts(conn, storage, month, original, stores, template_sha):
    """Only attach a successful result for the same workbook, month and roster."""
    if not original or not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", month or ""):
        return None
    active = {s["id"] for s in stores if is_active(s, month)}

    def signature(items):
        return {
            s["id"]: (
                s["name"],
                s["brand"],
                s["region"],
                tuple(sorted(s.get("aliases", []))),
            )
            for s in items
            if is_active(s, month)
        }

    row = conn.execute(
        "SELECT token FROM jobs WHERE month=? AND input_hash=? AND status='succeeded' "
        "ORDER BY finished DESC LIMIT 1",
        (month, original),
    ).fetchone()
    if row and re.fullmatch(r"[a-zA-Z0-9_-]+", row[0]):
        for filename in ("star-model-result.json", "star-count-result.json"):
            path = storage / row[0] / filename
            if not path.is_file():
                continue
            saved = read(path)
            if (
                saved.get("month") == month
                and saved.get("input_sha256") == original
                and signature(saved["stores"]) == signature(stores)
            ):
                pairs = [
                    (r["store_id"], r["counts"]) for r in saved["result"]["star_counts"]
                ]
                if len(pairs) == len(active) and {i for i, _ in pairs} == active:
                    return pairs
    # A read-only import of the server's successful monthly counts is bound to
    # its exact published template. A newer template invalidates this reference.
    path = storage / "star-snapshots" / (month + ".json")
    if path.is_file():
        saved = read(path)
        if (
            saved.get("month") == month
            and saved.get("input_sha256") == original
            and saved.get("template_sha256") == template_sha
            and len(saved["counts"]) == len(active)
            and {i for i, _ in saved["counts"]} == active
        ):
            return saved["counts"]
    return None


def snapshot(storage, month=None, original=None):
    # The template version and the names must belong to the same transaction.
    db = (storage / "reviews.db").resolve()
    if not db.is_file():
        raise Blocked("请先在门店维护中确认门店和星级模板。")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("BEGIN")
        stores = [
            json.loads(row[0])
            for row in conn.execute("SELECT payload FROM stores ORDER BY id")
        ]
        meta = dict(
            conn.execute(
                "SELECT key,value FROM meta WHERE key IN ('template','awaiting_template','template_base')"
            )
        )
        saved = json.loads(meta.get("template", "{}"))
        version = meta.get("template_base") or saved.get("version")
        if "awaiting_template" in meta:
            raise Blocked("请先上传最新星级模板。")
        if version and not re.fullmatch(r"V[1-9]\d*", version):
            raise Blocked("请核对星级模板版本。")
        path = (
            storage / "templates" / (version + ".xlsx")
            if version
            else REVIEWS / "assets/star-template.xlsx"
        )
        validate_archive(path)
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = book["星级分析"]
            if sheet.max_row is None:
                sheet.reset_dimensions()
            # Only the layout columns are needed. Never copy historical counts.
            rows = [list(row) for row in sheet.iter_rows(max_col=3, values_only=True)]
        finally:
            book.close()
        if not stores or not any(row[2] == "五星" and row[1] for row in rows):
            raise Blocked("星级模板中没有可用的门店。")
        digest = sources.file_hash(path)
        return dict(
            stores=stores,
            values=rows,
            version=version or "default",
            sha256=digest,
            verified_counts=verified_counts(
                conn, storage, month, original, stores, digest
            ),
        )


def bind_stores(ctx):
    path = ctx.root / "star-layout.json"
    if not path.exists():
        if (ctx.root / "draft.json").exists() or (ctx.root / "confirmed.json").exists():
            raise Blocked("门店信息缺失，请用原文件重新分析。")
        inputs = getattr(ctx, "task", {}).get("inputs", [])
        original = inputs[0] if len(inputs) == 1 else None
        write(path, snapshot(ctx.root.parent.parent, ctx.source.month, original))
    frozen = read(path)
    known = {}
    for store in frozen["stores"]:
        for name in [store["name"], *store.get("aliases", [])]:
            prior = known.setdefault(canonical(name), store)
            if prior["id"] != store["id"]:
                raise Blocked("门店别名重复，请先核对门店信息。")
    data = ctx.source
    col = data.headers.index("评价门店")
    ctx.star_rows = []
    # The importer may know old names. Rebuild every entry from this job's roster.
    ctx.mapping = {}
    names = {}
    for row in data.rows:
        raw = str(row[col]).strip()
        key = canonical(raw)
        item = known.get(key)
        if item:
            resolved = (item["brand"], item["region"], item["name"])
            if is_active(item, data.month):
                ctx.star_rows.append(row)
        else:
            resolved = (
                aw.engine.brand_from_store(raw),
                "未划分门店",
                names.setdefault(key, raw),
            )
        ctx.mapping[aw.engine.normalise_name(raw)] = resolved
    for r in data.reviews:
        brand, region, name = ctx.mapping[aw.engine.normalise_name(r["原始评价门店"])]
        r.update(组织类型=brand, 品牌=brand, 区域=region, 门店=name)
    ctx.star_layout = frozen
    return sources.file_hash(path)


def monthly_stars(ctx, frozen):
    """Run the star calculator on this import without writing shared monthly history."""
    from datetime import date
    from tempfile import TemporaryDirectory
    from app.reviews.workbook import build_workbook

    data = ctx.source
    year, month = map(int, data.month.split("-"))
    with TemporaryDirectory(dir=ctx.root) as tmp:
        folder = Path(tmp)
        base, raw, output = (
            folder / name for name in ("layout.xlsx", "rows.xlsx", "stars.xlsx")
        )
        # One month only. This also supports re-analysing an earlier month without
        # inserting a new month into the official historical template.
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "星级分析"
        for row in frozen["values"]:
            sheet.append(row)
        sheet["D1"] = date(year, month, 1)
        sheet.merge_cells("F1:H1")
        sheet["F1"] = "其他：≥90.5%○；≥79.5%△；丙店铺：≥98.5%○；≥94.5%△"
        for col, title in enumerate(
            [f"{month}月", "合计评价", "占比", "好评/差评", "○ △ ☓"], 4
        ):
            sheet.cell(2, col, title)
        book.save(base)
        book.close()

        # Import has already filtered the platform and consolidated source sheets.
        # Keep identifiers as literal strings, even when they begin with '='.
        book = openpyxl.Workbook(write_only=True)
        sheet = book.create_sheet("表1")
        headers = ["评价时间", "评价ID", "评价门店", "评价详情", "星级分"]
        indexes = [data.headers.index(h) for h in headers]
        sheet.append(headers)
        for row in data.rows:
            cells = []
            for index in indexes:
                cell = openpyxl.cell.WriteOnlyCell(sheet, value=row[index])
                if isinstance(cell.value, str):
                    cell.data_type = "s"
                cells.append(cell)
            sheet.append(cells)
        book.save(raw)
        book.close()
        pairs = frozen.get("verified_counts")
        # The star calculator rejects any mismatch against the actual input.
        report = build_workbook(
            base,
            raw,
            output,
            data.month,
            frozen["stores"],
            model_counts=dict(pairs) if pairs is not None else None,
        )
        if report["matched_count"] != len(ctx.star_rows):
            raise Blocked("门店有效期和星级统计不一致，请核对门店信息。")
        book = openpyxl.load_workbook(output, read_only=True, data_only=True)
        try:
            values = [
                list(row)
                for row in book["星级分析"].iter_rows(max_col=8, values_only=True)
            ]
        finally:
            book.close()
        values[0][3] = f"{month}月"
        return values, report["store_count"]


def build_report(ctx):
    # Build the links after sorting, so their row numbers refer to this exact workbook.
    root = ctx.root
    source, plan = root / "analysis.json", root / "layout.json"
    raw = root / "delivery-unformatted.xlsx"
    with (root / "build.log").open("ab") as log:
        subprocess.run(
            [NODE, "--max-old-space-size=512", PLANNER, source, plan, "--plan"],
            env=child_env(),
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
            timeout=1200,
        )
    write_workbook(plan, source, raw)
    apply(raw, root / "delivery-staged.xlsx", strict_template=False)
