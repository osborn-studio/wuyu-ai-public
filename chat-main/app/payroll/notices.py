"""Keep group reminders separate from employee cell annotations."""
import re

MPF_NOTE = "请对照历史记录确认是否需要补缴雇主 MPF。"
GENERAL_NOTES = {
    "发薪前请核对本表黄色提醒、付款记录与历史 MPF，并完成内部发薪审批。",
    "本结果基于人工回传总表。原待核事项仍需人事确认，请核对待发金额并完成内部发薪审批。",
}

AMOUNT_NOTES = {
    "系统复核的金额与按工资项目计算的金额不一致，请人工核算后再发薪。",
    "该员工仅有已结算记录，净薪按已确认台账列示；请核对付款凭证及实际已付金额。",
    "应付净薪为负数，请核对扣款。",
    "已付金额超过应付净薪，请核对超付。",
    "API 复算与本地十进制计算不一致，请人工核算后再发薪。",
    "工资表净薪或待发金额与独立复算不一致，请检查公式或人工修改。",
    "仅结算人员的净薪来自已确认台账，API 仅核对金额勾稽，需核实支付凭证。",
}


def source_pending(report):
    """Keep source evidence separate from warnings rebuilt from current amounts."""
    return [text for text in compact_pending(report.get('sourcePending', report.get('pending', [])))
            if text not in GENERAL_NOTES and not any(text.endswith(note) for note in AMOUNT_NOTES)
            and not re.search(r' 已确认支付超过应付净薪 .+ 港元，需核对超付。$', text)]


def is_mpf_reminder(text):
    return ('位员工在月末入职满 60 天' in text or '位员工的历史 MPF 供款记录需核对' in text
            or text.endswith('：'+MPF_NOTE))


def mpf_people(items):
    return list(dict.fromkeys(text.removesuffix('：'+MPF_NOTE) for text in items
                             if text.endswith('：'+MPF_NOTE)))


def compact_pending(items):
    pool=set(items)
    result=[]
    for text in items:
        # Older runs prepended employee names to an already complete group note,
        # then repeated that operation at every confirmation. Only drop a prefix
        # if its full underlying note is present; distinct warnings are retained.
        suffixes=[text[offset+1:] for offset,char in enumerate(text)
                  if char == '：' and text[offset+1:] in pool
                  and all(name and name in text[offset+1:] for name in text[:offset].split('：'))]
        if suffixes:
            text=min(suffixes,key=len)
        if text not in result:
            result.append(text)
    has_mpf_group=any('位员工在月末入职满 60 天' in text or '位员工的历史 MPF 供款记录需核对' in text for text in result)
    if has_mpf_group:
        result=[text for text in result if not text.endswith('：'+MPF_NOTE)]
    return result


def attention_items(items):
    return [text for text in compact_pending(items) if text not in GENERAL_NOTES]


def employee_warnings(items, name, mpf_names=()):
    result=[]
    for text in compact_pending(items):
        # Excluded employees have no salary row. Keep their notices in the HR
        # list, rather than annotating a different employee with a similar name.
        if '未计入本次工资表：' in text or '：本次未计薪。' in text or '：本次未计薪；' in text:
            continue
        if '涉及人员为' in text:
            body, names=text.split('涉及人员为',1)
            if name in names.rstrip('。').split('、'):
                result.append(re.sub(r'^\d+ 位员工的', '', body))
        elif name in text:
            result.append(text.removeprefix(name+'：'))
    if name in mpf_names:
        result.append(MPF_NOTE)
    return list(dict.fromkeys(result))
