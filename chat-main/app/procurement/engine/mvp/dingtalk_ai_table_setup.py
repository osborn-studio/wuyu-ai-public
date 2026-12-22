from __future__ import annotations

"""根据现有钉钉 AI 表格生成同步配置（沿用既有表格与样式，不新建字段）。

用法（需先完成 dws auth login）：

    python dingtalk_ai_table_setup.py \
      --base-id "$BASE_ID" \
      --detail-table "$DETAIL_TABLE" --summary-table "$SUMMARY_TABLE" \
      --share-url https://example.invalid/table \
      --owner-user-id "$OWNER_USER_ID" \
      --output /app/data/config/dingtalk_receipt.json

脚本只读取表与字段结构，生成 JSON 配置；enabled 默认 false，需显式 --enable 才会开启写入。
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Iterable

from dingtalk_cli_ai_table import (
    DETAIL_FIELDS,
    SUMMARY_FIELDS,
    AiTableConfig,
    TableBinding,
    load_ai_table_config,
    run_dws,
)

CONFIG_TRANSPORT = "dws"


def _collect_pairs(payload: Any, id_keys: Iterable[str]) -> list[dict[str, Any]]:
    """从任意嵌套信封中收集同时含 id 与 name 的对象。"""
    found: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            identifier = next((node[key] for key in id_keys if isinstance(node.get(key), str) and node.get(key).strip()), None)
            name = node.get("name") or node.get("fieldName") or node.get("tableName")
            if identifier and isinstance(name, str) and name.strip():
                field_type = node.get("type")
                found.append({
                    "id": identifier.strip(),
                    "name": name.strip(),
                    "type": field_type if isinstance(field_type, str) and field_type.strip() else "text",
                })
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    return found


def list_tables(config: AiTableConfig, base_id: str) -> list[dict[str, Any]]:
    return _collect_pairs(run_dws(config, ["aitable", "+list-tables", "--base", base_id]), ("id", "tableId"))


def list_fields(config: AiTableConfig, base_id: str, table_id: str) -> list[dict[str, Any]]:
    return _collect_pairs(
        run_dws(config, ["aitable", "field", "get", "--base-id", base_id, "--table-id", table_id]),
        ("id", "fieldId"),
    )


def resolve_table_id(tables: list[dict[str, Any]], name: str) -> str:
    matches = [table for table in tables if table["name"] == name]
    if not matches:
        raise ValueError(f"AI 表格中未找到数据表: {name}（现有表：{', '.join(item['name'] for item in tables)}）")
    if len(matches) > 1:
        raise ValueError(f"AI 表格中存在多个同名数据表: {name}")
    return matches[0]["id"]


def build_binding(
    *,
    base_id: str,
    table_id: str,
    table_name: str,
    fields: list[dict[str, Any]],
    logical_names: Iterable[str],
    key_name: str,
) -> dict[str, Any]:
    by_name = {field["name"]: field for field in fields}
    key_field = by_name.get(key_name)
    if not key_field:
        raise ValueError(f"数据表 {table_name} 缺少唯一键字段: {key_name}")
    key_field_id = key_field["id"]
    mapping = {
        name: {"id": by_name[name]["id"], "type": by_name[name]["type"]}
        for name in logical_names
        if name in by_name
    }
    return {
        "baseId": base_id,
        "tableId": table_id,
        "tableName": table_name,
        "keyFieldId": key_field_id,
        "fields": mapping,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成钉钉 AI 表格同步配置")
    parser.add_argument("--base-id", required=True)
    parser.add_argument("--detail-table", default="回执明细")
    parser.add_argument("--summary-table", default="区域回执汇总")
    parser.add_argument("--share-url", default=None)
    parser.add_argument("--owner-user-id", action="append", default=[])
    parser.add_argument("--store-regions", type=Path, help="门店到区域的 JSON 映射")
    parser.add_argument("--key-field", default="sourceId", help="明细表唯一键字段名")
    parser.add_argument("--summary-key-field", default="批次")
    parser.add_argument("--executable", default="dws")
    parser.add_argument("--profile", default=None)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--enable", action="store_true", help="生成后立即启用写入（默认关闭）")
    args = parser.parse_args(argv)

    bootstrap = AiTableConfig(
        enabled=False,
        executable=args.executable,
        assume_yes=False,
        detail=TableBinding(base_id=args.base_id, table_id="pending", key_field_id="pending"),
        profile=args.profile,
    )
    try:
        tables = list_tables(bootstrap, args.base_id)
        detail_id = resolve_table_id(tables, args.detail_table)
        detail_fields = list_fields(bootstrap, args.base_id, detail_id)
        detail = build_binding(
            base_id=args.base_id,
            table_id=detail_id,
            table_name=args.detail_table,
            fields=detail_fields,
            logical_names=DETAIL_FIELDS,
            key_name=args.key_field,
        )
        detail["fields"]["sourceId"] = {"id": detail["keyFieldId"], "type": "text"}

        summary: dict[str, Any] | None = None
        if args.summary_table:
            summary_id = resolve_table_id(tables, args.summary_table)
            summary_fields = list_fields(bootstrap, args.base_id, summary_id)
            summary = build_binding(
                base_id=args.base_id,
                table_id=summary_id,
                table_name=args.summary_table,
                fields=summary_fields,
                logical_names=SUMMARY_FIELDS,
                key_name=args.summary_key_field,
            )

        store_regions: dict[str, str] = {}
        if args.store_regions:
            raw_regions = json.loads(args.store_regions.read_text(encoding="utf-8"))
            if not isinstance(raw_regions, dict):
                raise ValueError("门店区域映射必须是 JSON 对象")
            store_regions = {
                str(store).strip(): str(region).strip()
                for store, region in raw_regions.items()
                if str(store).strip() and str(region).strip()
            }

        config = {
            "transport": CONFIG_TRANSPORT,
            "enabled": bool(args.enable),
            "dwsExecutable": args.executable,
            "shareUrl": args.share_url,
            "assumeYes": True,
            "receiptOwnerUserIds": args.owner_user_id,
            "storeRegions": store_regions,
            "detail": detail,
            "summary": summary,
        }
        if args.profile:
            config["profile"] = args.profile

        missing = [name for name in DETAIL_FIELDS if name not in detail["fields"]]
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        args.output.chmod(0o600)
        print(json.dumps(
            {
                "output": str(args.output),
                "enabled": config["enabled"],
                "detailFieldsMapped": len(detail["fields"]),
                "detailFieldsMissing": missing,
                "summaryMapped": bool(summary),
            },
            ensure_ascii=False,
        ))
        if missing:
            print(f"提示：以上字段在当前明细表中不存在，将不会被写入：{', '.join(missing)}", file=sys.stderr)
        return 0
    except (FileNotFoundError, ValueError, RuntimeError) as error:
        print(json.dumps({"error": {"code": type(error).__name__, "message": str(error)}}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
