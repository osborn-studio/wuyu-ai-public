"""Monthly limited-product suggestions are evidence, never automatically confirmed rules."""
import calendar
from collections import Counter
from datetime import date
import re

from .analysis_engine import dianping_sentence_analysis as engine

FOOD_TERMS = ['黑松露', '松露', '培根', '蒜香', '黑胡椒', '黑椒', '番茄', '红烩', '鹅肝',
              '奶酪', '芝士', '海鲜', '泡菜', '辣白菜', '年糕', '咖喱', '蘑菇', '照烧', '明太子', '黄油', '牛肝菌',
              '菌菇', '柚香', '柚子', '青柠', '柠檬', '味噌', '紫苏', '海苔', '山葵', '芥末', '南瓜', '蟹肉']
AMBIGUOUS = {'泡菜', '辣白菜', '海鲜', '辣', '新品', '限定', '年糕', '奶酪', '芝士'}


def natural(text, products=()):
    def marker(match):
        inner = match.group()[1:-1]
        # Retain a real dish name quoted in brackets; remove system markers.
        if any(name and name in inner for name in products) or inner.endswith(('汉堡肉', '肉饼')):
            return inner
        return ''
    return engine.SYSTEM_MARKER_RE.sub(marker, str(text))


def candidates(reviews, product_names, requested=''):
    reviews = [r for r in reviews if r['品牌'] == '示例甲店']
    texts = [(r, natural(r['评价原文'], [*product_names, requested])) for r in reviews]
    product = requested.strip()
    if not product:
        raise ValueError('请先提供当月限定产品名称。')
    # Derive names from this product and vocabulary occurring in its local text.
    # No previous month's product or fixed five-word recommendation is applied.
    stem = re.sub(r'(?:汉堡肉|汉堡排|肉饼)$', '', product)
    variants = [product, stem]
    variants.extend(re.sub(r'^(?:韩式|日式|泰式|意式|法式)', '', name) for name in [stem])
    variants.extend(stem.replace(modifier, '') for modifier in ['香辣', '辣', '蒜香'] if modifier in stem)
    variants = list(dict.fromkeys(v for v in variants if len(v) >= 2))
    context = [clause for _, text in texts for clause in product_contexts(text, product, variants)]
    quoted = [m.group(1) for text in context for m in re.finditer(r'[「“"]([^」”"\n]{2,24})[」”"]', text)
              if any(v in m.group(1) for v in variants)]
    related = [*FOOD_TERMS, *quoted]
    # Quoted aliases explicitly introduced by the reviewer also support new products.
    related.extend(m.group(1) for text in context for m in re.finditer(r'(?:也叫|简称|又叫)[「“"]?([\u4e00-\u9fff]{2,10}?)(?:[」”"，,。]|$)', text))
    ranked = sorted(((sum(term in text for text in context), term) for term in set(related)
                     if term not in variants and term not in {'海鲜'}), reverse=True)
    # The same ingredient can be described by either name. Keep both when both
    # occur in product context, so the five-word cap cannot drop one spelling.
    for pair in (('泡菜', '辣白菜'),):
        counts = dict((term, count) for count, term in ranked)
        if all(counts.get(term, 0) for term in pair):
            ranked = [(count, term) for count, term in ranked if term not in pair]
            ranked[:0] = [(counts[term], term) for term in pair]
    terms = [*variants, *[term for count, term in ranked if count]]
    output = []
    for term in dict.fromkeys(terms):
        if len(output) >= 3 and any(term in item['term'] or item['term'] in term for item in output):
            continue
        matches = [(r, text) for r, text in texts if term and term in text]
        if not matches:
            continue
        example, text = min(matches, key=lambda x: len(x[1]))
        output.append({'term': term, 'match': '自然语言子串匹配（词间会重叠）',
                       'review_count': len({r['评价ID'] for r, _ in matches}),
                       'store_count': len({r['门店'] for r, _ in matches}),
                       'low_star_count': len({r['评价ID'] for r, _ in matches if float(r['评分']) <= 3}),
                       'example': text, 'review_id': example['评价ID'], 'source_row': example['原始行号'],
                       'ambiguity': '可能指配菜或其他产品，请确认是否作为本期匹配词。' if term in AMBIGUOUS or term != product and term in FOOD_TERMS else '覆盖含此词的长名称；请确认是否属于当月产品。'})
        if len(output) == 5:
            break
    return {'product': product, 'candidates': output,
            'notice': '候选命中量存在重叠，不能相加作为产品评价总数。' +
            (f' 当前有证据的候选为 {len(output)} 个，可手动补充。' if len(output) < 5 else '')}


def validate_config(config, month):
    if not isinstance(config, dict) or config.get('confirmed') is not True:
        raise ValueError('请先确认本月限定词，或明确选择本月不分析限定产品。')
    if config.get('skip') is True:
        return {'confirmed': True, 'skip': True, 'month': month}
    product = str(config.get('product') or '').strip()
    brand = config.get('brand', '示例甲店')
    if (not isinstance(brand, str) or not brand.strip() or len(brand) > 25
            or re.search(r'[\x00-\x1f\[\]:*?/\\]', brand)):
        raise ValueError('请确认限定产品所属品牌。')
    if product.startswith('期间限定-'):
        product = product[len('期间限定-'):]
    terms = config.get('terms')
    if not product or len(product) > 60 or any(c in product for c in '\n\r'):
        raise ValueError('请填写 1–60 字的限定产品名称。')
    if not isinstance(terms, list) or not 1 <= len(terms) <= 20 or any(not isinstance(t, str) or not 2 <= len(t.strip()) <= 40 for t in terms):
        raise ValueError('请填写 1–20 个限定词，每词 2–40 字。')
    terms = list(dict.fromkeys(t.strip() for t in terms))
    if any(t in {'限定', '新品', '好吃', '难吃', '海鲜'} for t in terms):
        raise ValueError('“限定 / 新品 / 好吃 / 难吃 / 海鲜”不能单独定位产品，请使用更具体的词。')
    year, mon = map(int, month.split('-'))
    start = str(config.get('start_date') or f'{month}-01')
    end = str(config.get('end_date') or f'{month}-{calendar.monthrange(year, mon)[1]:02d}')
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise ValueError('限定分析日期无效。') from None
    if first > last or not start.startswith(month+'-') or not end.startswith(month+'-'):
        raise ValueError('限定分析日期必须在本次统计月份内，且开始不晚于结束。')
    return {'confirmed': True, 'skip': False, 'product': product, 'brand': brand.strip(), 'terms': terms, 'month': month,
            'selection_mode': config.get('selection_mode', 'contextual'),
            'start_date': start, 'end_date': end, 'date_scope': '本月分析范围，不代表上市日期',
            'test_only': config.get('test_only') is True}


def confirmed_matches(reviews, config):
    """Business-confirmed membership; semantic sentiment remains the model's job."""
    if config.get('skip') or config.get('selection_mode') != 'confirmed_keywords':
        return None
    matched = set()
    for index, review in enumerate(reviews):
        if review['品牌'] != config.get('brand', '示例甲店'):
            continue
        date = engine.parse_review_date(review['评价时间'])
        text = natural(review['评价原文'], [config['product'], *config['terms']])
        if (date and config['start_date'] <= date.strftime('%Y-%m-%d') <= config['end_date']
                and any(term in text for term in config['terms'])):
            matched.add(index)
    return matched


def product_contexts(text, product, terms):
    """Keep local clauses until an explicit different product or service takes over."""
    contexts = []
    for sentence in engine.HARD_BOUNDARY.split(text):
        active = 0
        for clause in re.split(r'[，,]', sentence):
            clause = clause.strip()
            explicit = product in clause or any(t in clause for t in terms if t not in AMBIGUOUS)
            comparison = re.search(r'不如.{0,10}(?:原味|好吃)|还是.{0,8}原味.{0,6}好', clause)
            other = re.search(r'米饭|白饭|西兰花|西蓝花|温泉蛋|鸡蛋|酱料|味噌汤|鱼丸汤|服务|店员|排队|上菜|出餐|环境|原味|芝士|奶酪', clause)
            if explicit:
                active = 4
            elif other and not comparison:
                active = 0
            if active:
                contexts.append(clause)
                active -= 1
    return contexts


def limited_sentiment(context, terms, theme):
    # A full product name such as 韩式辣海鲜汉堡肉 contains 汉堡肉; it is
    # the same object, not a nearer competing object.
    focus = [*terms, *[t+'汉堡肉' for t in terms], *[t+'肉饼' for t in terms]]
    label, evidence, reason = engine.classify_context(context, [], '商品', theme, focus)
    hits = engine._filter_hits_for_topic(engine.semantic_hits(context), '商品', theme, context, focus)
    negative = [h['证据'] for h in hits if h['极性'] == '差评']
    explicit = re.findall(r'不如.{0,10}(?:原味|好吃)|还是.{0,8}原味.{0,6}好|不是很推荐|不太推荐|不要点|辣到发苦|年糕太薄|虾不新鲜|没有融合在一起', context)
    if negative or explicit:
        return '差评', '、'.join(dict.fromkeys([*negative, *explicit])), '已关联产品的局部负面证据优先'
    return label, evidence, reason


def analyse_confirmed(reviews, rules, config):
    """Separate explicit product mentions from ambiguous ingredient-only evidence."""
    base = engine.analyse(reviews, [r for r in rules if not r['期间限定']])
    if config.get('skip'):
        return base, {'skipped': True, 'candidate_count': 0, 'included_count': 0, 'pending_count': 0, 'excluded_count': 0}, []
    product, terms = config['product'], config['terms']
    theme = '期间限定-'+product
    record = {'品牌': '示例甲店', '大类': '商品', '主题': theme, '对象': product,
              '别名': terms, '开始日期': config['start_date'], '结束日期': config['end_date'],
              '问题词规则': False, '期间限定': True, '优先级': 90, '互斥组': '汉堡肉',
              '来源': '本月自动匹配限定词', '对象锚点': []}
    attribution = []
    eligible = []
    scores = []
    for review in reviews:
        if review['品牌'] != '示例甲店':
            continue
        text = natural(review['评价原文'], [product, *[t for t in terms if t not in AMBIGUOUS]])
        hits = [term for term in terms if term in text]
        if not hits:
            continue
        review_date = engine.parse_review_date(review['评价时间']).strftime('%Y-%m-%d')
        scopes = product_contexts(text, product, terms)
        if not scopes:
            scopes = [part.strip() for sentence in engine.HARD_BOUNDARY.split(text)
                      for part in re.split(r'[，,]', sentence) if any(term in part for term in hits)]
        decision, reason = '纳入', '命中本月限定词'
        if not config['start_date'] <= review_date <= config['end_date']:
            decision, reason = '排除', '评价日期不在本月分析范围'
        attribution.append({**review, '产品': product, '命中词': hits, '归属判断': decision, '原因': reason, '产品原句': '。'.join(scopes)})
        if decision == '纳入':
            eligible.append((review, scopes))
            scores.append(float(review['评分']))
    records = []
    for review, scopes in eligible:
        for number, context in enumerate(scopes, 1):
            label, evidence, reason = limited_sentiment(context, terms, theme)
            records.append({**review, '句子序号': number, '大类': '商品', '主题': theme, '对象': product,
                            '极性': label, '命中对象': '、'.join(t for t in terms if t in natural(review['评价原文'], terms)),
                            '情感证据': evidence, '语义说明': reason, '置信状态': '文本语义',
                            '评价原句': context, '期间限定': True, '规则来源': '本月自动匹配限定词'})
    topics = engine.aggregate_review_topics(records)
    base['brand_summary'].extend(engine.summarise(topics, ['品牌', '大类', '主题']))
    base['store_summary'].extend(engine.summarise(topics, ['品牌', '门店', '大类', '主题']))
    base['negative_details'].extend(r for r in topics if r['极性'] == '差评')
    base['limited_overall'] = engine.summarise(topics, ['品牌', '主题'])
    base['limited_store'] = engine.summarise(topics, ['品牌', '门店', '主题'])
    base['config'].append(record)
    ids = set(base['classified_review_ids'].get('示例甲店', [])) | {r['评价ID'] for r, _ in eligible}
    base['classified_review_ids']['示例甲店'] = sorted(ids)
    base['meta']['classified_review_counts']['示例甲店'] = len(ids)
    base['meta']['negative_detail_count'] = len(base['negative_details'])
    base['meta']['review_topic_count'] = sum(r['评价数'] for r in base['brand_summary'])
    counts = Counter(r['归属判断'] for r in attribution)
    buckets = [sum(s == 5 for s in scores), sum(4 <= s < 5 for s in scores), sum(3 <= s < 4 for s in scores), sum(2 <= s < 3 for s in scores), sum(0 < s < 2 for s in scores)]
    stats = {'product': product, 'candidate_count': len(attribution), 'included_count': counts['纳入'],
             'pending_count': counts['待判'], 'excluded_count': counts['排除'], 'valid_score_count': len(scores),
             'average_star': sum(scores)/len(scores) if scores else None, 'star_buckets': buckets,
             'positive': sum(r['好评'] for r in base['limited_overall']),
             'neutral': sum(r['中立'] for r in base['limited_overall']),
             'negative': sum(r['差评'] for r in base['limited_overall'])}
    if stats['positive']+stats['neutral']+stats['negative'] != len(scores):
        raise ValueError('限定产品匹配数量与情感分类不一致，任务已停止。')
    return base, stats, attribution
