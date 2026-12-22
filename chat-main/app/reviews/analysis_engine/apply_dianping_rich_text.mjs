import fs from "node:fs/promises";
import JSZip from "jszip";

const [xlsxPath, jsonPath, outputPath] = process.argv.slice(2);
if (!xlsxPath || !jsonPath || !outputPath) throw new Error("usage: node apply_dianping_rich_text.mjs <xlsx> <analysis.json> <output.xlsx>");

const data = JSON.parse(await fs.readFile(jsonPath, "utf8"));
const zip = await JSZip.loadAsync(await fs.readFile(xlsxPath));
const CATEGORY_ORDER = { 商品: 0, 环境: 1, 服务: 2 };

const xmlEscape = (value) => String(value ?? "")
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;").replaceAll("'", "&apos;");
const xmlDecode = (value) => String(value ?? "")
  .replaceAll("&quot;", '"').replaceAll("&apos;", "'").replaceAll("&gt;", ">")
  .replaceAll("&lt;", "<").replaceAll("&amp;", "&");

function richRuns(text, terms) {
  const source = String(text || "");
  const usable = [...new Set((terms || []).filter((term) => term && source.includes(term)))].sort((a, b) => b.length - a.length);
  if (!usable.length) return `<x:is><x:r><x:t xml:space="preserve">${xmlEscape(source)}</x:t></x:r></x:is>`;
  const regex = new RegExp(usable.map((term) => term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|"), "g");
  const runs = [];
  let cursor = 0;
  for (const match of source.matchAll(regex)) {
    const start = match.index ?? 0;
    if (start > cursor) runs.push(`<x:r><x:t xml:space="preserve">${xmlEscape(source.slice(cursor, start))}</x:t></x:r>`);
    runs.push(`<x:r><x:rPr><x:b/><x:color rgb="FFFF0000"/></x:rPr><x:t xml:space="preserve">${xmlEscape(match[0])}</x:t></x:r>`);
    cursor = start + match[0].length;
  }
  if (cursor < source.length) runs.push(`<x:r><x:t xml:space="preserve">${xmlEscape(source.slice(cursor))}</x:t></x:r>`);
  return `<x:is>${runs.join("")}</x:is>`;
}

function patchRichText(xml, rows, column = "H") {
  rows.forEach((row, index) => {
    const rowNumber = index + 5;
    const cellRe = new RegExp(`<x:c\\s+r="${column}${rowNumber}"[^>]*(?<!/)>.*?<\\/x:c>`, "s");
    const existing = xml.match(cellRe)?.[0];
    if (!existing) return;
    const style = existing.match(/\ss="([^"]+)"/)?.[1];
    const attrs = `r="${column}${rowNumber}"${style ? ` s="${style}"` : ""} t="inlineStr"`;
    xml = xml.replace(cellRe, `<x:c ${attrs}>${richRuns(row.评价原文, row.高亮词)}</x:c>`);
  });
  return xml;
}

function patchRawIds(xml) {
  const sourceRows = data.source?.raw_rows || [];
  const headers = data.source.raw_headers;
  const outputHeaders = ["评价时间", "评价ID", "省份", "城市", "评价门店", "门店美团ID", "平台", "评价详情", "星级分", "口味分", "环境分", "服务分", "评价来源", "菜品标签", "服务标签", "环境标签"].filter(h => headers.includes(h));
  const sourceIndexes = Object.fromEntries(["评价ID", "门店美团ID"].filter(h => headers.includes(h)).map(h => [String.fromCharCode(65 + outputHeaders.indexOf(h)), headers.indexOf(h)]));
  const cellRe = /<x:c\s+([^>]*\br="([A-Z]+)(\d+)"[^>]*)(?<!\/)>.*?<\/x:c>/gs;
  return xml.replace(cellRe, (whole, attrs, column, rowText) => {
    if (!(column in sourceIndexes)) return whole;
    const rowNumber = Number(rowText);
    if (rowNumber < 2 || rowNumber > sourceRows.length + 1) return whole;
    const value = sourceRows[rowNumber - 2]?.[sourceIndexes[column]];
    if (value == null || value === "") return whole;
    const style = attrs.match(/\ss="([^"]+)"/)?.[1];
    const cleanAttrs = `r="${column}${rowNumber}"${style ? ` s="${style}"` : ""} t="inlineStr"`;
    return `<x:c ${cleanAttrs}><x:is><x:t xml:space="preserve">${xmlEscape(String(value))}</x:t></x:is></x:c>`;
  });
}

function convertFormulaHyperlinks(xml) {
  const links = [];
  const cellRe = /<x:c\s+([^>]*\br="([A-Z]+\d+)"[^>]*)(?<!\/)>(.*?)<\/x:c>/gs;
  xml = xml.replace(cellRe, (whole, attrs, ref, body) => {
    const formulaXml = body.match(/<x:f>(.*?)<\/x:f>/s)?.[1];
    if (!formulaXml) return whole;
    const formula = xmlDecode(formulaXml).replace(/^=/, "");
    const match = formula.match(/^HYPERLINK\("#'([^']+)'!([A-Z]+\d+)","([^"]+)"\)$/);
    if (!match) return whole;
    const [, targetSheet, targetCell, display] = match;
    links.push({ ref, location: `'${targetSheet}'!${targetCell}`, display });
    const cleanAttrs = attrs.replace(/\s+t="[^"]*"/g, "");
    return `<x:c ${cleanAttrs} t="inlineStr"><x:is><x:t>${xmlEscape(display)}</x:t></x:is></x:c>`;
  });
  if (!links.length) return xml;
  const elements = links.map((link) => `<x:hyperlink ref="${link.ref}" location="${xmlEscape(link.location)}" display="${xmlEscape(link.display)}"/>`).join("");
  if (/<x:hyperlinks>/.test(xml)) return xml.replace("</x:hyperlinks>", `${elements}</x:hyperlinks>`);
  const block = `<x:hyperlinks>${elements}</x:hyperlinks>`;
  const insertion = xml.search(/<x:pageMargins\b|<x:pageSetup\b|<x:headerFooter\b|<\/x:worksheet>/);
  if (insertion < 0) throw new Error("worksheet hyperlink insertion point not found");
  return `${xml.slice(0, insertion)}${block}${xml.slice(insertion)}`;
}

function workbookSheetMap(workbookXml, relsXml) {
  const rels = new Map();
  for (const match of relsXml.matchAll(/<Relationship\b([^>]*)\/>/g)) {
    const id = match[1].match(/\bId="([^"]+)"/)?.[1];
    const target = match[1].match(/\bTarget="([^"]+)"/)?.[1];
    if (id && target) rels.set(id, target.replace(/^\//, ""));
  }
  const result = new Map();
  for (const match of workbookXml.matchAll(/<x:sheet\b([^>]*)\/>/g)) {
    const name = match[1].match(/\bname="([^"]+)"/)?.[1];
    const relationshipId = match[1].match(/\br:id="([^"]+)"/)?.[1];
    const target = relationshipId ? rels.get(relationshipId) : null;
    if (name && target) result.set(xmlDecode(name), target.startsWith("xl/") ? target : `xl/${target}`);
  }
  return result;
}

function sortedDetails(brand) {
  return data.negative_details.filter((row) => row.品牌 === brand).sort((a, b) =>
    (CATEGORY_ORDER[a.大类] ?? 99) - (CATEGORY_ORDER[b.大类] ?? 99)
    || String(a.主题).localeCompare(String(b.主题), "zh-CN")
    || String(a.门店).localeCompare(String(b.门店), "zh-CN")
    || String(a.评价时间).localeCompare(String(b.评价时间))
    || String(a.评价ID).localeCompare(String(b.评价ID))
  );
}

const workbookXml = await zip.file("xl/workbook.xml").async("string");
const relsXml = await zip.file("xl/_rels/workbook.xml.rels").async("string");
const sheetMap = workbookSheetMap(workbookXml, relsXml);
const detailBySheet = new Map([["甲店差评明细", sortedDetails("示例甲店")], ["乙店差评明细", sortedDetails("乙店")]]);
const requiredSheets = data.meta.sheets || [
  "星级分析", "表1", "甲店评价分析", "甲店主题汇总", "甲店期间限定", "甲店差评明细",
  "甲店问题主题门店", "甲店品牌关键词", "乙店评价分析", "乙店主题汇总",
  "乙店差评明细", "乙店问题主题门店", "乙店品牌关键词",
];
const missingSheets = requiredSheets.filter((name) => !sheetMap.has(name));
if (missingSheets.length) throw new Error(`missing required worksheets: ${missingSheets.join(", ")}`);

for (const [sheetName, sheetPath] of sheetMap) {
  const entry = zip.file(sheetPath);
  if (!entry) continue;
  let xml = await entry.async("string");
  if (sheetName === "表1") xml = patchRawIds(xml);
  if (detailBySheet.has(sheetName)) xml = patchRichText(xml, detailBySheet.get(sheetName), "H");
  xml = convertFormulaHyperlinks(xml);
  zip.file(sheetPath, xml);
}

await fs.writeFile(outputPath, await zip.generateAsync({ type: "nodebuffer", compression: "DEFLATE" }));
console.log(JSON.stringify({ outputPath, richTextSheets: [...detailBySheet.keys()] }));
