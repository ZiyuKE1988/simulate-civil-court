#!/usr/bin/env python3
"""Render role-authored documents, including an optional separate review; no model calls."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import court

NOTICE = '模拟法庭测试仅供参考'
STATUS_LABELS = dict(decided='实体裁判模拟完成', procedural='程序性终结模拟完成',
                     settled='和解／调解模拟完成', incomplete='模拟未完成', out_of_scope='超出支持范围')
COMPLETION_LABELS = dict(completed_scope='已完成的有效范围', necessary_gaps='必要缺口及其影响', next_steps='下一步')
DECISION_LABELS = dict(findings='法官提交的事实认定／条件分析', evidence_evaluation='证据评价',
                       burdens='证明责任', law='法律分析', orders='各请求的当前处理', limitations='限制与保留')
LABELS = dict(element='要件', proposition='待证事实', burden_and_standard='证明责任与标准',
              materials='材料', parties_positions='双方意见', evaluation='裁判评价',
              gap='缺口', uncertainty_consequence='不明后果')
DISPLAY_LABELS = dict(LABELS, claim_id='请求编号', result='处理', reason='理由', amount='金额',
                      creditor='权利方', debtor='义务方', formula='计算公式',
                      citations='原文引用', item_id='材料编号', quote='原文', summary='说明', description='说明')

def human(v):
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return '\n'.join(f'{DISPLAY_LABELS.get(k,k)}：{human(x)}' for k,x in v.items())
    if isinstance(v, list):
        return '；'.join(human(x) for x in v)
    return str(v)

def status_report(status, source, decision=None):
    """Display accepted source values; never supply a missing ruling or plan."""
    lines = [STATUS_LABELS[status]+'说明', '', '本轮完整实体判决书未形成。',
             '本文件为本轮模拟状态说明，不是完整实体判决。',
             '本轮状态：'+STATUS_LABELS[status], '该状态不等于现实案件败诉、零元或现实诉讼已经终结。', '']
    for field, label in COMPLETION_LABELS.items():
        value = source.get(field)
        lines += [label+'：'+(human(value) if value else '原提交记录未提供；不补写未知内容。'), '']
    if source.get('reason'):
        lines += ['原终结记录理由：'+human(source['reason']), '']
    if decision is not None:
        lines += ['原法官已提交内容（保持原值，不补成终局判项）', '']
        for field, label in DECISION_LABELS.items():
            if field in decision:
                lines += [label+'：'+human(decision[field]), '']
    return '\n'.join(lines)


def prepare(export, strategy_addendum=None, post_review=None):
    court.require(strategy_addendum is None or post_review is None,
                  '庭后原稿请选择独立复盘或旧版追加方式，不重复交付')
    status = export['stage']
    court.require(status in court.TERMINAL, '只导出已结束运行，不能虚构审结')
    quality_profile = export.get('hearing_profile') == getattr(court, 'QUALITY_PROFILE', 'adversarial_v2')
    if quality_profile:
        court.validate_delivery_review(export)
    events = export['public_record']
    decisions = [x for x in events if 'decision' in x]
    court.require(len(decisions) <= 1, '须有唯一原法官裁判')
    final = decisions[0] if decisions else None
    decision = final['decision'] if final else None
    court.require(decision is None or decision.get('status') == status, '法官结局与账本终态不一致')
    if status == 'decided':
        court.require(final is not None, '须有唯一原法官裁判')
    terminal = export.get('terminal_record')
    court.require(final is not None or isinstance(terminal, dict) and bool(terminal),
                  '缺原法官结局或有效终结记录，不由装配者虚构终结')
    terminal_body = terminal.get('body', terminal) if terminal else {}
    if decision is None:
        court.require(terminal_body.get('to') == status, '有效终结记录与账本终态不一致')
    source = decision if decision is not None else terminal_body.get('checklist', terminal_body)
    court.require(isinstance(source, dict), '终结说明须来自原提交对象')
    if quality_profile and status != 'decided':
        court.require(all(court.has_text(source.get(field)) for field in COMPLETION_LABELS),
                      '新版非实体结局须由原作者说明completed_scope/necessary_gaps/next_steps')
    strategies = export.get('my_pretrial_strategies', [])
    court.require(len(strategies) <= 1, '须有唯一已封存我方庭前策略；多个版本需先明确展示范围')
    strategy = strategies[0] if strategies else None
    if strategy is not None:
        strategy_text = strategy.get('strategy')
        court.require(isinstance(strategy_text, str) and strategy_text.rstrip().endswith(NOTICE)
                      and bool(strategy_text.rstrip()[:-len(NOTICE)].strip()),
                      '缺原作者策略正文或末句，请原作者修正，不由装配者代写')
    else:
        court.require(status != 'decided', '须有唯一已封存我方庭前策略；不能由装配者代写')
        strategy_text = ('诉讼策略未形成说明\n\n本轮尚无已封存的我方庭前策略，不能补写为已经形成。\n\n'
                         +status_report(status, source, decision)+'\n'+NOTICE)
    original_text = decision.get('judgment_text') if decision is not None else None
    text = ''
    if original_text is not None:
        court.require(isinstance(original_text, str) and original_text.rstrip().endswith(NOTICE)
                      and bool(original_text.rstrip()[:-len(NOTICE)].strip()),
                      '缺原法官完整判决稿或固定末句，不由装配者代写')
        text = court.render_judgment(decision) if quality_profile and status == 'decided' else original_text
    elif status == 'decided':
        raise court.CourtError('缺原法官完整判决稿或固定末句，不由装配者代写')
    record = ['法庭审理笔录', '', '（模拟庭审记录）', '案由及请求：'+ '；'.join(c['request'] for c in export['claims']),
              '案号：未提供，不拟制真实法院案号',
              '模拟开庭时间及地点：未另行设定；不冒充现实续庭通知',
              '审判组织：本轮模拟法官；现实适用程序见案卷',
              '模拟诉讼参与人：原告代理角色、被告代理角色；不推定现实到庭',
              '书记员：模拟记录职能，无真实人员签名',
              '本记录中角色发言为模型实际提交；真实已发生庭审及本轮模拟程序条件以案卷材料为准。', '']
    trace = []
    phase_labels = {'preparation':'庭前书面诉答交换（非开庭发言）','issues':'开庭及争点整理','evidence':'法庭调查与质证',
                    'debate':'法庭辩论','final':'最后意见','decision':'模拟裁判'}
    prior_phase = None
    for event in events:
        if 'decision' in event:
            continue  # 判决另成第三份文件，不虚构庭上已经宣判。
        if 'statements' not in event:
            continue  # 法源补录不是角色台词，来源留在内部案卷。
        phase = event.get('phase','')
        if phase != prior_phase:
            record += [phase_labels.get(phase,phase),'']
            prior_phase = phase
        for out in event['statements']:
            role = {'plaintiff':'原代','defendant':'被代','judge':'审'}[out['role']]
            for field in ('submissions','questions','applications'):
                for i, entry in enumerate(out.get(field, [])):
                    # Questions/applications may be structured objects without
                    # a text key. Display their submitted values, never invent
                    # a response or silently discard a valid formal entry.
                    body = entry if isinstance(entry, str) else entry.get('text')
                    rendering = 'original_text'
                    if not isinstance(body, str):
                        body = human(entry)
                        rendering = 'structured_entry'
                    if phase == 'preparation':
                        # A written exchange is not an utterance at a hearing.
                        # Keep its role label outside the unchanged source text.
                        written_role = {'plaintiff':'原告庭前书面意见', 'defendant':'被告庭前书面意见'}.get(out['role'], '法官庭前书面意见')
                        record += [written_role, body, '']
                    else:
                        shown = body if re.match(r'^\s*'+re.escape(role)+r'[：:]', body) else role+'：'+body
                        record += [shown, '']
                    trace.append(dict(task_id=out['task_id'], field=field, index=i,
                                      role=out['role'], text_sha256=hashlib.sha256(body.encode()).hexdigest(),
                                      entry_hash=court.digest(entry), rendering=rendering))
    if status != 'decided':
        record[2:2] = ['本轮状态：'+STATUS_LABELS[status]+'；以下仅保留已实际公开的记录。']
        if not trace:
            record += ['尚无已经公开的角色发言，不补造庭审过程。', '']
    record += [NOTICE]
    judgment = [text] if status == 'decided' else [status_report(status, source, decision)]
    if status != 'decided' and text:
        judgment += ['', '原法官文字附件（不改变本轮未形成完整实体判决的状态）', text]
    if decision is not None and decision.get('proof_table'):
        judgment += ['', '附件　证据与证明责任核对']
        for i,row in enumerate(decision['proof_table'],1):
            judgment += ['', str(i)+'．'+human(row['element'])]
            for key in LABELS:
                if key != 'element':
                    judgment += [LABELS[key]+'：'+human(row[key])]
    if status != 'decided' or decision.get('proof_table'):
        judgment += ['', NOTICE]
    if status != 'decided' and strategy is not None:
        strategy_text = ('诉讼策略 原庭前稿\n\n本轮状态：'+STATUS_LABELS[status]+'；以下为已封存的原庭前策略，不代表本轮实体审结。\n\n'
                         +strategy_text)
    files = {'01_诉讼策略':strategy_text, '02_法庭审理笔录':'\n'.join(record),
             '03_判决书':'\n'.join(judgment)}
    if strategy_addendum is not None:
        court.require(isinstance(strategy_addendum,str) and strategy_addendum.strip().startswith('庭后')
                      and strategy_addendum.rstrip().endswith(NOTICE),
                      '庭后追加须独立标明庭后身份及固定末句，不能倒写庭前策略')
        files['01_诉讼策略'] += '\n\n'+strategy_addendum
    if post_review is not None:
        court.require(isinstance(post_review, str) and re.match(r'^\s*(?:#{1,6}\s+)?庭后', post_review)
                      and post_review.rstrip().endswith(NOTICE)
                      and bool(post_review.rstrip()[:-len(NOTICE)].strip()),
                      '独立复盘须为我方实际庭后原稿并含固定末句，不由装配者代写')
        files['04_庭后复盘报告'] = post_review
    provenance = {'status':status, 'document_kind':'merits_judgment' if status == 'decided' else 'status_statement',
                  'strategy_task':strategy['task_id'] if strategy else None,
                  'strategy_hash':strategy['strategy_hash'] if strategy else None,
                  'judge_task':final['task_id'] if final else None,
                  'decision_hash':court.digest(decision) if decision is not None else None,
                  'terminal_record_hash':court.digest(terminal) if terminal else None,
                  'judgment_text_sha256':hashlib.sha256(original_text.encode()).hexdigest() if original_text is not None else None,
                  'rendered_judgment_sha256':hashlib.sha256(text.encode()).hexdigest() if text else None,
                  'transcript_turns':trace, 'boundary':'原作者文字保留；装配仅加表头、阶段标题、说话人、原值状态说明及证明表附件；新版主文只渲染法官orders，不新写裁判或攻防。'}
    if quality_profile:
        provenance['content_review'] = export.get('content_review')
    if strategy_addendum is not None:
        provenance['strategy_addendum_sha256']=hashlib.sha256(strategy_addendum.encode()).hexdigest()
        provenance['strategy_addendum_boundary']='宿主另行确认实际我方庭后顾问作者；本字段不认证作者身份，不回写庭前封存稿。'
    if post_review is not None:
        provenance['post_review_sha256'] = hashlib.sha256(post_review.encode()).hexdigest()
        provenance['post_review_boundary'] = '由宿主绑定实际Agent1调用与原稿；独立交付不回写庭前策略或判决，摘要不认证作者身份。'
    return files,provenance

def docx_file(text, path, font='SimSun'):
    try:
        from docx import Document
        from docx.shared import Cm, Pt, RGBColor
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from lxml import etree
    except ImportError as exc:
        raise court.CourtError('DOCX依赖不可用，请安装获准运行依赖或选择md；不得伪报已生成Word') from exc
    doc = Document()
    sec = doc.sections[0]
    sec.page_width,sec.page_height = Cm(21),Cm(29.7)
    sec.top_margin,sec.bottom_margin = Cm(2.5),Cm(2.3)
    sec.left_margin,sec.right_margin = Cm(2.8),Cm(2.6)
    for name in ('Normal','Title','Heading 1','Heading 2','Heading 3'):
        st = doc.styles[name]
        st.font.name=font
        st.font.size=Pt(12 if name=='Normal' else 16)
        st.font.color.rgb=RGBColor(0,0,0)
        st.element.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'),font)
    # Some default document templates carry a blue rule under Title/Subtitle.
    for border in list(doc.styles.element.iter(qn('w:pBdr'))):
        border.getparent().remove(border)
    for part in doc.part.package.parts:
        if str(part.partname).endswith('/stylesWithEffects.xml'):
            root=etree.fromstring(part.blob)
            for border in list(root.iter(qn('w:pBdr'))):
                border.getparent().remove(border)
            part._blob=etree.tostring(root,encoding='UTF-8',xml_declaration=True,standalone=True)
    normal=doc.styles['Normal'].paragraph_format
    normal.line_spacing=1.45
    normal.space_after=Pt(5)
    lines=text.splitlines()
    in_proof_appendix=False
    for i,line in enumerate(lines):
        line=line.strip()
        if not line:
            continue
        clean=re.sub(r'^#{1,6}\s*','',line)
        clean=re.sub(r'\*\*(.*?)\*\*',r'\1',clean)
        if re.fullmatch(r'\|?\s*[-:]+\s*(\|\s*[-:]+\s*)+\|?',clean):
            continue
        if clean.startswith('|'):
            clean='　'.join(x.strip() for x in clean.strip('|').split('|'))
        p=doc.add_paragraph(clean)
        if i==0 or (len(clean)<24 and ('判决书' in clean or '审理笔录' in clean)):
            p.style='Title';p.alignment=WD_ALIGN_PARAGRAPH.CENTER
        elif clean.startswith('庭后') and len(clean)<24:
            p.style='Heading 1'
            p.paragraph_format.page_break_before=True
        elif clean in {
            '原告庭前书面意见','被告庭前书面意见','法官庭前书面意见',
            '庭前书面诉答交换（非开庭发言）','开庭及争点整理',
            '法庭调查与质证','法庭辩论','最后意见','模拟裁判',
        }:
            p.paragraph_format.first_line_indent=Pt(0)
            p.paragraph_format.keep_with_next=True
        elif len(clean)<50 and (line.startswith('#') or re.match(r'^[一二三四五六七八九十]+[、．]',clean)):
            p.style='Heading 1'
        elif not re.match(r'^(审：|原代：|被代：|模拟法庭测试)',clean):
            p.paragraph_format.first_line_indent=Pt(24)
        if clean in {
            '审理经过','诉辩请求','材料与事实','本院认为','规范与程序结论',
            '判决如下：','判决主文：','费用负担','履行与救济说明',
            '附件　证据与证明责任核对','附件　法律适用说明',
        }:
            p.paragraph_format.keep_with_next=True
        if clean=='附件　证据与证明责任核对':
            in_proof_appendix=True
        if in_proof_appendix and re.match(r'^\d+．',clean):
            p.paragraph_format.keep_with_next=True
        p.paragraph_format.widow_control=True
    doc.core_properties.author='模拟法庭'
    doc.core_properties.title=path.stem
    doc.save(path)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--workspace',required=True)
    p.add_argument('--scenario',default='B0')
    p.add_argument('--output-dir',required=True)
    p.add_argument('--format',choices=['md','docx'],default='md')
    p.add_argument('--font',default='SimSun',help='DOCX字体；宿主应选可渲染的中文字体并逐页检查')
    p.add_argument('--strategy-addendum',help='已实际形成的我方庭后追加原稿；不代写，不改庭前原文')
    p.add_argument('--post-review', help='已实际形成的我方庭后复盘原稿，另交第四份文件；不改策略或判决')
    args=p.parse_args()
    ledger=court.Ledger(args.workspace)
    export=ledger.export(args.scenario,'advisor')
    addendum=Path(args.strategy_addendum).read_text(encoding='utf-8') if args.strategy_addendum else None
    review=Path(args.post_review).read_text(encoding='utf-8') if args.post_review else None
    files,receipt=prepare(export,addendum,review)
    out=Path(args.output_dir)
    out.mkdir(parents=True,exist_ok=True)
    court.require(not list(out.iterdir()), '交付目录须为空，避免混入多余文件或静默覆盖旧稿')
    for name,body in files.items():
        target=out/(name+'.'+args.format)
        if args.format=='md':target.write_text(body+'\n',encoding='utf-8')
        else:docx_file(body,target,args.font)
    receipt['files']={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in out.iterdir()}
    receipt['visual_qa']='DOCX须由宿主另行render并检查全部页，导出成功不等于排版验收。'
    receipt_name = '四部分来源核对-' if review is not None else '三文书来源核对-'
    court.save(Path(args.workspace)/(receipt_name+args.format+'.json'),receipt)
    print(json.dumps({'files':[str(f) for f in out.iterdir()], 'source_bound':True},ensure_ascii=False))

if __name__=='__main__':
    main()
