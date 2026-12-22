import fs from "node:fs/promises";
import path from "node:path";
const planMode = process.argv.includes("--plan");
const { SpreadsheetFile, Workbook } = await import(planMode ? "./workbook_plan.mjs" : "@oai/artifact-tool");

const [jsonPath, outputPath, previewDir] = process.argv.slice(2).filter(value => value !== "--plan");
if (!jsonPath || !outputPath) {
  throw new Error("usage: node build_dianping_semantic_split_workbook.mjs <analysis.json> <output.xlsx> [preview-dir]");
}

const data = JSON.parse(await fs.readFile(jsonPath, "utf8"));
const wholeTableSummary = data.meta.analysis_mode === "whole_table_summary";
const wb = Workbook.create();

const COLORS = {
  title: "#44546A", header: "#D9E1F2", section: "#E2F0D9", note: "#F2F2F2",
  text: "#222222", border: "#D9D9D9", link: "#0563C1",
};
const CATEGORY_ORDER = { 商品: 0, 环境: 1, 服务: 2 };
const compareTextStable = (left, right) => {
  const a = String(left ?? "");
  const b = String(right ?? "");
  return a < b ? -1 : a > b ? 1 : 0;
};
const periodLabel = data.meta.period_end ? String(data.meta.period_end).slice(0, 7) : "本期";
const syncLabel = data.meta.sync_at || "未提供统一同步时间";
// Match groups() and regional_row_layout() on the star export. Maintenance
// appends five-row blocks to the source template, even for an existing region.
const regions=new Map();
let region='未划分门店';
for(const [label,name,level] of (data.source.star_values||[]).slice(2)){
  if(label && label!=='平均')region=String(label);
  if(level!=='五星' || !name || label==='平均')continue;
  const brand=String(name).startsWith('甲店')?'示例甲店':String(name).startsWith('乙店')?'乙店':'丙店铺';
  const key=JSON.stringify([brand,region]);
  if(!regions.has(key))regions.set(key,[]);
  regions.get(key).push(String(name));
}
const templateStoreOrder=new Map();
for(const names of regions.values()){
  for(const name of names)if(!templateStoreOrder.has(name))templateStoreOrder.set(name,templateStoreOrder.size);
}
// Unlisted reviews stay visible, after the maintained roster in source order.
for(const [, , name] of Object.values(data.mapping||{})){
  if(name && !templateStoreOrder.has(name))templateStoreOrder.set(name,templateStoreOrder.size);
}
const compareTemplateStore=(a,b)=>(templateStoreOrder.get(String(a.门店))??1e9)-(templateStoreOrder.get(String(b.门店))??1e9);

function colName(index) {
  let output = "";
  for (let n = index + 1; n > 0; n = Math.floor((n - 1) / 26)) output = String.fromCharCode(65 + ((n - 1) % 26)) + output;
  return output;
}

function rangeFor(startRow, startCol, rowCount, colCount) {
  return `${colName(startCol)}${startRow}:${colName(startCol + colCount - 1)}${startRow + rowCount - 1}`;
}

function writeRows(sheet, startRow, startCol, rows, batchSize = 400) {
  if (!rows.length) return;
  for (let index = 0; index < rows.length; index += batchSize) {
    const batch = rows.slice(index, index + batchSize);
    sheet.getRange(rangeFor(startRow + index, startCol, batch.length, batch[0].length)).values = batch;
  }
}

function styleTitle(sheet, text, cols, note) {
  const end = colName(cols - 1);
  sheet.mergeCells(`A1:${end}1`);
  sheet.getRange("A1").values = [[text]];
  sheet.getRange(`A1:${end}1`).format = {
    fill: COLORS.title, font: { bold: true, color: "#FFFFFF", size: 14 },
    horizontalAlignment: "left", verticalAlignment: "center",
  };
  sheet.getRange(`A1:${end}1`).format.rowHeight = 27;
  sheet.mergeCells(`A2:${end}2`);
  sheet.getRange("A2").values = [[note]];
  sheet.getRange(`A2:${end}2`).format = {
    fill: COLORS.note, font: { color: "#555555", size: 10 }, wrapText: true, verticalAlignment: "center",
  };
  sheet.getRange(`A2:${end}2`).format.rowHeight = 28;
}

function styleHeader(range) {
  range.format = {
    fill: COLORS.header, font: { bold: true, color: COLORS.text }, horizontalAlignment: "center",
    verticalAlignment: "center", wrapText: true,
    borders: { bottom: { style: "thin", color: "#A6A6A6" } },
  };
  range.format.rowHeight = 25;
}

function styleData(range) {
  range.format = {
    font: { color: COLORS.text }, verticalAlignment: "top", wrapText: true,
    borders: { insideHorizontal: { style: "thin", color: COLORS.border } },
  };
}

function textHeight(value, width) {
  const lines = String(value ?? "").split("\n").reduce((count, line) => count + Math.max(1, Math.ceil([...line].reduce((n,c) => n + (c.charCodeAt(0) > 255 ? 2 : 1), 0) / width)), 0);
  return Math.min(409, Math.max(18, lines * 14 + 6));
}

function addTable(sheet, address, name) {
  try {
    const table = sheet.tables.add(address, true, name);
    table.style = "TableStyleLight9";
    table.showFilterButton = true;
  } catch {
    // The formatted ranges remain usable if table creation is unavailable.
  }
}

function setLinkFormula(sheet, cell, targetSheet, targetRow, label = "查看差评") {
  sheet.getRange(cell).formulas = [[`=HYPERLINK("#'${targetSheet}'!A${targetRow}","${label}")`]];
  sheet.getRange(cell).format.font = { color: COLORS.link };
}

function sortSummary(rows) {
  return [...rows].sort((a, b) =>
    (CATEGORY_ORDER[a.大类] ?? 99) - (CATEGORY_ORDER[b.大类] ?? 99)
    || Number(b.差评) - Number(a.差评)
    || Number(b.评价数) - Number(a.评价数)
    || String(a.主题).localeCompare(String(b.主题), "zh-CN")
  );
}

function negativeRows(brand) {
  return data.negative_details.filter((row) => row.品牌 === brand).sort((a, b) =>
    (CATEGORY_ORDER[a.大类] ?? 99) - (CATEGORY_ORDER[b.大类] ?? 99)
    || String(a.主题).localeCompare(String(b.主题), "zh-CN")
    || compareTemplateStore(a,b)
    || String(a.评价时间).localeCompare(String(b.评价时间))
    || String(a.评价ID).localeCompare(String(b.评价ID))
  );
}

const detailRowsByBrand = new Map([["示例甲店", negativeRows("示例甲店")], ["乙店", negativeRows("乙店")]]);

function firstRowMap(rows, keyFn) {
  const result = new Map();
  rows.forEach((row, index) => {
    const key = keyFn(row);
    if (!result.has(key)) result.set(key, index + 5);
  });
  return result;
}

const brandLinkMaps = new Map();
const storeLinkMaps = new Map();
for (const [brand, rows] of detailRowsByBrand) {
  brandLinkMaps.set(brand, firstRowMap(rows, (row) => `${row.大类}\u0001${row.主题}`));
  storeLinkMaps.set(brand, firstRowMap(rows, (row) => `${row.门店}\u0001${row.大类}\u0001${row.主题}`));
}

function buildStarSheet() {
  const sheet = wb.worksheets.add("星级分析");
  sheet.showGridLines = false;
  const rows = data.source.star_values || [];
  const hasStarData = rows.some((row) => Array.isArray(row) && row.some((value) => value !== null && value !== undefined && String(value).trim() !== ""));
  if (!hasStarData) throw new Error("星级分析数据为空：正式交付必须通过 --mapping 提供现有星级分析");
  writeRows(sheet, 1, 0, rows);
  if (rows.length) {
    sheet.mergeCells("F1:H1");
    sheet.getRange("A1:H2").format = { fill: COLORS.header, font: { bold: true, color: COLORS.text, size: 11 }, wrapText: true, verticalAlignment: "center" };
    sheet.getRange(`A1:H${rows.length}`).format.verticalAlignment = "center";
    if (rows.length >= 3) sheet.getRange(`F3:G${rows.length}`).format.numberFormat = "0.0%";
  }
  sheet.getRange("A:H").format.columnWidth = 17;
  sheet.getRange("A:A").format.columnWidth = 26;
  sheet.getRange("B:B").format.columnWidth = 54;
  sheet.getRange("A1:H1").format.rowHeight = 58;
  sheet.getRange("A2:H2").format.rowHeight = 24;
  sheet.freezePanes.freezeRows(2);
}

function buildRawSheet() {
  const sheet = wb.worksheets.add("表1");
  sheet.showGridLines = false;
  const allHeaders = data.source.raw_headers || [];
  const allRows = data.source.raw_rows || [];
  const keepHeaders = ["评价时间", "评价ID", "省份", "城市", "评价门店", "门店美团ID", "平台", "评价详情", "星级分", "口味分", "环境分", "服务分", "评价来源", "菜品标签", "服务标签", "环境标签"];
  const indexes = keepHeaders.map((header) => allHeaders.indexOf(header)).filter((index) => index >= 0);
  const headers = indexes.map((index) => allHeaders[index]);
  const rows = allRows.map((row) => indexes.map((index) => row[index]));
  writeRows(sheet, 1, 0, [headers]);
  writeRows(sheet, 2, 0, rows);
  styleHeader(sheet.getRange(`A1:${colName(headers.length - 1)}1`));
  sheet.getRange(`A2:${colName(headers.length - 1)}${rows.length + 1}`).format.verticalAlignment = "top";
  sheet.getRange(`A:${colName(headers.length - 1)}`).format.columnWidth = 14;
  sheet.getRange("A:A").format.columnWidth = 20;
  sheet.getRange("B:B").format.columnWidth = 26;
  sheet.getRange("B:B").format.numberFormat = "@";
  sheet.getRange("E:E").format.columnWidth = 30;
  sheet.getRange("F:F").format.columnWidth = 26;
  sheet.getRange("F:F").format.numberFormat = "@";
  sheet.getRange("H:H").format.columnWidth = 72;
  sheet.getRange("H:H").format.wrapText = true;
  for (const header of ["评价ID", "门店美团ID"]) {
    const index = headers.indexOf(header);
    if (index >= 0) sheet.getRange(`${colName(index)}2:${colName(index)}${rows.length + 1}`).setNumberFormat("@");
  }
  const textColumn = headers.indexOf("评价详情");
  if (textColumn >= 0) {
    sheet.getRange(`${colName(textColumn)}:${colName(textColumn)}`).format.columnWidth = 80;
    sheet.getRange(`${colName(textColumn)}:${colName(textColumn)}`).format.wrapText = true;
    rows.forEach((row, index) => { sheet.getRange(`A${index+2}:${colName(headers.length-1)}${index+2}`).format.rowHeight = textHeight(row[textColumn], 72); });
  }
  sheet.freezePanes.freezeRows(1);
  addTable(sheet, `A1:${colName(headers.length - 1)}${rows.length + 1}`, "RawReviewTableV5");
}

function buildAnalysisSheet(brand, sheetName, detailSheet) {
  const sheet = wb.worksheets.add(sheetName);
  sheet.showGridLines = false;
  styleTitle(sheet, `${brand}｜${periodLabel}评价分析`, 10, `大类、主题和情感由模型依据本次评价原文归纳；星级单独统计，统计单位为去重评价。数据同步：${syncLabel}`);
  const star = data.meta.brand_star[brand] || {};
  const classified = data.meta.classified_review_counts[brand] || 0;
  const negatives = detailRowsByBrand.get(brand).length;
  sheet.getRange("A4:F4").values = [["有效评价", "星级好评", "星级差评", "已分类评价", "文本差评主题", "数据日期"]];
  styleHeader(sheet.getRange("A4:F4"));
  sheet.getRange("A5:F5").values = [[star.有效评价 || 0, star.好评 || 0, star.差评 || 0, classified, negatives, `${data.meta.period_start} 至 ${data.meta.period_end}`]];
  styleData(sheet.getRange("A5:F5"));
  const rows = sortSummary(data.brand_summary.filter((row) => row.品牌 === brand));
  const headers = ["大类", "主题", "好评评价数", "中立评价数", "差评评价数", "主题评价数", "差评占比", "典型好评", "典型差评", "查看差评"];
  sheet.getRange("A7:J7").values = [headers];
  styleHeader(sheet.getRange("A7:J7"));
  const output = rows.map((row) => [row.大类, row.主题, row.好评, row.中立, row.差评, row.评价数, row.差评占比, row.典型好评, row.典型差评, ""]);
  writeRows(sheet, 8, 0, output);
  const links = brandLinkMaps.get(brand);
  rows.forEach((row, index) => {
    if (Number(row.差评) <= 0) return;
    const target = links.get(`${row.大类}\u0001${row.主题}`);
    if (!target) throw new Error(`${sheetName} missing detail link: ${row.大类}/${row.主题}`);
    setLinkFormula(sheet, `J${index + 8}`, detailSheet, target);
  });
  if (output.length) {
    styleData(sheet.getRange(`A8:J${output.length + 7}`));
    sheet.getRange(`G8:G${output.length + 7}`).format.numberFormat = "0.0%";
    addTable(sheet, `A7:J${output.length + 7}`, `${brand === "示例甲店" ? "Meat" : "Tian"}AnalysisV5`);
  }
  sheet.getRange("A:B").format.columnWidth = 21;
  sheet.getRange("C:G").format.columnWidth = 13;
  sheet.getRange("H:I").format.columnWidth = 48;
  sheet.getRange("J:J").format.columnWidth = 14;
  sheet.freezePanes.freezeRows(7);
}

function buildTopicSheet(brand, sheetName, detailSheet) {
  const sheet = wb.worksheets.add(sheetName);
  sheet.showGridLines = false;
  styleTitle(sheet, `${brand}｜门店主题汇总`, 10, "按门店查看本次评价归纳的大类与主题。链接严格按门店 + 大类 + 主题定位，不使用跨对象兜底。 ");
  sheet.getRange("A4:J4").values = [["门店", "大类", "主题", "好评", "中立", "差评", "评价数", "差评占比", "典型差评", "查看差评"]];
  styleHeader(sheet.getRange("A4:J4"));
  const rows = data.store_summary.filter((row) => row.品牌 === brand).sort((a, b) =>
    compareTemplateStore(a,b)
    || (CATEGORY_ORDER[a.大类] ?? 99) - (CATEGORY_ORDER[b.大类] ?? 99)
    || Number(b.差评) - Number(a.差评)
    || String(a.主题).localeCompare(String(b.主题), "zh-CN")
  );
  const output = rows.map((row) => [row.门店, row.大类, row.主题, row.好评, row.中立, row.差评, row.评价数, row.差评占比, row.典型差评, ""]);
  writeRows(sheet, 5, 0, output);
  const links = storeLinkMaps.get(brand);
  rows.forEach((row, index) => {
    if (Number(row.差评) <= 0) return;
    const key = `${row.门店}\u0001${row.大类}\u0001${row.主题}`;
    const target = links.get(key);
    if (!target) throw new Error(`${sheetName} missing detail link: ${key}`);
    setLinkFormula(sheet, `J${index + 5}`, detailSheet, target);
  });
  if (output.length) {
    styleData(sheet.getRange(`A5:J${output.length + 4}`));
    sheet.getRange(`H5:H${output.length + 4}`).format.numberFormat = "0.0%";
    addTable(sheet, `A4:J${output.length + 4}`, `${brand === "示例甲店" ? "Meat" : "Tian"}TopicsV5`);
  }
  sheet.getRange("A:A").format.columnWidth = 28;
  sheet.getRange("B:C").format.columnWidth = 21;
  sheet.getRange("D:H").format.columnWidth = 12;
  sheet.getRange("I:I").format.columnWidth = 56;
  sheet.getRange("J:J").format.columnWidth = 14;
  sheet.freezePanes.freezeRows(4);
}

function buildProblemStoreSheet(brand, sheetName, detailSheet, tableName) {
  const sheet = wb.worksheets.add(sheetName);
  sheet.showGridLines = false;
  styleTitle(sheet, `${brand}｜问题主题门店分布｜${periodLabel}`, 11, `同一大类和主题下，门店按星级分析表的区域及门店顺序排列。数据同步：${syncLabel}`);
  const headers = ["品牌", "大类", "主题", "门店", "好评", "中立", "差评", "评价数", "差评占比", "典型差评", "查看差评"];
  sheet.getRange("A4:K4").values = [headers];
  styleHeader(sheet.getRange("A4:K4"));
  const rows = [...(data.store_summary || [])].filter((row) => row.品牌 === brand).sort((a, b) =>
    (CATEGORY_ORDER[a.大类] ?? 99) - (CATEGORY_ORDER[b.大类] ?? 99)
    || compareTextStable(a.主题, b.主题)
    || compareTemplateStore(a,b)
  );
  const output = rows.map((row) => [row.品牌, row.大类, row.主题, row.门店, row.好评, row.中立, row.差评, row.评价数, row.差评占比, row.典型差评, ""]);
  writeRows(sheet, 5, 0, output);
  rows.forEach((row, index) => {
    if (Number(row.差评) <= 0) return;
    const details = detailRowsByBrand.get(brand) || [];
    const target = firstRowMap(details, (item) => `${item.门店}\u0001${item.大类}\u0001${item.主题}`).get(`${row.门店}\u0001${row.大类}\u0001${row.主题}`);
    if (!target) throw new Error(`${sheetName} missing detail link: ${brand}/${row.门店}/${row.大类}/${row.主题}`);
    setLinkFormula(sheet, `K${index + 5}`, detailSheet, target);
  });
  if (output.length) {
    styleData(sheet.getRange(`A5:K${output.length + 4}`));
    sheet.getRange(`I5:I${output.length + 4}`).format.numberFormat = "0.0%";
    addTable(sheet, `A4:K${output.length + 4}`, tableName);
  }
  sheet.getRange("A:A").format.columnWidth = 16;
  sheet.getRange("B:C").format.columnWidth = 21;
  sheet.getRange("D:D").format.columnWidth = 28;
  sheet.getRange("E:I").format.columnWidth = 12;
  sheet.getRange("J:J").format.columnWidth = 56;
  sheet.getRange("K:K").format.columnWidth = 14;
  sheet.freezePanes.freezeRows(4);
}

function buildBrandKeywordSheet(brand, sheetName, tableName) {
  const sheet = wb.worksheets.add(sheetName);
  sheet.showGridLines = false;
  styleTitle(sheet, `${brand}品牌关键词｜${periodLabel}`, 7, `好评/差评 Top20 由大模型结合原文语境提取；占比为提及评价数/本品牌文本评价总数，系统标签不参与。数据同步：${syncLabel}`);
  const headers = ["品牌", "情感", "排名", "关键词", "出现评价数", "占比", "代表评价"];
  sheet.getRange("A4:G4").values = [headers];
  styleHeader(sheet.getRange("A4:G4"));
  const rows = (data.brand_keywords || []).filter((row) => row.品牌 === brand);
  const output = rows.map((row) => [row.品牌, row.情感, row.排名, row.关键词, row.出现评价数, row.占比, row.代表评价]);
  writeRows(sheet, 5, 0, output);
  if (output.length) {
    styleData(sheet.getRange(`A5:G${output.length + 4}`));
    sheet.getRange(`F5:F${output.length + 4}`).format.numberFormat = "0.0%";
    addTable(sheet, `A4:G${output.length + 4}`, tableName);
  }
  sheet.getRange("A:A").format.columnWidth = 16;
  sheet.getRange("B:B").format.columnWidth = 12;
  sheet.getRange("C:C").format.columnWidth = 10;
  sheet.getRange("D:D").format.columnWidth = 24;
  sheet.getRange("E:F").format.columnWidth = 14;
  sheet.getRange("G:G").format.columnWidth = 72;
  sheet.freezePanes.freezeRows(4);
}

function buildLimitedSheet() {
  const cfg = data.meta.limited_config;
  const brand = cfg?.brand || "示例甲店";
  const sheetName = data.meta.limited_sheet_name || (brand === "示例甲店" ? "甲店期间限定" : brand + "期间限定");
  const sheet = wb.worksheets.add(sheetName);
  sheet.showGridLines = false;
  const embeddedDetails = !detailRowsByBrand.has(brand);
  const detailSheet = embeddedDetails ? sheetName : brand === "示例甲店" ? "甲店差评明细" : "乙店差评明细";
  const overall = data.limited_overall || [];
  const rows = (data.limited_store || []).sort((a, b) => compareTemplateStore(a,b) || String(a.主题).localeCompare(String(b.主题), "zh-CN"));
  const detailHeader = overall.length + 7 + rows.length + 4;
  const details = embeddedDetails ? negativeRows(brand).filter(row => row.期间限定) : [];
  const brandLinks = new Map(brandLinkMaps.get(brand) || []);
  const storeLinks = new Map(storeLinkMaps.get(brand) || []);
  details.forEach((row,index) => {
    const key = `${row.大类}\u0001${row.主题}`;
    if (!brandLinks.has(key)) brandLinks.set(key, detailHeader + 1 + index);
    storeLinks.set(`${row.门店}\u0001${key}`, detailHeader + 1 + index);
  });
  const selection = cfg?.selection_mode === "confirmed_keywords"
    ? "按负责人确认词命中去重纳入，产品情感由模型结合原文判断"
    : "按完整语境判断产品归属";
  styleTitle(sheet, `${brand}｜期间限定产品评价`, 10, cfg && !cfg.skip ? `确认词：${cfg.terms.join("、")}；${selection}；分析范围 ${cfg.start_date} 至 ${cfg.end_date}（不代表上市日期）。` : "本月无期间限定产品统计。");
  if (!overall.length) {
    sheet.mergeCells("A3:J3");
    sheet.getRange("A3").values = [[data.meta.limited_stats?.pending_count ? `暂无确认归属的产品评价，${data.meta.limited_stats.pending_count} 条归属待判，请查看归属明细。` : "本月无相关产品评价。"]];
    sheet.getRange("A3:J3").format = {font:{color:"#9A5B18"},wrapText:true,rowHeight:28};
  }
  sheet.getRange("A4:I4").values = [["限定产品", "好评", "中立", "差评", "评价数", "差评占比", "典型好评", "典型差评", "查看差评"]];
  const stats = data.meta.limited_stats;
  if (overall.length && stats) {
    sheet.mergeCells("A3:J3");
    sheet.getRange("A3").values = [[`相关消费评价星级（非产品单独评分）：${stats.valid_score_count} 条，平均 ${stats.average_star == null ? "无数据" : stats.average_star.toFixed(2)}；五星至一星 ${stats.star_buckets.join(" / ")}；归属待判 ${stats.pending_count} 条。`]];
    sheet.getRange("A3:J3").format = {wrapText:true,rowHeight:28};
  }
  styleHeader(sheet.getRange("A4:I4"));
  const overallOutput = overall.map((row) => [row.主题, row.好评, row.中立, row.差评, row.评价数, row.差评占比, row.典型好评, row.典型差评, ""]);
  writeRows(sheet, 5, 0, overallOutput);
  overall.forEach((row, index) => {
    if (Number(row.差评) <= 0) return;
    const target = brandLinks.get(`商品\u0001${row.主题}`);
    if (!target) throw new Error(`${sheetName} missing overall link: ${row.主题}`);
    setLinkFormula(sheet, `I${index + 5}`, detailSheet, target);
  });
  if (overallOutput.length) {
    styleData(sheet.getRange(`A5:I${overallOutput.length + 4}`));
    sheet.getRange(`F5:F${overallOutput.length + 4}`).format.numberFormat = "0.0%";
  }
  const start = overallOutput.length + 7;
  sheet.mergeCells(`A${start}:J${start}`);
  sheet.getRange(`A${start}`).values = [["门店明细"]];
  sheet.getRange(`A${start}:J${start}`).format = { fill: COLORS.section, font: { bold: true, color: COLORS.text } };
  sheet.getRange(`A${start + 1}:J${start + 1}`).values = [["门店", "限定产品", "好评", "中立", "差评", "评价数", "差评占比", "典型好评", "典型差评", "查看差评"]];
  styleHeader(sheet.getRange(`A${start + 1}:J${start + 1}`));
  const output = rows.map((row) => [row.门店, row.主题, row.好评, row.中立, row.差评, row.评价数, row.差评占比, row.典型好评, row.典型差评, ""]);
  writeRows(sheet, start + 2, 0, output);
  rows.forEach((row, index) => {
    if (Number(row.差评) <= 0) return;
    const key = `${row.门店}\u0001商品\u0001${row.主题}`;
    const target = storeLinks.get(key);
    if (!target) throw new Error(`${sheetName} missing store link: ${key}`);
    setLinkFormula(sheet, `J${start + 2 + index}`, detailSheet, target);
  });
  if (output.length) {
    styleData(sheet.getRange(`A${start + 2}:J${start + 1 + output.length}`));
    sheet.getRange(`G${start + 2}:G${start + 1 + output.length}`).format.numberFormat = "0.0%";
    addTable(sheet, `A${start + 1}:J${start + 1 + output.length}`, "MeatLimitedStoresV5");
  }
  if (embeddedDetails && details.length) {
    sheet.mergeCells(`A${detailHeader-1}:J${detailHeader-1}`);
    sheet.getRange(`A${detailHeader-1}`).values = [["限定产品差评原文（完整原始评价保留在表1）"]];
    sheet.getRange(`A${detailHeader}:J${detailHeader}`).values = [["门店","评价时间","评分","主题","评价ID","原始行号","完整评价原文","","查看原文",""]];
    sheet.mergeCells(`G${detailHeader}:H${detailHeader}`);
    styleHeader(sheet.getRange(`A${detailHeader}:J${detailHeader}`));
    const detailValues=details.map(row=>[row.门店,row.评价时间,row.评分,row.主题,String(row.评价ID),row.原始行号,row.评价原文,"","",""]);
    writeRows(sheet,detailHeader+1,0,detailValues);
    styleData(sheet.getRange(`A${detailHeader+1}:J${detailHeader+details.length}`));
    const idIndex=data.source.raw_headers.indexOf("评价ID");
    const rawRows=new Map(data.source.raw_rows.map((row,index)=>[String(row[idIndex]),index+2]));
    details.forEach((row,index)=>{
      const number=detailHeader+1+index;
      sheet.mergeCells(`G${number}:H${number}`);
      sheet.getRange(`A${number}:J${number}`).format.rowHeight=textHeight(row.评价原文,62);
      setLinkFormula(sheet,`I${number}`,"表1",rawRows.get(String(row.评价ID)),"查看原文");
    });
    sheet.getRange(`E${detailHeader+1}:E${detailHeader+details.length}`).setNumberFormat("@");
  }
  sheet.getRange("A:B").format.columnWidth = 30;
  sheet.getRange("C:G").format.columnWidth = 12;
  sheet.getRange("H:I").format.columnWidth = 50;
  sheet.getRange("J:J").format.columnWidth = 14;
  sheet.freezePanes.freezeRows(4);
}

function buildNegativeDetail(brand, sheetName) {
  const sheet = wb.worksheets.add(sheetName);
  sheet.showGridLines = false;
  styleTitle(sheet, `${brand}｜差评明细`, 11,
    "每行是一条去重后的评价 × 主题差评。原始评价保持原文，情感证据会在原始评价内容中以红色粗体显示。 ");
  sheet.getRange("A4:K4").values = [["门店", "评价时间", "评分", "大类", "主题", "评价原句", "情感证据", "原始评价内容", "评价ID", "原始行号", "查看原文"]];
  styleHeader(sheet.getRange("A4:K4"));
  const rows = detailRowsByBrand.get(brand);
  const output = rows.map((row) => [row.门店, row.评价时间, row.评分, row.大类, row.主题, row.评价原句, row.情感证据, row.评价原文, row.评价ID, row.原始行号, ""]);
  writeRows(sheet, 5, 0, output);
  const idIndex = data.source.raw_headers.indexOf("评价ID");
  const rawRowById = new Map(data.source.raw_rows.map((row, index) => [String(row[idIndex]), index + 2]));
  rows.forEach((row, index) => setLinkFormula(sheet, `K${index + 5}`, "表1", rawRowById.get(String(row.评价ID)), "查看原文"));
  if (output.length) {
    styleData(sheet.getRange(`A5:K${output.length + 4}`));
    output.forEach((row,index) => { sheet.getRange(`A${index+5}:K${index+5}`).format.rowHeight = Math.max(textHeight(row[7], 66), textHeight(row[5], 43), 36); });
    addTable(sheet, `A4:K${output.length + 4}`, `${brand === "示例甲店" ? "Meat" : "Tian"}NegativeV5`);
  }
  sheet.getRange("A:A").format.columnWidth = 28;
  sheet.getRange("B:B").format.columnWidth = 20;
  sheet.getRange("C:E").format.columnWidth = 15;
  sheet.getRange("F:F").format.columnWidth = 48;
  sheet.getRange("G:G").format.columnWidth = 24;
  sheet.getRange("H:H").format.columnWidth = 72;
  sheet.getRange("I:J").format.columnWidth = 16;
  if (output.length) sheet.getRange(`I5:I${output.length+4}`).setNumberFormat("@");
  sheet.getRange("K:K").format.columnWidth = 14;
  sheet.freezePanes.freezeRows(4);
}

function buildLimitedRaw(){
  const config=data.meta.limited_config||{},brand=config.brand||'示例甲店';
  const sheet=wb.worksheets.add((data.meta.limited_sheet_name||'甲店期间限定')+'总计');
  sheet.showGridLines=false;
  styleTitle(sheet,`${brand}｜期间限定总计（全量评论）`,6,'按本月确认词检索、评价ID去重；仅列原文，按星级模板门店顺序排列。');
  sheet.getRange('A4:F4').values=[['区域','门店','评论原文','命中关键词','评价ID','原始行号']];styleHeader(sheet.getRange('A4:F4'));
  const heads=data.source.raw_headers,index=Object.fromEntries(heads.map((h,i)=>[h,i])),seen=new Set(),rows=[];
  const terms=data.retrieval_terms||config.terms||[];
  const norm=v=>String(v||'').replaceAll('（','(').replaceAll('）',')').replace(/[·・•]/g,'.').replace(/\s+/g,'').toLowerCase();
  const mapped=new Map(Object.entries(data.mapping||{}).map(([k,v])=>[norm(k),v]));
  if(!config.skip)for(const [offset,row] of data.source.raw_rows.entries()){
    const id=String(row[index['评价ID']]),original=String(row[index['评价详情']]||''),rawStore=String(row[index['评价门店']]||'');
    const info=mapped.get(norm(rawStore));
    if(!info||info[0]!==brand||seen.has(id))continue;
    const date=String(row[index['评价时间']]||'').slice(0,10);
    if(config.start_date && date<config.start_date || config.end_date && date>config.end_date)continue;
    const hits=terms.filter(t=>original.includes(t));if(!hits.length)continue;
    seen.add(id);rows.push({门店:info[2],value:[info[1],info[2],original,hits.join('、'),id,data.source.original_rows?.[id]??offset+2]});
  }
  rows.sort(compareTemplateStore);writeRows(sheet,5,0,rows.map(v=>v.value));
  if(rows.length){styleData(sheet.getRange(`A5:F${rows.length+4}`));addTable(sheet,`A4:F${rows.length+4}`,'LimitedFullComments');}
  sheet.getRange('A:A').format.columnWidth=22;sheet.getRange('B:B').format.columnWidth=32;
  sheet.getRange('C:C').format.columnWidth=100;sheet.getRange('D:F').format.columnWidth=24;
  sheet.getRange('E:E').setNumberFormat('@');sheet.freezePanes.freezeRows(4);
}

buildStarSheet();
buildRawSheet();
buildAnalysisSheet("示例甲店", "甲店评价分析", "甲店差评明细");
buildTopicSheet("示例甲店", "甲店主题汇总", "甲店差评明细");
buildLimitedSheet();
buildLimitedRaw();
buildNegativeDetail("示例甲店", "甲店差评明细");
buildProblemStoreSheet("示例甲店", "甲店问题主题门店", "甲店差评明细", "MeatProblemStoresV1");
buildBrandKeywordSheet("示例甲店", "甲店品牌关键词", "MeatBrandKeywordsV1");
buildAnalysisSheet("乙店", "乙店评价分析", "乙店差评明细");
buildTopicSheet("乙店", "乙店主题汇总", "乙店差评明细");
buildNegativeDetail("乙店", "乙店差评明细");
buildProblemStoreSheet("乙店", "乙店问题主题门店", "乙店差评明细", "TianProblemStoresV1");
buildBrandKeywordSheet("乙店", "乙店品牌关键词", "TianBrandKeywordsV1");

const errorScan = await wb.inspect({
  kind: "match", searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A",
  options: { useRegex: true, maxResults: 200 }, summary: "final formula error scan",
});
console.log(errorScan.ndjson);

if (previewDir) {
  await fs.mkdir(previewDir, { recursive: true });
  const previews = [
    ["星级分析", "A1:H18"], ["表1", "A1:L12"], ["甲店评价分析", "A1:J24"],
    ["甲店主题汇总", "A1:J20"], [data.meta.limited_sheet_name || "甲店期间限定", "A1:J24"], ["甲店差评明细", "A1:K12"],
    ["甲店问题主题门店", "A1:K24"], ["甲店品牌关键词", "A1:G44"],
    ["乙店评价分析", "A1:J22"], ["乙店主题汇总", "A1:J20"], ["乙店差评明细", "A1:K12"],
    ["乙店问题主题门店", "A1:K24"], ["乙店品牌关键词", "A1:G44"],
  ];
  for (const [sheetName, range] of previews) {
    const image = await wb.render({ sheetName, range, scale: 1.2, format: "png" });
    await fs.writeFile(path.join(previewDir, `${sheetName}.png`), new Uint8Array(await image.arrayBuffer()));
  }
}

await fs.mkdir(path.dirname(outputPath), { recursive: true });
const exported = await SpreadsheetFile.exportXlsx(wb);
await exported.save(outputPath);
console.log(JSON.stringify({ outputPath, sheets: wb.worksheets.items.map((sheet) => sheet.name) }, null, 2));
