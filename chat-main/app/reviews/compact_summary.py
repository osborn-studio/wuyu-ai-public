"""Expand model assignments; brands and arithmetic always come from source rows."""
from . import llm_analysis as llm


def expand(data, reviews, config):
    if not isinstance(data, dict) or 'assignments' not in data:
        return data  # Validated legacy checkpoints remain readable.
    definitions = data.get('topic_definitions')
    assignments = data['assignments']
    if not isinstance(definitions, list) or len(definitions) > 80 or not isinstance(assignments, list):
        raise llm.ModelAnalysisError('主题编码或评价编码格式无效。')
    for definition in definitions:
        if not isinstance(definition, list) or len(definition) != 2:
            raise llm.ModelAnalysisError('主题编码必须包含大类和主题。')
        llm.validate_label(definition[0], '大类', 30)
        llm.validate_label(definition[1], '主题', 80)
    fields = {'好评': 'positive_ids', '中立': 'neutral_ids', '差评': 'negative_ids',
              '待判': 'pending_ids', '排除': 'excluded_ids'}
    topics, seen, unclassified, labels = {}, set(), [], {}
    limited = {field: [] for field in fields.values()}
    limited['examples'] = []
    has_limited = not config.get('skip') and any(r['品牌'] == config.get('brand', '示例甲店') for r in reviews)
    for row in assignments:
        if (not isinstance(row, list) or len(row) != 3 or type(row[0]) is not int
                or not 0 <= row[0] < len(reviews) or row[0] in seen or not isinstance(row[1], list)):
            raise llm.ModelAnalysisError('评价编码遗漏、重复或不存在。')
        ident, memberships, product_sentiment = row
        seen.add(ident)
        if not memberships:
            unclassified.append(ident)
        for pair in memberships:
            if (not isinstance(pair, list) or len(pair) != 2 or type(pair[0]) is not int
                    or not 0 <= pair[0] < len(definitions) or not isinstance(pair[1], str) or pair[1] not in llm.POLARITIES):
                raise llm.ModelAnalysisError('评价主题编码或情感无效。')
            topic, sentiment = pair
            if (ident, topic) in labels:
                if labels[ident, topic][1] != sentiment:
                    raise llm.ModelAnalysisError('同一评价主题情感冲突，必须重新判断。')
                continue  # Identical membership cannot count the review twice.
            category, theme = definitions[topic]
            key = reviews[ident]['品牌'], category, theme
            slot = topics.setdefault(key, {'brand': key[0], 'category': category, 'theme': theme,
                                          'positive_ids': [], 'neutral_ids': [], 'negative_ids': [], 'examples': []})
            slot[fields[sentiment]].append(ident)
            labels[ident, topic] = (slot, sentiment)
        if has_limited and reviews[ident]['品牌'] == config.get('brand', '示例甲店'):
            if not isinstance(product_sentiment, str) or product_sentiment not in fields:
                raise llm.ModelAnalysisError('每条限定产品品牌评价必须返回限定产品情感或排除。')
            limited[fields[product_sentiment]].append(ident)
            labels[ident, -1] = (limited, product_sentiment)
        elif product_sentiment is not None:
            raise llm.ModelAnalysisError('其他品牌或未启用限定时不能返回产品情感。')
    if seen != set(range(len(reviews))):
        raise llm.ModelAnalysisError(f'评价编码未完整覆盖，缺少{sorted(set(range(len(reviews))) - seen)[:12]}。')
    examples = data.get('examples', [])
    if not isinstance(examples, list):
        raise llm.ModelAnalysisError('主题原文示例必须是数组。')
    rejected_examples = 0
    for item in examples:
        if not isinstance(item, dict) or type(item.get('id')) is not int or type(item.get('topic')) is not int:
            raise llm.ModelAnalysisError('示例编码无效。')
        key = item['id'], item['topic']
        if key not in labels or labels[key][1] not in llm.POLARITIES:
            rejected_examples += 1
            continue
        try:
            evidence = llm.grounded(item.get('evidence'), reviews[item['id']]['评价原文'])
        except llm.ModelAnalysisError:
            rejected_examples += 1
            continue
        slot, sentiment = labels[key]
        if len(slot['examples']) < 4:
            slot['examples'].append({'id': item['id'], 'sentiment': sentiment, 'evidence': evidence})
    from .whole_table import ids
    keywords = []
    filtered = 0
    if not isinstance(data.get('keywords'), list):
        raise llm.ModelAnalysisError('品牌关键词格式无效。')
    for item in data['keywords']:
        if not isinstance(item, dict):
            raise llm.ModelAnalysisError('品牌关键词格式无效。')
        llm.validate_label(item.get('term'), '关键词', 40)
        if not isinstance(item.get('sentiment'), str) or item['sentiment'] not in llm.POLARITIES:
            raise llm.ModelAnalysisError('品牌关键词情感无效。')
        by_brand = {}
        values = item.get('ids')
        if isinstance(values, list) and all(type(i) is int and 0 <= i < len(reviews) for i in values):
            group = set(values)  # Count each literal keyword once per review.
        else:
            group = ids(values, len(reviews))
        if len(item['term']) < 2:
            filtered += len(group)
            continue
        for ident in group:
            try:
                llm.grounded_keyword(item['term'], reviews[ident]['评价原文'])
            except llm.ModelAnalysisError:
                # This is literal word frequency, not semantic classification.
                # A synonym cannot count as an occurrence of the proposed word.
                filtered += 1
                continue
            by_brand.setdefault(reviews[ident]['品牌'], []).append(ident)
        for brand, group in by_brand.items():
            keywords.append({'brand': brand, 'term': item.get('term'),
                             'sentiment': item.get('sentiment'), 'ids': sorted(group)})
    return {'reviewed_count': len(seen), 'topics': list(topics.values()),
            'unclassified_ids': unclassified, 'keywords': keywords,
            'keyword_filtered_assignments': filtered,
            'rejected_representative_quotes': rejected_examples,
            'limited': limited if has_limited else None}
