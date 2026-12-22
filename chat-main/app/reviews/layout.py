"""Group exported store blocks by region while retaining historical cell values."""
import re
import xml.etree.ElementTree as ET

from openpyxl.formula.tokenizer import Tokenizer

from .workbook import N, ReviewInputError, groups, tag


REGIONAL_LAYOUT_VERSION = b'regional-layout-v2'
CELL = r'(\$?[A-Za-z]{1,3})(\$?)([1-9]\d*)'


def remap_reference(reference, mapping):
    """Move referenced cells, including absolute references; leave names alone."""
    qualifier = ''
    if '!' in reference:
        qualifier, reference = reference.rsplit('!', 1)
        if qualifier not in ('星级分析', "'星级分析'"):
            return qualifier + '!' + reference
        qualifier += '!'
    match = re.fullmatch(CELL + '(?::' + CELL + ')?', reference)
    if not match:
        return qualifier + reference
    c1, absolute1, first, c2, absolute2, last = match.groups()
    first = int(first)
    if last is None:
        return f'{qualifier}{c1}{absolute1}{mapping.get(first, first)}'
    last = int(last)
    moved = sorted(mapping.get(r, r) for r in range(first, last + 1))
    runs = []
    for row in moved:
        if runs and row == runs[-1][1] + 1:
            runs[-1][1] = row
        else:
            runs.append([row, row])
    areas = [f'{qualifier}{c1}{absolute1}{start}:{c2}{absolute2}{end}'
             for start, end in runs]
    # A union preserves the exact original cells when a moved range splits.
    return areas[0] if len(areas) == 1 else '(' + ','.join(areas) + ')'


def remap_formula(formula, mapping):
    tokens = Tokenizer('=' + formula).items
    for token in tokens:
        if token.type == 'OPERAND' and token.subtype == 'RANGE':
            token.value = remap_reference(token.value, mapping)
    return ''.join(token.value for token in tokens)


def regional_row_layout(sheet):
    """Return stable whole-store row order and brand/region membership."""
    blocks = groups(sheet)
    regions = {}
    for block in blocks:
        if not block['summary']:
            regions.setdefault((block['brand'], block['region']), []).append(block)
    starts = {block['row']: block for block in blocks}
    order = []
    emitted = set()
    row = 1
    while row <= sheet.max_row:
        block = starts.get(row)
        if block is None:
            order.append(row)
            row += 1
            continue
        if block['summary']:
            order.extend(range(row, row + 5))
        else:
            key = (block['brand'], block['region'])
            if key not in emitted:
                for member in regions[key]:
                    order.extend(range(member['row'], member['row'] + 5))
                emitted.add(key)
        row += 5
    return order, regions


def arrange_regional_rows(tree, sheet):
    """Normalize both export paths without changing the persistent template.

    New stores follow the existing stores in their brand/region. Rebuild the
    region label merges even when every row is already in its final position.
    Summary blocks stay outside these merges; values and caches move with rows.
    """
    order, regions = regional_row_layout(sheet)
    if not regions:
        return
    mapping = {old: new for new, old in enumerate(order, 1)}
    needs_move = any(old != new for old, new in mapping.items())

    data = tree.find('x:sheetData', N)
    if needs_move:
        for element in data:
            old_row = int(element.get('r'))
            element.set('r', str(mapping[old_row]))
            for cell in element:
                old_address = cell.get('r')
                cell.set('r', remap_reference(old_address, mapping))
                formula = cell.find('x:f', N)
                if formula is not None:
                    # Expand shared formulas before moving their anchor/followers.
                    if formula.get('t') == 'shared':
                        formula.text = sheet[old_address].value[1:]
                        formula.attrib.clear()
                    if formula.text:
                        formula.text = remap_formula(formula.text, mapping)
                    if formula.get('ref'):
                        formula.set('ref', remap_reference(formula.get('ref'), mapping))
        data[:] = sorted(data, key=lambda r: int(r.get('r')))

    store_rows = {r for members in regions.values() for block in members
                  for r in range(block['row'], block['row'] + 5)}
    merges = tree.find('x:mergeCells', N)
    if merges is None:
        merges = ET.Element(tag('mergeCells'))
        following = {
            tag(name) for name in (
                'phoneticPr', 'conditionalFormatting', 'dataValidations', 'hyperlinks',
                'printOptions', 'pageMargins', 'pageSetup', 'headerFooter', 'rowBreaks',
                'colBreaks', 'customProperties', 'cellWatches', 'ignoredErrors',
                'smartTags', 'drawing', 'legacyDrawing', 'legacyDrawingHF', 'picture',
                'oleObjects', 'controls', 'webPublishItems', 'tableParts', 'extLst',
            )
        }
        position = next((i for i, child in enumerate(tree) if child.tag in following), len(tree))
        tree.insert(position, merges)
    for merged in list(merges):
        reference = merged.get('ref')
        match = re.fullmatch(r'A(\d+):A(\d+)', reference)
        if match and int(match[1]) in store_rows:
            # Rebuild the single region label over the enlarged region below.
            merges.remove(merged)
            continue
        moved = remap_reference(reference, mapping)
        if moved.startswith('('):
            raise ReviewInputError('模板合并单元格跨越不同区域，无法安全整理门店。')
        merged.set('ref', moved)

    cells = {cell.get('r'): cell for row in data for cell in row}
    rows = {int(row.get('r')): row for row in data}
    for key, members in regions.items():
        first = mapping[members[0]['row']]
        last = mapping[members[-1]['row'] + 4]
        for member in members:
            address = 'A' + str(mapping[member['row']])
            cell = cells.get(address)
            if cell is None:
                cell = ET.Element(tag('c'), {'r': address})
                rows[mapping[member['row']]].insert(0, cell)
                cells[address] = cell
            for child in list(cell):
                cell.remove(child)
            cell.attrib.pop('t', None)
        cell = cells['A' + str(first)]
        label = sheet.cell(members[0]['row'], 1).value
        if label is None:
            label = key[1]
        if label is not None:
            cell.set('t', 'inlineStr')
            ET.SubElement(ET.SubElement(cell, tag('is')), tag('t')).text = str(label)
        ET.SubElement(merges, tag('mergeCell'), {'ref': f'A{first}:A{last}'})
    merges.set('count', str(len(merges)))

    if not needs_move:
        return

    # Native formatting/selection ranges follow their original rows too.
    for element in tree.iter():
        if element.tag in {tag('formula'), tag('formula1'), tag('formula2')} and element.text:
            element.text = remap_formula(element.text, mapping)
        if element.tag in {tag('conditionalFormatting'), tag('dataValidation'), tag('selection')}:
            if element.get('sqref'):
                areas = []
                for area in element.get('sqref').split():
                    areas.extend(remap_reference(area, mapping).strip('()').split(','))
                element.set('sqref', ' '.join(areas))
        if element.get('activeCell'):
            element.set('activeCell', remap_reference(element.get('activeCell'), mapping))
