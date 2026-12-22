import fs from 'node:fs/promises';
import path from 'node:path';
import {FileBlob, SpreadsheetFile} from '@oai/artifact-tool';

const [input, output] = process.argv.slice(2);
const workbook = await SpreadsheetFile.importXlsx(await FileBlob.load(input));
await fs.mkdir(output, {recursive:true});
const scan = await workbook.inspect({kind:'match', searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!', options:{useRegex:true,maxResults:30}});
await fs.writeFile(path.join(output,'error-scan.ndjson'), scan.ndjson);
const ranges = {
  '星级分析':'A1:H18','表1':'A1:L10',
  '甲店评价分析':'A1:J22','甲店主题汇总':'A1:J16','甲店期间限定':'A1:J22',
  '甲店差评明细':'A1:K10','甲店问题主题门店':'A1:K16','甲店品牌关键词':'A1:G24',
  '乙店评价分析':'A1:J22','乙店主题汇总':'A1:J16','乙店差评明细':'A1:K10',
  '乙店问题主题门店':'A1:K16','乙店品牌关键词':'A1:G24',
};
for (const [index, sheet] of workbook.worksheets.items.entries()) {
  const image = await workbook.render({sheetName:sheet.name,range:ranges[sheet.name],scale:1,format:'png'});
  await fs.writeFile(path.join(output, `${String(index+1).padStart(2,'0')}-${sheet.name}.png`), new Uint8Array(await image.arrayBuffer()));
  console.log(sheet.name);
}
