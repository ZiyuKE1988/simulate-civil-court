#!/usr/bin/env python3
"""Civil-court case ledger. Standard library only; no model calls or substantive rulings."""
import argparse
import contextlib
import copy
import datetime as dt
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import uuid

ROLES = {'plaintiff', 'defendant', 'judge'}
STAGES = ['intake', 'preparation', 'issues', 'evidence', 'debate', 'final', 'decision']
TERMINAL = {'decided', 'procedural', 'settled', 'incomplete', 'out_of_scope'}
KINDS = {'E', 'S', 'I', 'H'}
AUTHORITY_POLICY_VERSION = 2
ADVERSARIAL_PROFILE = 'adversarial_v1'
QUALITY_PROFILE = 'adversarial_v2'
ORDERS_MARKER = '{{ORDERS}}'
REVIEW_CATEGORIES = ('responses', 'legal_basis', 'claim_scope', 'consistency')
SIMULATION_NOTICE = '模拟法庭测试仅供参考'
BASIS_NATURES = {'law', 'legislative_interpretation', 'judicial_interpretation',
                 'administrative_regulation', 'local_regulation',
                 'autonomous_regulation', 'separate_regulation'}
REASONING_NATURES = {'judicial_document', 'departmental_rule', 'local_government_rule',
                     'other_normative_document', 'guiding_case', 'reference_case',
                     'ordinary_case', 'commentary', 'customary_practice'}
CASE_FIELDS = {'case_id', 'user_side', 'as_of', 'claims', 'intake', 'authorities', 'items',
               'simulation_authorizations', 'title', 'fact_period', 'real_procedure', 'limitations', 'evaluation_premises', 'hearing_profile'}
HYPOTHESIS_HASH_EXCLUDED = frozenset({'visible_to', 'sealed_hash', 'sealed_at', 'disclosed_at'})

def hypothesis_hash(item):
    return digest({k: v for k, v in item.items() if k not in HYPOTHESIS_HASH_EXCLUDED})

def integrity_metadata():
    # A fresh specification, never an inventory of visible or private materials.
    return {'hypothesis_hash': {
        'algorithm': 'sha256',
        'serialization': {'format': 'json', 'sort_keys': True, 'ensure_ascii': False,
                          'separators': [',', ':'], 'encoding': 'utf-8',
                          'trailing_newline': False, 'allow_nan': True},
        'excluded_fields': sorted(HYPOTHESIS_HASH_EXCLUDED),
        'stored_hash_field': 'sealed_hash',
        'object_scope': 'complete visible normalized H item after removal of excluded_fields',
        'meaning': 'normalized_object_consistency_only',
        'not_proven': ['historical_existence', 'authenticity', 'author_identity',
                       'legal_effect', 'original_author_preseal_time']}}

class CourtError(ValueError):
    pass

def require(ok, message):
    if not ok:
        raise CourtError(message)

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))

def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()

def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))

def save(path, value):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

def has_text(value):
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list)):
        return any(has_text(v) for v in (value.values() if isinstance(value, dict) else value))
    return False

def party_name(value):
    return {'plaintiff': '原告方', 'defendant': '被告方'}.get(value, value)

def validate_quality_claim(claim):
    for field in ('party', 'against', 'request'):
        require(isinstance(claim.get(field), str) and claim[field].strip(), f'v2请求缺明确{field}')
    for field in ('creditor_name', 'debtor_name'):
        if field in claim:
            require(isinstance(claim[field], str) and claim[field].strip(), f'v2请求显示称谓{field}须为非空文字')
    if 'creditor_members' in claim:
        members = claim['creditor_members']
        require(isinstance(members, list) and len(members) >= 2
                and all(isinstance(name, str) and name.strip() for name in members)
                and len(members) == len(set(members)), 'creditor_members须明确登记至少两名不重复的真实共同请求成员；名单不证明实体共有')
    if 'nonmonetary' in claim:
        require(type(claim['nonmonetary']) is bool, 'nonmonetary须明确为布尔值')
    if claim.get('amount') is not None:
        try:
            value = Decimal(str(claim['amount']))
        except InvalidOperation:
            raise CourtError('v2登记请求金额须为有限非负数或未知null')
        require(value.is_finite() and value >= 0, 'v2登记请求金额须为有限非负数或未知null')

def validate_quality_decision(decision, claims, authorities, public_record=(), items=()):
    """Deterministic bounds only; relevance, legal interpretation and prose need review."""
    if decision['status'] != 'decided':
        for field in ('completed_scope', 'necessary_gaps', 'next_steps'):
            require(has_text(decision.get(field)), f'非实体终态须如实说明{field}')
        return
    text = decision.get('judgment_text')
    require(isinstance(text, str) and text.count(ORDERS_MARKER) == 1,
            'v2判决须恰含一次{{ORDERS}}，主文仅来自orders，不另写第二套主文')
    by_id = {c['id']: c for c in claims}
    orders = decision.get('orders')
    require(isinstance(orders, list) and len(orders) == len(by_id)
            and {o.get('claim_id') for o in orders if isinstance(o, dict)} == set(by_id),
            'v2主文须逐项且唯一覆盖登记请求')
    for order in orders:
        claim = by_id[order['claim_id']]
        require(order.get('request_text') == claim['request'], 'v2主文请求名称须准确匹配登记request，不以技术编号代替')
        require(order.get('result') in {'supported', 'partially_supported', 'not_supported'}, 'v2判项result不合法')
        require(order.get('creditor') == claim['party'] and order.get('debtor') == claim['against'],
                '判项给付主体须与登记请求一致，不新增共同原告独立份额')
        for field, source in (('creditor_name', 'party'), ('debtor_name', 'against')):
            expected = claim.get(field, party_name(claim[source]))
            if field == 'creditor_name' and order.get(field) != expected:
                require(order.get(field) in claim.get('creditor_members', [])
                        and order['result'] in {'supported', 'partially_supported'},
                        '判项显示称谓只能保持原请求方或依法明确为已登记共同成员，不新增第三人或个人请求')
                basis = order.get('recipient_basis')
                require(isinstance(basis, dict) and isinstance(basis.get('reason'), str) and basis['reason'].strip(),
                        '明确成员受领须给recipient_basis.reason，不能把程序共同起诉直接当实体共有或处分')
                citations = basis.get('citations')
                require(isinstance(citations, list) and bool(citations), '成员受领依据须有准确公开材料引文')
                visible = {i['id']: i for i in items if set(i['visible_to']) == ROLES}
                for citation in citations:
                    require(isinstance(citation, dict) and isinstance(citation.get('item_id'), str) and citation['item_id'] in visible
                            and isinstance(citation.get('quote'), str) and bool(citation['quote'].strip())
                            and citation['quote'] in visible[citation['item_id']]['content'],
                            '成员受领依据引用须为本分支已公开材料的准确片段')
                responses = basis.get('response_task_ids')
                statements = {s['task_id']: s for event in public_record for s in event.get('statements', [])}
                require(isinstance(responses, list) and bool(responses)
                        and all(isinstance(t, str) and t in statements for t in responses)
                        and len(responses) == len(set(responses)), '成员受领须定位本分支已公开双方意见任务')
                require({statements[t]['role'] for t in responses} == {'plaintiff', 'defendant'}
                        and all(any(s.get('claim_id') == claim['id'] or claim['id'] in s.get('claim_ids', [])
                                    for s in statements[t].get('submissions', [])) for t in responses),
                        '成员受领须有双方就本请求的实际公开意见；任务存在不证明意见实质充分')
            else:
                require(order.get(field) == expected, '判项须明确保留登记给付对象的显示称谓')
        for field in ('time_limit', 'performance_condition', 'formula', 'performance'):
            if field in order:
                require(isinstance(order[field], str) and order[field].strip(), f'判项{field}须为原法官明确的非空文字')
        if order['result'] == 'not_supported':
            require(order.get('amount') is None or Decimal(str(order['amount'])) == 0,
                    '不支持的判项不能同时命令正数给付')
            require(not order.get('formula'), '不支持的判项不能同时命令公式给付')
            require(not order.get('performance'), '不支持的判项不能同时命令其他履行')
        else:
            forms = [order.get('amount') is not None, has_text(order.get('formula')), has_text(order.get('performance'))]
            require(sum(forms) == 1, '支持请求的金额/公式/非金钱履行须恰选一种，不能静默丢弃并存内容')
            require(not forms[2] or claim.get('nonmonetary') is True, '具体非金钱履行须对应已登记nonmonetary请求')
            if forms[0]:
                value = Decimal(str(order['amount']))
                require(value.is_finite() and value > 0, '支持的确定金钱给付须为正数，不能命令给付零元；抵销与反诉须分别说明而非用零额隐去')
        if order.get('amount') is not None and claim.get('amount') is not None:
            require(Decimal(str(order['amount'])) <= Decimal(str(claim['amount'])), '确定给付金额超出登记请求上限')
    used = decision.get('authority_ids', [])
    analyses = decision.get('authority_analysis')
    require(isinstance(analyses, list) and len(analyses) == len(used)
            and {a.get('authority_id') for a in analyses if isinstance(a, dict)} == set(used),
            '须对每项实际裁判依据逐条提交authority_analysis')
    laws = {a['id']: a for a in authorities}
    for analysis in analyses:
        require(has_text(laws.get(analysis['authority_id'], {}).get('text')), 'v2实际裁判依据须保存完整适用条文text')
        for field in ('application', 'conditions', 'exceptions', 'use'):
            require(has_text(analysis.get(field)), f'法源适用分析缺少{field}')

def render_judgment(decision):
    """Insert the judge's sole structured operative source; never write judicial reasons."""
    text = decision.get('judgment_text')
    require(isinstance(text, str) and text.count(ORDERS_MARKER) == 1, 'v2判决须有唯一主文占位符')
    lines = ['判决主文：']
    for index, order in enumerate(decision['orders'], 1):
        creditor = order.get('creditor_name', party_name(order['creditor']))
        debtor = order.get('debtor_name', party_name(order['debtor']))
        prefix = f'{index}．{order["request_text"]}（请求{order["claim_id"]}）：'
        if order['result'] == 'not_supported':
            body = f'{creditor}对{debtor}的该项请求不予支持。'
        else:
            body = f'{debtor}向{creditor}给付'
            if order.get('amount') is not None:
                body += f'人民币{order["amount"]}元。'
            elif order.get('formula'):
                body += f'，按以下公式计算：{order["formula"]}。'
            else:
                body = f'就{creditor}对{debtor}的该项请求，履行内容：{order["performance"]}。'
            if order['result'] == 'partially_supported':
                body += '该项请求的其余部分不予支持。'
            if order.get('time_limit'):
                body += f'履行期限：{order["time_limit"]}。'
            if order.get('performance_condition'):
                body += f'履行条件：{order["performance_condition"]}。'
        lines.append(prefix + body)
    return text.replace(ORDERS_MARKER, '\n'.join(lines))

def validate_delivery_review(export):
    """Check the accepted receipt binding, not the truth of a model's review."""
    if export.get('hearing_profile') != QUALITY_PROFILE or export['stage'] != 'decided':
        return
    decisions = [e['decision'] for e in export['public_record'] if 'decision' in e]
    require(len(decisions) == 1, 'v2交付须有唯一正式裁判')
    receipt = export.get('content_review')
    require(isinstance(receipt, dict) and receipt.get('status') == 'accepted', 'v2实体交付缺已接纳独立内容复核')
    packet, output = receipt['packet'], receipt['output']
    require(packet.get('scope') == 'decision' and packet.get('candidate_hash') == digest(decisions[0]),
            '交付复核未绑定当前原法官裁判')
    require(digest(packet.get('candidate')) == packet['candidate_hash']
            and digest(packet.get('public_input')) == packet['snapshot_hash'], '交付复核原稿或公开快照内容被改动')
    require(receipt.get('output_hash') == digest(output) and output.get('review_id') == receipt.get('review_id')
            and output.get('candidate_hash') == packet['candidate_hash'] and output.get('snapshot_hash') == packet['snapshot_hash']
            and output.get('reviewer_call_id') == packet['reviewer_call_id']
            and packet['reviewer_call_id'] != packet['author_call_id'], '交付复核绑定或独立调用声明不符')
    checks = output.get('checks', [])
    expected = {(category, claim['id']) for category in REVIEW_CATEGORIES for claim in export['claims']}
    require(len(checks) == len(expected) and {(c.get('category'), c.get('claim_id')) for c in checks} == expected
            and all(c.get('verdict') in {'pass', 'disagreement'} for c in checks), '当前裁判内容复核未通过')
    require(packet['public_input']['claims'] == export['claims']
            and packet['public_input']['authorities'] == export['authorities'], '交付请求或法源与复核快照不一致')
    validate_decision_shape(decisions[0])
    validate_quality_decision(decisions[0], export['claims'], export['authorities'], export['public_record'], export['items'])

def validate_item(item, scenario='B0'):
    for key in ('id', 'kind', 'origin', 'content', 'source', 'visible_to', 'known_to'):
        require(key in item, f'材料缺字段 {key}')
    require(re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', item['id']) is not None, '材料ID不合法')
    require(item['kind'] in KINDS, '材料类型不合法')
    require(isinstance(item['content'], str) and item['content'].strip(), '材料内容不能为空')
    require(isinstance(item['source'], dict) and item['source'].get('locator'), '来源必须含locator')
    require(set(item['visible_to']) <= ROLES, '可见角色不合法')
    require(set(item['known_to']) <= ROLES, '现实知情主体不合法')
    require(bool(item.get('knowledge_basis')), '必须说明知情范围依据')
    if item['kind'] in {'E', 'S'}:
        require(item['origin'] in {'user_input', 'user_document', 'real_record', 'public_report'}, '模型发言不能登记为现实E/S')
    if item['kind'] == 'E':
        require(item['source'].get('actual_file_received') is True, '未实际收到文件不能标E；原件核验状态另记')
    if item['kind'] == 'H':
        require(scenario != 'B0', 'B0不能接收H')
        for key in ('anchor_ids', 'formation_path', 'extra_assumptions', 'purpose', 'weaknesses', 'verification', 'content_conditions'):
            require(bool(item.get(key)), f'H缺少{key}')
        require(item.get('owner') == 'defendant', '默认仅Agent2生成H')
    if item['kind'] == 'I':
        require(bool(item.get('derived_from')), '推论须有来源关系')

def validate_derivations(items):
    by_id = {i['id']: i for i in items}
    done, visiting = set(), set()
    def visit(iid):
        require(iid not in visiting, '来源派生不能成环')
        if iid in done:
            return
        visiting.add(iid)
        item = by_id[iid]
        for dep in item.get('derived_from', []):
            require(dep in by_id, '派生来源不存在')
            visit(dep)
            require(set(item['visible_to']) <= set(by_id[dep]['visible_to']), '派生材料不能绕过来源保密范围')
        visiting.remove(iid)
        done.add(iid)
    for iid in by_id:
        visit(iid)

def validate_decision_shape(decision):
    require(isinstance(decision, dict), '法官decision任务须在输出顶层提供decision对象')
    require(decision.get('status') in TERMINAL, 'decision.status须为decided/procedural/settled/incomplete/out_of_scope')
    require(type(decision.get('completed_opportunities')) is bool, 'completed_opportunities必须是布尔值；详细过程放opportunity_log')
    for order in decision.get('orders', []) if isinstance(decision.get('orders'), list) else []:
        if not isinstance(order, dict) or order.get('amount') is None:
            continue
        value = order['amount']
        require(type(value) in {str, int, float}, '判项amount须为有限非负数值；未知省略或null，公式另列')
        try:
            numeric = Decimal(str(value))
        except (InvalidOperation, ValueError):
            raise CourtError('判项amount须为有限非负数值；未知省略或null，公式另列')
        require(numeric.is_finite() and numeric >= 0, '判项amount须为有限非负数值；未知省略或null，公式另列')

def validate_decision_proof_table(decision):
    """Require a formal proof table for new merits or incomplete decisions.

    This checks placement and populated columns, not legal sufficiency. Keep it
    separate from historical shape checks: prior accepted records stay intact.
    """
    if decision['status'] not in {'decided', 'incomplete'}:
        return
    columns = ('element', 'proposition', 'burden_and_standard', 'materials',
               'parties_positions', 'evaluation', 'gap', 'uncertainty_consequence')
    table = decision.get('proof_table')
    require(isinstance(table, list) and bool(table), '正式裁判须有非空decision.proof_table；顶层辅助表不能替代')

    def has_text(value):
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, dict):
            return any(has_text(child) for child in value.values())
        if isinstance(value, list):
            return any(has_text(child) for child in value)
        return False

    for index, row in enumerate(table):
        require(isinstance(row, dict), f'正式证明表第{index + 1}行须为对象')
        for column in columns:
            require(column in row and has_text(row[column]),
                    f'正式证明表第{index + 1}行缺少有内容的{column}列')

def validate_authority(authority, update=False):
    require(isinstance(authority, dict), '法源登记须为对象')
    fields = ('id', 'title', 'url', 'article', 'verified_at', 'status', 'nature', 'use')
    if update:
        fields += ('applicability', 'text')
    for field in fields:
        require(bool(authority.get(field)), f'法源登记缺少{field}')
    require(isinstance(authority['status'], str) and authority['status'] in {'verified', 'pending'}, '法源核验状态不合法')
    require(isinstance(authority['url'], str) and authority['url'].startswith('https://'), '法源须有可追溯HTTPS链接')
    require(isinstance(authority['nature'], str) and authority['nature'] in BASIS_NATURES | REASONING_NATURES | {'unknown'}, '法源nature性质不受支持，不得默认为法律')
    require(isinstance(authority['use'], str) and authority['use'] in {'basis', 'reasoning'}, '法源use须为basis或reasoning')
    if authority['nature'] not in BASIS_NATURES:
        require(authority['use'] == 'reasoning', '案例、解读及其他非直接依据来源只能用于说理reasoning')
    if authority['nature'] == 'unknown':
        require(authority['status'] == 'pending', '未知性质只能登记为pending，不得默认已核法律')

def validate_references(value, allowed, authorities, claim_ids, scenario, conditions=()):
    """Check explicit references recursively; prose still needs semantic review."""
    found = set()

    def string_ids(values, label):
        require(isinstance(values, list) and all(isinstance(v, str) and v for v in values),
                f'{label}须为非空字符串组成的数组（可为空数组）')
        return values

    def material(iid, active):
        require(isinstance(iid, str) and iid in allowed, '引用不可见或不存在材料')
        item = allowed[iid]
        require(not (scenario == 'B0' and item['kind'] == 'H'), 'H污染B0')
        if item['kind'] == 'H':
            require(scenario in active, '引用H须保留所属情景条件')
        found.add(iid)

    def walk(node, inherited):
        if isinstance(node, list):
            for child in node:
                walk(child, inherited)
            return
        if not isinstance(node, dict):
            return
        active = inherited
        if 'conditional_on' in node:
            active = string_ids(node['conditional_on'], 'conditional_on')
        if 'citations' in node:
            refs = node['citations']
            require(isinstance(refs, list), 'citations须为数组')
            for ref in refs:
                require(isinstance(ref, dict), '引文须为对象')
                ref_active = string_ids(ref['conditional_on'], 'conditional_on') if 'conditional_on' in ref else active
                material(ref.get('item_id'), ref_active)
                quote = ref.get('quote')
                require(isinstance(quote, str) and bool(quote) and quote in allowed[ref['item_id']]['content'],
                        '引用片段不在材料原文')
        if 'item_id' in node:
            material(node['item_id'], active)
            if 'quote' in node:
                quote = node['quote']
                require(isinstance(quote, str) and bool(quote) and
                        quote in allowed[node['item_id']]['content'],
                        '引用片段不在材料原文')
        if 'item_ids' in node:
            for iid in string_ids(node['item_ids'], 'item_ids'):
                material(iid, active)
        if 'authority_ids' in node:
            require(set(string_ids(node['authority_ids'], 'authority_ids')) <= authorities, '引用未登记法律规则')
        if 'claim_id' in node:
            require(isinstance(node['claim_id'], str) and node['claim_id'] in claim_ids, '请求ID不存在')
        if 'claim_ids' in node:
            require(set(string_ids(node['claim_ids'], 'claim_ids')) <= claim_ids, '请求ID不存在')
        for child in node.values():
            walk(child, active)

    walk(value, conditions)
    return found


def validate_formal_output(output, allowed, authorities, claim_ids, scenario):
    found = set()
    for column in ('submissions', 'questions', 'applications'):
        entries = output.get(column, [])
        require(isinstance(entries, list), f'{column}须为数组')
        for entry in entries:
            require(isinstance(entry, dict) or (column in {'questions', 'applications'} and isinstance(entry, str)),
                    f'{column}条目须为对象；questions和applications亦可为字符串')
            found.update(validate_references(entry, allowed, authorities, claim_ids, scenario))
    return found


def validate_authorizations(authorizations):
    require(isinstance(authorizations, list) and
            all(isinstance(value, str) and bool(value.strip()) for value in authorizations),
            'simulation_authorizations须为非空字符串标签数组（可为空数组）')


def validate_formal_declarations(output, role, authorizations):
    """A declared speech category has the same gates in every formal column."""
    validate_authorizations(authorizations)
    def walk(node):
        if isinstance(node, list):
            for child in node:
                walk(child)
        elif isinstance(node, dict):
            if 'kind' in node:
                kind = node['kind']
                require(isinstance(kind, str), '发言性质须为字符串')
                if kind == 'procedural_ruling':
                    require(role == 'judge', '仅法官可作程序处理，其他角色只能申请')
                if kind in {'fact', 'admission'}:
                    require(bool(node.get('citations')), '模型新增事实/自认没有来源')
                if kind in {'admission', 'disposition'}:
                    basis = node.get('authorized_basis')
                    require(isinstance(basis, str) and bool(basis.strip()) and basis in authorizations,
                            '无模拟权限的事实承认/请求处分')
            for child in node.values():
                walk(child)
    for column in ('submissions', 'questions', 'applications'):
        walk(output.get(column, []))


class Ledger:
    def __init__(self, workspace):
        self.root = Path(workspace)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / 'court.sqlite', timeout=20)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS cases (id TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS scenarios (id TEXT PRIMARY KEY, stage TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS items (scenario TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(scenario,id));
        CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, scenario TEXT, kind TEXT, body TEXT NOT NULL, previous_hash TEXT, hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, scenario TEXT, role TEXT, phase TEXT, revision INTEGER, status TEXT, packet TEXT NOT NULL, output TEXT, output_hash TEXT);
        CREATE TABLE IF NOT EXISTS reviews (id TEXT PRIMARY KEY, scenario TEXT, scope TEXT, task TEXT, revision INTEGER, status TEXT, packet TEXT NOT NULL, output TEXT, output_hash TEXT);
        CREATE TABLE IF NOT EXISTS keys (key TEXT PRIMARY KEY, request_hash TEXT NOT NULL, result TEXT NOT NULL);
        ''')

    @contextlib.contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _once(self, key, request, operation):
        require(bool(key), '写入必须有幂等标识')
        with self.transaction():
            old = self.db.execute('SELECT * FROM keys WHERE key=?', (key,)).fetchone()
            h = digest(request)
            if old:
                require(old['request_hash'] == h, '同一幂等标识不能重用于不同请求')
                return json.loads(old['result'])
            existing_case = self.db.execute('SELECT body FROM cases LIMIT 1').fetchone()
            if existing_case:
                require(json.loads(existing_case['body']).get('authority_policy_version', 1) == AUTHORITY_POLICY_VERSION,
                        '历史策略案卷只读保留；新版运行须核对输入后新建工作区，不能静默升级旧任务或裁判')
            result = operation()
            self.db.execute('INSERT INTO keys VALUES (?,?,?)', (key, h, canonical(result)))
            return result

    def _event(self, scenario, kind, body):
        old = self.db.execute('SELECT hash FROM events ORDER BY seq DESC LIMIT 1').fetchone()
        previous = old['hash'] if old else ''
        event = {'scenario': scenario, 'kind': kind, 'body': body, 'at': now()}
        event['previous_hash'] = previous
        h = digest(event)
        # Hash includes timestamp as part of stored body; all entries form one workspace chain.
        self.db.execute('INSERT INTO events(scenario,kind,body,previous_hash,hash) VALUES (?,?,?,?,?)',
                        (scenario, kind, canonical(event), previous, h))

    def case(self):
        row = self.db.execute('SELECT body FROM cases').fetchone()
        require(row is not None, '尚未初始化案卷')
        return json.loads(row['body'])

    def scenario(self, sid):
        row = self.db.execute('SELECT * FROM scenarios WHERE id=?', (sid,)).fetchone()
        require(row is not None, '情景不存在')
        return dict(row)

    def initialize(self, data, key):
        def op():
            require(self.db.execute('SELECT COUNT(*) FROM cases').fetchone()[0] == 0, '工作区已有案件')
            for field in ('case_id', 'user_side', 'as_of', 'claims', 'intake', 'items', 'authorities'):
                require(field in data, f'案件缺字段 {field}')
            require(set(data) <= CASE_FIELDS, '案件含未允许元数据；私密内容应登记为受限材料')
            require(data['user_side'] in {'plaintiff', 'defendant'}, 'user_side不合法')
            if 'hearing_profile' in data:
                require(data['hearing_profile'] in {ADVERSARIAL_PROFILE, QUALITY_PROFILE}, '不支持的hearing_profile')
            validate_authorizations(data.get('simulation_authorizations', []))
            require(data['claims'], '至少登记一个请求')
            require(len({x['id'] for x in data['claims']}) == len(data['claims']), '请求ID重复')
            if data.get('hearing_profile') == QUALITY_PROFILE:
                for claim in data['claims']:
                    validate_quality_claim(claim)
            require(len({x['id'] for x in data['items']}) == len(data['items']), '材料ID重复')
            require(len({a['id'] for a in data['authorities']}) == len(data['authorities']), '法源ID重复')
            for authority in data['authorities']:
                validate_authority(authority)
            for item in data['items']:
                validate_item(item)
            validate_derivations(data['items'])
            for item in data['items']:
                for source in item.get('derived_from', []):
                    require(source in {x['id'] for x in data['items']}, '推论来源不存在')
            body = copy.deepcopy(data)
            body.pop('items')
            body['authority_policy_version'] = AUTHORITY_POLICY_VERSION
            self.db.execute('INSERT INTO cases VALUES (?,?)', (data['case_id'], canonical(body)))
            self.db.execute('INSERT INTO scenarios VALUES (?,?,?,?)', ('B0', 'intake', 0, canonical({'parent': None, 'frozen_inputs': digest(data)})))
            for item in data['items']:
                self.db.execute('INSERT INTO items VALUES (?,?,?)', ('B0', item['id'], canonical(item)))
            self._event('B0', 'initialize', {'case_id': data['case_id'], 'input_hash': digest(data),
                                            'authority_policy_version': AUTHORITY_POLICY_VERSION})
            return {'case_id': data['case_id'], 'scenario': 'B0', 'revision': 0}
        return self._once(key, {'initialize': data}, op)

    def items(self, sid, role=None):
        rows = self.db.execute('SELECT body FROM items WHERE scenario=? ORDER BY id', (sid,)).fetchall()
        values = [json.loads(r['body']) for r in rows]
        return [i for i in values if role is None or role in i['visible_to']]

    def read_item(self, sid, role, iid):
        require(role in ROLES, '角色不合法')
        item = next((i for i in self.items(sid) if i['id'] == iid), None)
        historical = self.case().get('authority_policy_version', 1) != AUTHORITY_POLICY_VERSION
        if item is None or role not in item['visible_to']:
            if not historical:
                with self.transaction():
                    self._event(sid, 'read_denied', {'role': role, 'item_id': iid})
            raise CourtError('拒绝：材料不在该角色可见范围')
        if not historical:
            with self.transaction():
                self._event(sid, 'read_allowed', {'role': role, 'item_id': iid, 'item_hash': digest(item)})
        return item

    def fork(self, sid, hypotheses, key, evaluation_premises=None):
        def op():
            require(re.fullmatch(r'H[A-Za-z0-9_-]+', sid) is not None, '分支ID须以H开头')
            base = self.scenario('B0')
            require(not self.db.execute('SELECT 1 FROM scenarios WHERE id=?', (sid,)).fetchone(), '分支已存在')
            base_items = self.items('B0')
            existing = {i['id'] for i in base_items}
            defendant_knows = {i['id'] for i in base_items if 'defendant' in i['visible_to']}
            require(bool(hypotheses), 'H分支须有假设卡')
            for h in hypotheses:
                validate_item(h, sid)
                require(h['kind'] == 'H' and h['id'] not in existing, 'H类型或编号冲突')
                require(set(h['anchor_ids']) <= existing, 'H锚点必须来自冻结基线')
                require(set(h['anchor_ids']) <= defendant_knows, 'H不得锚定被告不可见的私密材料')
                require(set(h['visible_to']) <= {'defendant'}, '未出示H仅被告可见')
                h = copy.deepcopy(h)
                h['sealed_hash'] = hypothesis_hash(h)
                h['sealed_at'] = now()
                self.db.execute('INSERT INTO items VALUES (?,?,?)', (sid, h['id'], canonical(h)))
            for item in base_items:
                self.db.execute('INSERT INTO items VALUES (?,?,?)', (sid, item['id'], canonical(item)))
            body = {'parent': 'B0', 'parent_revision': base['revision'], 'hypothesis_ids': [h['id'] for h in hypotheses],
                    'claims': json.loads(base['body']).get('claims', self.case()['claims']),
                    'authorities': json.loads(base['body']).get('authorities', self.case()['authorities'])}
            premises = evaluation_premises if evaluation_premises is not None else json.loads(base['body']).get('evaluation_premises', self.case().get('evaluation_premises'))
            if premises is not None:
                require(isinstance(premises, dict) and bool(premises), '共同资料评价框架须为非空对象')
                body['evaluation_premises'] = premises
                body['evaluation_premises_hash'] = digest(premises)
            self.db.execute('INSERT INTO scenarios VALUES (?,?,?,?)', (sid, 'intake', 0, canonical(body)))
            self._event(sid, 'fork', body)
            return {'scenario': sid, 'hypothesis_ids': body['hypothesis_ids']}
        request = {'fork': sid, 'hypotheses': hypotheses}
        if evaluation_premises is not None:
            request['evaluation_premises'] = evaluation_premises
        return self._once(key, request, op)

    def disclose(self, sid, iid, key):
        def op():
            s = self.scenario(sid)
            require(s['stage'] not in TERMINAL, '已结束分支不能新增披露')
            row = self.db.execute('SELECT body FROM items WHERE scenario=? AND id=?', (sid, iid)).fetchone()
            require(row is not None, '材料不存在')
            item = json.loads(row['body'])
            for dependency in item.get('derived_from', []):
                dep = next(i for i in self.items(sid) if i['id'] == dependency)
                require(set(dep['visible_to']) == ROLES, '披露派生材料前须先处理其受限来源')
            item['visible_to'] = sorted(ROLES)
            item['disclosed_at'] = now()
            self.db.execute('UPDATE items SET body=? WHERE scenario=? AND id=?', (canonical(item), sid, iid))
            body = json.loads(s['body'])
            target = s['stage']
            if STAGES.index(s['stage']) >= STAGES.index('evidence'):
                target = 'evidence'
                body['opportunity_epoch'] = s['revision'] + 1
            self.db.execute('UPDATE scenarios SET stage=?,body=?,revision=revision+1 WHERE id=?', (target, canonical(body), sid))
            self._event(sid, 'disclose', {'item_id': iid, 'kind': item['kind']})
            return {'disclosed': iid}
        return self._once(key, {'disclose': [sid, iid]}, op)

    def advance(self, sid, target, checklist, key):
        def op():
            s = self.scenario(sid)
            require(s['stage'] not in TERMINAL, '终结状态不能推进；重演须新运行')
            if target in TERMINAL:
                require(target not in {'decided', 'settled'}, '裁判/和解通过专门完成命令提交')
                require(bool(checklist.get('reason')), '中断/程序终结须说明理由')
                if self._quality():
                    for field in ('completed_scope', 'necessary_gaps', 'next_steps'):
                        require(has_text(checklist.get(field)), f'v2状态说明缺少{field}')
            else:
                require(target in STAGES and STAGES.index(target) == STAGES.index(s['stage']) + 1, '不能跳过阶段')
                if target == 'preparation':
                    intake = self.case()['intake']
                    for field in ('scope', 'jurisdiction', 'arbitration', 'prior_proceedings', 'deadlines'):
                        require(field in intake and intake[field].get('status') in {'verified', 'conditional', 'unknown', 'out_of_scope'}, f'接案缺少{field}状态')
                        require(bool(intake[field].get('reason')), f'接案{field}须有说明')
                    require(all(v.get('status') != 'out_of_scope' for v in intake.values()), '超范围不能进入完整庭审')
                    require(checklist.get('conditional_scope_acknowledged') is True, '须明确记录未知程序前提')
                if target == 'issues':
                    require(checklist.get('preparations_exchanged') is True, '准备结果尚未交换')
                    require(self._phase_roles(sid, 'preparation') == {'plaintiff', 'defendant'}, '须有真实双边准备交换事件')
                if target == 'evidence':
                    require('judge' in self._phase_roles(sid, 'issues'), '法官尚未整理争点')
                if target in {'debate', 'final', 'decision'}:
                    require(checklist.get('response_opportunities_complete') is True, '必要回应机会未完成')
                    previous_phase = {'debate': 'evidence', 'final': 'debate', 'decision': 'final'}[target]
                    require({'plaintiff', 'defendant'} <= self._phase_roles(sid, previous_phase), f'{previous_phase}缺少双方实际发言')
                    if self._adversarial() and previous_phase in {'evidence', 'debate'}:
                        self._require_adversarial_closure(sid, previous_phase)
                        if self._quality():
                            self._require_content_review(sid, previous_phase)
            self.db.execute('UPDATE scenarios SET stage=?,revision=revision+1 WHERE id=?', (target, sid))
            self._event(sid, 'advance', {'from': s['stage'], 'to': target, 'checklist': checklist})
            return {'scenario': sid, 'stage': target}
        return self._once(key, {'advance': [sid, target, checklist]}, op)

    def _phase_roles(self, sid, phase):
        epoch = json.loads(self.scenario(sid)['body']).get('opportunity_epoch', 0)
        return {r['role'] for r in self.db.execute('SELECT role FROM tasks WHERE scenario=? AND phase=? AND status=\'published\' AND revision>=?', (sid, phase, epoch))}

    def _adversarial(self):
        # Opt in only: do not reinterpret or certify previously accepted runs.
        return self.case().get('hearing_profile') in {ADVERSARIAL_PROFILE, QUALITY_PROFILE}

    def _quality(self):
        return self.case().get('hearing_profile') == QUALITY_PROFILE

    @staticmethod
    def _published_statements(record):
        return [statement for event in record for statement in event.get('statements', [])]

    def _validate_adversarial_output(self, packet, output):
        if packet['case'].get('hearing_profile') not in {ADVERSARIAL_PROFILE, QUALITY_PROFILE}:
            return
        targets = output.get('responds_to')
        require(isinstance(targets, list) and all(isinstance(t, str) and t for t in targets)
                and len(targets) == len(set(targets)), 'responds_to须为不重复的真实已公开任务ID数组')
        visible = {s['task_id']: s for s in self._published_statements(packet['public_record'])}
        for target in targets:
            require(target in visible, 'responds_to只能指向本packet中实际已公开的任务')
            target_role = visible[target]['role']
            require(target_role != packet['role'], 'responds_to不能以本方发言冒充对方回应')
        if packet['phase'] == 'preparation' and packet['role'] in {'plaintiff', 'defendant'}:
            strategy = output.get('pretrial_strategy')
            require(isinstance(strategy, str) and bool(strategy.strip()), '准备阶段须封存非空pretrial_strategy')
        elif 'pretrial_strategy' in output:
            raise CourtError('pretrial_strategy只能在双方庭前准备任务封存，不得庭后补写')
        if 'hearing_closure' in output:
            closure = output['hearing_closure']
            require(packet['role'] == 'judge' and packet['phase'] in {'evidence', 'debate'}, '仅法官可在证据/辩论阶段提交hearing_closure')
            require(isinstance(closure, dict) and isinstance(closure.get('summary'), str)
                    and bool(closure['summary'].strip()) and type(closure.get('ready')) is bool,
                    'hearing_closure须有非空summary及布尔ready')
            require(any(s.get('kind') == 'procedural_ruling' for s in output['submissions']),
                    '法官闭合须有真实procedural_ruling正式发言')
        if packet['phase'] == 'decision' and packet['role'] == 'judge' and output['decision']['status'] == 'decided':
            text = output['decision'].get('judgment_text')
            require(isinstance(text, str) and text.rstrip().endswith(SIMULATION_NOTICE)
                    and bool(text.rstrip()[:-len(SIMULATION_NOTICE)].strip()),
                    '实体裁判须由法官提交非空judgment_text，末句为模拟法庭测试仅供参考')
        if packet['case'].get('hearing_profile') == QUALITY_PROFILE and packet['role'] == 'judge':
            require(isinstance(output.get('author_call_id'), str) and output['author_call_id'].strip(),
                    'v2法官输出须绑定宿主记录的实际author_call_id；字段本身不认证作者')
            if packet['phase'] == 'decision':
                validate_quality_decision(output['decision'], packet['case']['claims'], packet['case']['authorities'],
                                          packet['public_record'], packet['items'])

    def _require_adversarial_closure(self, sid, phase):
        epoch = json.loads(self.scenario(sid)['body']).get('opportunity_epoch', 0)
        rows = self.db.execute("SELECT id,role,output FROM tasks WHERE scenario=? AND phase=? AND status='published' AND revision>=?",
                               (sid, phase, epoch)).fetchall()
        by_id = {r['id']: r for r in rows}
        for role, opposite in [('plaintiff', 'defendant'), ('defendant', 'plaintiff')]:
            require(any(r['role'] == role and any(t in by_id and by_id[t]['role'] == opposite
                        for t in json.loads(r['output']).get('responds_to', [])) for r in rows),
                    f'{phase}缺少{role}针对本阶段对方的实际回应任务')
        statements = [s for e in self.public_record(sid) if e.get('phase') == phase
                      for s in e.get('statements', [])]
        last = statements[-1] if statements else {}
        require(last.get('task_id') in by_id and last.get('role') == 'judge', '阶段最后须为本轮法官闭合')
        output = json.loads(by_id[last['task_id']]['output'])
        packet = json.loads(self.db.execute('SELECT packet FROM tasks WHERE id=?', (last['task_id'],)).fetchone()['packet'])
        self._validate_adversarial_output(packet, output)
        require(output.get('hearing_closure', {}).get('ready') is True, '法官尚未明确闭合本阶段回应及未决事项')

    def _review_candidate(self, tid):
        task = self.db.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
        require(task is not None and task['role'] == 'judge', '内容复核须绑定原法官任务')
        scenario = self.scenario(task['scenario'])
        scope = task['phase']
        require(self._quality() and scope in {'evidence', 'debate', 'decision'} and scenario['stage'] == scope,
                '仅v2当前调查/辩论闭合或待发布裁判可申请内容复核')
        output = json.loads(task['output']) if task['output'] else {}
        if scope == 'decision':
            require(task['status'] == 'staged' and task['revision'] == scenario['revision'], '裁判复核须绑定当前已接纳未发布原稿')
            candidate = output['decision']
        else:
            require(task['status'] == 'published', '阶段复核须在法官实际公开闭合后进行')
            self._require_adversarial_closure(task['scenario'], scope)
            statements = [s for e in self.public_record(task['scenario']) if e.get('phase') == scope for s in e.get('statements', [])]
            require(statements[-1]['task_id'] == tid, '阶段复核只能绑定最后实际法官闭合')
            candidate = self.formal(output, True)
        case = self.case()
        body = json.loads(scenario['body'])
        public = {'case_id': case['case_id'], 'scenario_id': task['scenario'], 'revision': scenario['revision'],
                  'claims': body.get('claims', case['claims']), 'authorities': body.get('authorities', case['authorities']),
                  'items': [i for i in self.items(task['scenario']) if set(i['visible_to']) == ROLES],
                  'public_record': self.public_record(task['scenario']),
                  'evaluation_premises': body.get('evaluation_premises', case.get('evaluation_premises'))}
        return task, scenario, output, candidate, public

    def _review_block_counts(self, sid, scope):
        counts = {}
        for row in self.db.execute("SELECT output FROM reviews WHERE scenario=? AND scope=? AND status='accepted'", (sid, scope)):
            for check in json.loads(row['output'])['checks']:
                if check['verdict'] == 'block':
                    key = (check['category'], check['claim_id'])
                    counts[key] = counts.get(key, 0) + 1
        return counts

    def review_task(self, tid, reviewer_call_id, key):
        """Freeze a public-only review packet; the trusted host must make the actual independent call."""
        def op():
            task, scenario, output, candidate, public = self._review_candidate(tid)
            require(isinstance(reviewer_call_id, str) and reviewer_call_id.strip()
                    and reviewer_call_id != output.get('author_call_id'), '复核须记录不同于原法官的独立reviewer_call_id')
            require(all(n < 3 for n in self._review_block_counts(task['scenario'], task['phase']).values()),
                    '同类问题两轮返工仍未通过；本轮只能如实保留incomplete，不能循环到一致')
            require(not self.db.execute('SELECT 1 FROM reviews WHERE task=? AND revision=?', (tid, scenario['revision'])).fetchone(),
                    '同一原稿及公开快照已有复核；不得换复核者反复刷通过')
            rid = 'R-' + uuid.uuid4().hex[:16]
            packet = {'review_id': rid, 'scope': task['phase'], 'task_id': tid, 'scenario_id': task['scenario'],
                      'revision': scenario['revision'], 'reviewer_call_id': reviewer_call_id,
                      'author_call_id': output['author_call_id'], 'candidate': candidate, 'candidate_hash': digest(candidate),
                      'public_input': public, 'snapshot_hash': digest(public),
                      'required_categories': list(REVIEW_CATEGORIES) if task['phase'] == 'decision' else ['responses'],
                      'constraints': ['只审公开输入和原稿，不能读取私有策略或其他分支',
                                      '逐请求核实关键回应；尚未涉及或依法无需重复须说明理由',
                                      '核实际法源条件、请求边界及理由与主文一致性，只报告可定位问题，不代改判',
                                      '合理裁量分歧标disagreement而非block；字段和调用ID不认证法律正确或真实身份']}
            self.db.execute('INSERT INTO reviews(id,scenario,scope,task,revision,status,packet) VALUES (?,?,?,?,?,?,?)',
                            (rid, task['scenario'], task['phase'], tid, scenario['revision'], 'pending', canonical(packet)))
            self._event(task['scenario'], 'content_review_dispatched', {'review_id': rid, 'task_id': tid,
                        'scope': task['phase'], 'reviewer_call_id': reviewer_call_id, 'packet_hash': digest(packet)})
            return packet
        return self._once(key, {'review_task': [tid, reviewer_call_id]}, op)

    @staticmethod
    def _validate_review_citation(citation, packet):
        require(isinstance(citation, dict), '复核引文须为对象')
        sources = {'item_id', 'authority_id', 'task_id', 'claim_id', 'decision_path'}
        kinds = set(citation) & sources
        require(len(kinds) == 1 and set(citation) <= sources | {'quote'}, '复核引文须准确选择一个受控来源')
        kind = next(iter(kinds))
        identifier = citation[kind]
        public = packet['public_input']
        if kind == 'decision_path':
            require(packet['scope'] == 'decision' and isinstance(identifier, str) and identifier.startswith('/'), '裁判引文须用存在的JSON指针')
            value = packet['candidate']
            try:
                for part in identifier.split('/')[1:]:
                    part = part.replace('~1', '/').replace('~0', '~')
                    value = value[int(part)] if isinstance(value, list) else value[part]
            except (KeyError, IndexError, ValueError, TypeError):
                raise CourtError('复核裁判路径不存在')
        else:
            if kind == 'task_id':
                available = {s['task_id']: s for e in public['public_record'] for s in e.get('statements', [])}
                value = available.get(identifier)
            else:
                field = {'item_id': 'items', 'authority_id': 'authorities', 'claim_id': 'claims'}[kind]
                value = next((v for v in public[field] if v['id'] == identifier), None)
                if value is not None and kind in {'item_id', 'authority_id'}:
                    value = value.get('content' if kind == 'item_id' else 'text')
            require(value is not None, '复核引用了不可见或不存在的来源/法条正文')
        text = value if isinstance(value, str) else canonical(value)
        require(isinstance(citation.get('quote'), str) and bool(citation['quote'].strip()) and citation['quote'] in text,
                '复核引文不在对应原文；不能用任意locator或套话放行')

    def review_accept(self, rid, output, key):
        def op():
            row = self.db.execute('SELECT * FROM reviews WHERE id=?', (rid,)).fetchone()
            require(row is not None and row['status'] == 'pending', '复核不存在或已接纳')
            packet = json.loads(row['packet'])
            task, scenario, original, candidate, public = self._review_candidate(row['task'])
            require(scenario['revision'] == row['revision'] and digest(candidate) == packet['candidate_hash']
                    and digest(public) == packet['snapshot_hash'], '原稿/公开案卷已变化，旧复核不得写回')
            fields = {'review_id', 'reviewer_call_id', 'candidate_hash', 'snapshot_hash', 'checks'}
            require(isinstance(output, dict) and set(output) == fields, '复核只能提交检查意见，不能改写判决或添加替代判项')
            for field in fields - {'checks'}:
                require(output[field] == packet[field], f'复核{field}未与原输入绑定')
            checks = output['checks']
            claim_ids = {c['id'] for c in public['claims']}
            expected = {(category, claim) for category in packet['required_categories'] for claim in claim_ids}
            require(isinstance(checks, list) and len(checks) == len(expected), '复核须逐请求覆盖本阶段全部检查维度')
            seen = set()
            for check in checks:
                require(isinstance(check, dict) and set(check) == {'category', 'claim_id', 'verdict', 'analysis', 'citations'}, '复核检查字段不合法')
                pair = (check['category'], check['claim_id'])
                require(pair in expected and pair not in seen, '复核检查遗漏、重复或引用未登记请求')
                seen.add(pair)
                require(check['verdict'] in {'pass', 'block', 'disagreement'}, '复核verdict须为pass/block/disagreement')
                require(isinstance(check['analysis'], str) and check['analysis'].strip()
                        and check['analysis'].strip(' 。；，.!;') not in {'通过', '无问题', '同前', '无补充'}, '复核须给具体分析，不能只填通过或无问题')
                require(isinstance(check['citations'], list) and bool(check['citations']), '每项复核须引用实际原文')
                for citation in check['citations']:
                    self._validate_review_citation(citation, packet)
            self.db.execute("UPDATE reviews SET status='accepted',output=?,output_hash=? WHERE id=?", (canonical(output), digest(output), rid))
            counts = self._review_block_counts(row['scenario'], row['scope'])
            blocked = [{'category': c['category'], 'claim_id': c['claim_id'],
                        'reworks_remaining': max(0, 3 - counts[(c['category'], c['claim_id'])])}
                       for c in checks if c['verdict'] == 'block']
            self._event(row['scenario'], 'content_review_accepted', {'review_id': rid, 'task_id': row['task'],
                        'scope': row['scope'], 'output_hash': digest(output), 'blocked': blocked,
                        'boundary': '接纳实际复核意见；不是程序自动理解全部语义或认证调用者身份'})
            return {'review_id': rid, 'status': 'accepted', 'qualified': not blocked, 'blocked': blocked}
        return self._once(key, {'review_accept': [rid, output]}, op)

    def _require_content_review(self, sid, scope, tid=None):
        row = self.db.execute("SELECT * FROM reviews WHERE scenario=? AND scope=? AND status='accepted' ORDER BY rowid DESC LIMIT 1", (sid, scope)).fetchone()
        require(row is not None and (tid is None or row['task'] == tid), '缺少当前原稿的独立内容复核')
        packet, output = json.loads(row['packet']), json.loads(row['output'])
        task, scenario, original, candidate, public = self._review_candidate(row['task'])
        require(scenario['revision'] == row['revision'] and packet['candidate_hash'] == digest(candidate)
                and packet['snapshot_hash'] == digest(public), '内容复核已过期，须按当前公开快照重新核查')
        require(all(c['verdict'] != 'block' for c in output['checks']), '独立内容复核有未解决阻断；须由原作者补答/修正或保留未完成')
        return {'review_id': row['id'], 'status': row['status'], 'packet': packet, 'output': output, 'output_hash': row['output_hash']}

    def reopen(self, sid, target, reason, key):
        def op():
            scenario = self.scenario(sid)
            require(self._quality() and scenario['stage'] == 'decision' and target in {'evidence', 'debate'}, '仅v2未发布裁判可恢复必要调查/辩论')
            require(isinstance(reason, str) and reason.strip(), '恢复程序须说明新意见的必要性，不代改实体结论')
            body = json.loads(scenario['body'])
            body['opportunity_epoch'] = scenario['revision'] + 1
            self.db.execute("UPDATE tasks SET status='cancelled' WHERE scenario=? AND status IN ('pending','staged')", (sid,))
            self.db.execute('UPDATE scenarios SET stage=?,revision=revision+1,body=? WHERE id=?', (target, canonical(body), sid))
            self._event(sid, 'reopen', {'from': 'decision', 'to': target, 'reason': reason,
                                      'boundary': '保留全部旧稿和复核；恢复必要意见机会，不由主控改判'})
            return {'scenario': sid, 'stage': target, 'revision': scenario['revision'] + 1}
        return self._once(key, {'reopen': [sid, target, reason]}, op)

    def _pretrial_strategies(self, sid, role, include_staged=False):
        if role not in {'plaintiff', 'defendant'}:
            return []
        values = []
        statuses = ('published', 'staged') if include_staged else ('published',)
        for row in self.db.execute("SELECT id,role,revision,status,output,output_hash FROM tasks WHERE scenario=? AND role=? AND phase='preparation' AND status IN (%s) ORDER BY rowid" % ','.join('?' for _ in statuses), (sid, role, *statuses)):
            output = json.loads(row['output'])
            if 'pretrial_strategy' in output:
                strategy = {'task_id': row['id'], 'role': row['role'], 'revision': row['revision'],
                            'strategy': output['pretrial_strategy'], 'output_hash': row['output_hash'],
                            'strategy_hash': digest(output['pretrial_strategy'])}
                # Status describes terminal delivery; preserve existing hearing packets.
                if include_staged:
                    strategy['publication_status'] = row['status']
                values.append(strategy)
        return values

    def supplement(self, sid, item, reason, key):
        """Append actual newly received material; no overwriting and no hidden H conversion."""
        def op():
            s = self.scenario(sid)
            require(s['stage'] not in TERMINAL, '已结束请建立新案件版本重演')
            validate_item(item, sid)
            require(item['kind'] in {'E', 'S', 'I'}, '新的H只能另开分支')
            require(bool(reason), '补证/纠错须说明理由')
            require(not self.db.execute('SELECT 1 FROM items WHERE scenario=? AND id=?', (sid, item['id'])).fetchone(), '不能覆盖旧材料；新编号关联原材料')
            sources = {i['id'] for i in self.items(sid)}
            require(set(item.get('derived_from', [])) <= sources, '派生来源不存在')
            validate_derivations(self.items(sid) + [item])
            self.db.execute('INSERT INTO items VALUES (?,?,?)', (sid, item['id'], canonical(item)))
            # Later material reopens investigation; it never supplies fictitious investigation results.
            target = 'evidence' if STAGES.index(s['stage']) >= STAGES.index('evidence') else s['stage']
            body = json.loads(s['body'])
            if target == 'evidence':
                body['opportunity_epoch'] = s['revision'] + 1
            self.db.execute('UPDATE scenarios SET stage=?,revision=revision+1,body=? WHERE id=?', (target, canonical(body), sid))
            self._event(sid, 'supplement', {'item_id': item['id'], 'reason': reason, 'previous_stage': s['stage'], 'reopened_stage': target})
            return {'added': item['id'], 'stage': target}
        return self._once(key, {'supplement': [sid, item, reason]}, op)

    def add_claim(self, sid, claim, procedural_reason, key):
        """Record a judicially reviewed additional/counterclaim, not a fabricated underlying fact."""
        def op():
            s = self.scenario(sid)
            require(s['stage'] in {'preparation', 'issues', 'evidence', 'debate'}, '增加/反诉须在适用时点处理，终结后不能直接追加')
            for field in ('id', 'party', 'request', 'basis_item_ids'):
                require(field in claim, f'请求缺少{field}')
            require(claim['party'] in {'plaintiff', 'defendant'}, '提出方不合法')
            if self._quality():
                validate_quality_claim(claim)
            require(bool(procedural_reason), '须有受理/合并审理的程序理由')
            require(set(claim['basis_item_ids']) <= {i['id'] for i in self.items(sid)}, '请求事实依据材料不存在')
            require(set(claim['basis_item_ids']) <= {i['id'] for i in self.items(sid, claim['party'])}, '请求不得引用提出方不可见材料')
            body = json.loads(s['body'])
            claims = body.get('claims', self.case()['claims'])
            require(claim['id'] not in {c['id'] for c in claims}, '请求ID重复')
            body['claims'] = claims + [claim]
            target = 'evidence' if STAGES.index(s['stage']) >= STAGES.index('evidence') else s['stage']
            if target == 'evidence':
                body['opportunity_epoch'] = s['revision'] + 1
            self.db.execute('UPDATE scenarios SET body=?,revision=revision+1,stage=? WHERE id=?', (canonical(body), target, sid))
            self._event(sid, 'claim_added', {'claim': claim, 'procedural_reason': procedural_reason, 'requires_response': True})
            return {'added_claim': claim['id'], 'stage': target}
        return self._once(key, {'add_claim': [sid, claim, procedural_reason]}, op)

    def public_record(self, sid):
        values = []
        for r in self.db.execute('SELECT body FROM events WHERE scenario=? AND kind IN (\'exchange\',\'hearing\',\'decision\',\'authority_updated\',\'reopen\') ORDER BY seq', (sid,)):
            values.append(json.loads(r['body'])['body'])
        return values

    def register_authority(self, sid, authority, reason, key):
        """Publish verified new legal material in this scenario, preserving old task snapshots."""
        def op():
            s = self.scenario(sid)
            require(s['stage'] not in TERMINAL, '终结后新增法源须重演，不回写已完成裁判')
            validate_authority(authority, update=True)
            require(bool(reason), '补充法源须说明原因')
            body = json.loads(s['body'])
            laws = body.get('authorities', self.case()['authorities'])
            old = next((a for a in laws if a['id'] == authority['id']), None)
            body['authorities'] = [a for a in laws if a['id'] != authority['id']] + [authority]
            target = s['stage']
            if STAGES.index(s['stage']) >= STAGES.index('evidence'):
                target = 'evidence'
                body['opportunity_epoch'] = s['revision'] + 1
            self.db.execute('UPDATE scenarios SET body=?,stage=?,revision=revision+1 WHERE id=?', (canonical(body), target, sid))
            self._event(sid, 'authority_updated', {'authority': authority, 'previous_authority': old, 'reason': reason, 'requires_response': True})
            return {'authority_id': authority['id'], 'scenario': sid, 'stage': target, 'new_revision': s['revision'] + 1}
        return self._once(key, {'register_authority': [sid, authority, reason]}, op)

    def task(self, sid, role, phase, key):
        def op():
            require(role in ROLES, '角色不合法')
            s = self.scenario(sid)
            require(s['stage'] not in TERMINAL and s['stage'] != 'intake', '此状态不能派发庭审任务')
            require(phase == s['stage'], '任务阶段与当前状态不一致')
            if self._adversarial():
                require(phase != 'preparation' or role in {'plaintiff', 'defendant'}, '准备阶段仅派双方任务')
                require(phase != 'decision' or role == 'judge', '裁判阶段仅派法官任务')
                if phase == 'preparation':
                    require(not self.db.execute("SELECT 1 FROM tasks WHERE scenario=? AND role=? AND phase='preparation' AND status IN ('staged','published')", (sid, role)).fetchone(),
                            '本方庭前策略已封存；不得重派改写，未公开稿需先取消')
            tid = 'T-' + uuid.uuid4().hex[:16]
            c = self.case()
            c['claims'] = json.loads(s['body']).get('claims', c['claims'])
            c['authorities'] = json.loads(s['body']).get('authorities', c['authorities'])
            premises = json.loads(s['body']).get('evaluation_premises', c.get('evaluation_premises'))
            if premises is not None:
                c['evaluation_premises'] = premises
            # Packet contains only case-level public metadata and explicitly authorized items.
            packet = {'task_id': tid, 'role': role, 'scenario_id': sid, 'revision': s['revision'], 'phase': phase,
                      'authority_policy_version': c['authority_policy_version'],
                      'case': {k: v for k, v in c.items() if k in CASE_FIELDS - {'items', 'user_side'}},
                      'items': self.items(sid, role), 'public_record': self.public_record(sid),
                      'constraints': ['模型发言不是现实S', '不得访问材料包外文件或目标裁判', '不得把H带入B0', '未知保持未知', '只能引用获准材料']}
            if premises is not None:
                packet['evaluation_premises_hash'] = digest(premises)
                packet['constraints'].append('共同评价框架冻结；不得自行假设原件已核验。不同前提须另开明示条件运行，不进入本判项')
            if self._adversarial() and role in {'plaintiff', 'defendant'}:
                packet['my_pretrial_strategies'] = self._pretrial_strategies(sid, role)
            self.db.execute('INSERT INTO tasks(id,scenario,role,phase,revision,status,packet) VALUES (?,?,?,?,?,?,?)',
                            (tid, sid, role, phase, s['revision'], 'pending', canonical(packet)))
            self._event(sid, 'task_dispatched', {'task_id': tid, 'role': role, 'phase': phase, 'revision': s['revision'], 'item_ids': [i['id'] for i in packet['items']], 'packet_hash': digest(packet)})
            return packet
        return self._once(key, {'task': [sid, role, phase]}, op)

    def cancel(self, tid, key):
        def op():
            row = self.db.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
            require(row is not None, '任务不存在')
            require(row['status'] in {'pending', 'staged'}, '只能取消尚未正式披露的任务')
            self.db.execute('UPDATE tasks SET status=\'cancelled\' WHERE id=?', (tid,))
            self._event(row['scenario'], 'cancel', {'task_id': tid})
            return {'cancelled': tid}
        return self._once(key, {'cancel': tid}, op)

    def accept(self, tid, output, key):
        def op():
            t = self.db.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
            require(t is not None and t['status'] == 'pending', '任务已取消、已提交或不存在')
            s = self.scenario(t['scenario'])
            require(s['revision'] == t['revision'] and s['stage'] == t['phase'], '旧版本或旧阶段结果不能写回')
            packet = json.loads(t['packet'])
            require(packet.get('authority_policy_version') == AUTHORITY_POLICY_VERSION,
                    '任务未冻结当前法源策略；不得改写旧任务包，须新版重演')
            for field, expected in [('task_id', tid), ('role', t['role']), ('scenario_id', t['scenario']), ('revision', t['revision'])]:
                require(output.get(field) == expected, f'输出{field}不匹配')
            require(isinstance(output.get('submissions'), list) and output['submissions'], '须提交结构化发言')
            if t['role'] == 'judge' and t['phase'] == 'decision':
                validate_decision_shape(output.get('decision'))
                validate_decision_proof_table(output['decision'])
                if packet.get('evaluation_premises_hash'):
                    require(output['decision'].get('evaluation_premises_hash') == packet['evaluation_premises_hash'], '裁判共同资料框架未与冻结输入绑定')
                    require(not output['decision'].get('unregistered_assumptions'), '不得用未登记新增前提作本分支裁判')
            allowed = {i['id']: i for i in packet['items']}
            authorities = {a['id'] for a in packet['case']['authorities']}
            claim_ids = {c['id'] for c in packet['case']['claims']}
            validate_formal_output(output, allowed, authorities, claim_ids, t['scenario'])
            validate_formal_declarations(output, t['role'], packet['case'].get('simulation_authorizations', []))
            if t['role'] == 'judge' and t['phase'] == 'decision':
                validate_references(output['decision'], allowed, authorities, claim_ids, t['scenario'])
            for sub in output['submissions']:
                require(sub.get('kind') in {'argument', 'denial', 'fact', 'admission', 'application', 'disposition', 'procedural_ruling'}, '发言性质不合法')
                require(bool(sub.get('text')) and bool(sub.get('issue')), '发言须有争点和内容')
                if sub.get('claim_id'):
                    require(sub['claim_id'] in claim_ids, '请求ID不存在')
            self._validate_adversarial_output(packet, output)
            if self._adversarial() and t['phase'] == 'preparation':
                require(not self.db.execute("SELECT 1 FROM tasks WHERE scenario=? AND role=? AND phase='preparation' AND status IN ('staged','published') AND id!=?", (t['scenario'], t['role'], tid)).fetchone(),
                        '本方庭前策略已封存；不得用并行任务覆盖')
            self.db.execute('UPDATE tasks SET status=\'staged\',output=?,output_hash=? WHERE id=?', (canonical(output), digest(output), tid))
            self._event(t['scenario'], 'output_staged', {'task_id': tid, 'output_hash': digest(output)})
            if self._adversarial() and t['phase'] == 'preparation':
                self._event(t['scenario'], 'pretrial_strategy_sealed', {'task_id': tid, 'role': t['role'],
                            'strategy_hash': digest(output['pretrial_strategy']), 'output_hash': digest(output)})
            return {'task_id': tid, 'status': 'staged', 'output_hash': digest(output)}
        return self._once(key, {'accept': [tid, output]}, op)

    @staticmethod
    def formal(output, adversarial=False):
        # Explicit allowlist: private_notes and private_strategy never enter the public hearing.
        fields = ('task_id', 'role', 'scenario_id', 'revision', 'submissions', 'questions', 'applications')
        if adversarial:
            fields += ('responds_to', 'hearing_closure')
        return {k: output[k] for k in fields if k in output}

    def _public_references(self, value, packet, scenario, formal=False):
        allowed = {i['id']: i for i in packet['items']}
        authorities = {a['id'] for a in packet['case']['authorities']}
        claims = {c['id'] for c in packet['case']['claims']}
        validator = validate_formal_output if formal else validate_references
        refs = validator(value, allowed, authorities, claims, scenario)
        if formal:
            validate_formal_declarations(value, packet['role'], packet['case'].get('simulation_authorizations', []))
        current = {i['id']: i for i in self.items(scenario)}
        for iid in refs:
            require(set(current[iid]['visible_to']) == ROLES, '正式引用前须按程序披露该受限材料')

    def publish(self, tids, key):
        def op():
            require(bool(tids) and len(tids) == len(set(tids)), '任务清单为空或重复')
            rows = [self.db.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone() for tid in tids]
            require(all(r is not None and r['status'] == 'staged' for r in rows), '任务未准备好或已经披露')
            sid = rows[0]['scenario']
            s = self.scenario(sid)
            require(all(r['scenario'] == sid and r['revision'] == s['revision'] and r['phase'] == s['stage'] for r in rows), '批次版本或情景不一致')
            if s['stage'] == 'preparation':
                require({r['role'] for r in rows} == {'plaintiff', 'defendant'} and len(rows) == 2, '独立准备须双方同批交换')
            elif s['stage'] == 'decision':
                raise CourtError('裁判必须通过finish提交')
            if self._adversarial() and s['stage'] != 'preparation':
                require(not {'plaintiff', 'defendant'} <= {r['role'] for r in rows}, '对立双方庭审发言不能同批发布，须依次重派回应')
                require(len(rows) == 1, '庭审任务须逐次独立发布，先读取此前已公开的全部本轮发言')
            formal = [self.formal(json.loads(r['output']), self._adversarial()) for r in rows]
            for row, out in zip(rows, formal):
                self._validate_adversarial_output(json.loads(row['packet']), json.loads(row['output']))
                self._public_references(out, json.loads(row['packet']), sid, formal=True)
            kind = 'exchange' if s['stage'] == 'preparation' else 'hearing'
            self._event(sid, kind, {'phase': s['stage'], 'statements': formal})
            self.db.executemany('UPDATE tasks SET status=\'published\' WHERE id=?', [(tid,) for tid in tids])
            self.db.execute('UPDATE scenarios SET revision=revision+1 WHERE id=?', (sid,))
            return {'published': tids, 'scenario': sid}
        return self._once(key, {'publish': tids}, op)

    def finish(self, tid, decision, key):
        def op():
            t = self.db.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
            require(t is not None and t['role'] == 'judge' and t['phase'] == 'decision' and t['status'] == 'staged', '须有法官已校验裁判任务')
            s = self.scenario(t['scenario'])
            require(s['stage'] == 'decision' and s['revision'] == t['revision'], '裁判任务版本过期')
            original_decision = json.loads(t['output']).get('decision')
            require(isinstance(original_decision, dict) and digest(original_decision) == digest(decision), '裁判须与已提交法官原始decision逐字结构一致；控制器不得改写判项')
            validate_decision_shape(decision)
            validate_decision_proof_table(decision)
            for field in ('findings', 'evidence_evaluation', 'burdens', 'law', 'orders', 'limitations'):
                require(field in decision and decision[field], f'裁判缺少{field}')
            packet = json.loads(t['packet'])
            self._validate_adversarial_output(packet, json.loads(t['output']))
            require(packet.get('authority_policy_version') == AUTHORITY_POLICY_VERSION,
                    '裁判任务未冻结当前法源策略；不得改写旧任务包，须新版重演')
            self._public_references(self.formal(json.loads(t['output']), self._adversarial()), packet, t['scenario'], formal=True)
            self._public_references(decision, packet, t['scenario'])
            allowed = {i['id'] for i in packet['items']}
            require(set(decision.get('item_ids', [])) <= allowed, '裁判引用越权材料')
            decision_laws = {a['id']: a for a in packet['case']['authorities']}
            require(set(decision.get('authority_ids', [])) <= set(decision_laws), '裁判引用未登记规则')
            if decision['status'] == 'decided':
                require(bool(decision.get('authority_ids')), '实体裁判须引用已登记法律规则')
                require(all(decision_laws[aid].get('status') == 'verified' for aid in decision.get('authority_ids', [])), '关键裁判依据仍待核，不能作依据完整的实体裁判')
                require(any(decision_laws[aid].get('nature') in BASIS_NATURES and decision_laws[aid].get('use') == 'basis'
                            for aid in decision.get('authority_ids', [])),
                        '实体裁判须实际引用已核适格规范依据；案例、解读或仅说理来源不能充当唯一裁判依据')
                require(decision['completed_opportunities'] is True, '必要程序未完成不能实体裁判')
                claims = json.loads(s['body']).get('claims', self.case()['claims'])
                claim_ids = {c['id'] for c in claims}
                require(set(decision.get('claim_ids', [])) == claim_ids, '须覆盖全部登记请求及反诉')
                require(isinstance(decision['orders'], list) and all(isinstance(o, dict) and o.get('result') and o.get('reason') for o in decision['orders']), '判项须逐项列claim_id/result/reason')
                require({o.get('claim_id') for o in decision['orders']} == claim_ids, '实际判项遗漏请求或反诉')
                require(len(decision['orders']) == len(claim_ids), '同一请求重复判项，可能重复计入金额')
                if self._quality():
                    self._require_content_review(t['scenario'], 'decision', tid)
            self._event(t['scenario'], 'decision', {'task_id': tid, 'reasoning': self.formal(json.loads(t['output']), self._adversarial()), 'decision': decision})
            self.db.execute('UPDATE tasks SET status=\'published\' WHERE id=?', (tid,))
            self.db.execute('UPDATE scenarios SET stage=?,revision=revision+1 WHERE id=?', (decision['status'], t['scenario']))
            return {'scenario': t['scenario'], 'status': decision['status']}
        return self._once(key, {'finish': [tid, decision]}, op)

    def audit(self):
        previous = ''
        count = 0
        for row in self.db.execute('SELECT * FROM events ORDER BY seq'):
            value = json.loads(row['body'])
            require(row['previous_hash'] == previous and value['previous_hash'] == previous, '事件链断裂')
            require(digest(value) == row['hash'], '事件内容被改动')
            previous = row['hash']
            count += 1
        for row in self.db.execute('SELECT scenario,body FROM items'):
            item = json.loads(row['body'])
            require(not (row['scenario'] == 'B0' and item['kind'] == 'H'), 'B0含H')
            if item['kind'] == 'H':
                require(item.get('sealed_hash') == hypothesis_hash(item), '封存H内容被改动')
        for row in self.db.execute('SELECT id FROM scenarios'):
            validate_derivations(self.items(row['id']))
        return {'events': count, 'chain_valid': True, 'boundary': '只验证本地账本；不证明证据真实或宿主无权绕过SQLite'}

    def export(self, sid, audience):
        require(audience in ROLES | {'advisor'}, '读者不合法')
        s = self.scenario(sid)
        if audience == 'advisor':
            require(s['stage'] in TERMINAL, '庭后咨询只能读取已结束分支')
            # Adviser receives final public record and own-side private outputs only.
            role = self.case()['user_side']
            private = [json.loads(r['output']).get('private_notes', '') for r in self.db.execute('SELECT output FROM tasks WHERE scenario=? AND role=? AND status=\'published\' AND output IS NOT NULL', (sid, role))]
        else:
            role, private = audience, []
        reviews = []
        if self._quality() and audience == 'advisor' and s['stage'] in TERMINAL:
            for row in self.db.execute("SELECT * FROM reviews WHERE scenario=? AND status='accepted' ORDER BY rowid", (sid,)):
                reviews.append({'review_id': row['id'], 'status': row['status'], 'packet': json.loads(row['packet']),
                                'output': json.loads(row['output']), 'output_hash': row['output_hash']})
        final = [e for e in self.public_record(sid) if 'decision' in e]
        content_review = next((r for r in reversed(reviews) if r['packet']['scope'] == 'decision'
                               and final and r['packet']['task_id'] == final[-1]['task_id']
                               and r['packet']['candidate_hash'] == digest(final[-1]['decision'])), None)
        terminal_record = None
        if s['stage'] in TERMINAL:
            row = self.db.execute("SELECT seq,hash,body FROM events WHERE scenario=? AND kind IN ('advance','decision') ORDER BY seq DESC LIMIT 1", (sid,)).fetchone()
            if row:
                terminal_record = {'event_seq': row['seq'], 'event_hash': row['hash'], **json.loads(row['body'])}
        return {'scenario': sid, 'stage': s['stage'], 'revision': s['revision'], 'case_id': self.case()['case_id'],
                'authority_policy_version': self.case().get('authority_policy_version', 1),
                'claims': json.loads(s['body']).get('claims', self.case()['claims']),
                'items': self.items(sid, role), 'public_record': self.public_record(sid), 'my_private_notes': private,
                'hearing_profile': self.case().get('hearing_profile'),
                'content_review': content_review, 'content_reviews': reviews, 'terminal_record': terminal_record,
                'my_pretrial_strategies': self._pretrial_strategies(sid, role, include_staged=True) if self._adversarial() and audience == 'advisor' else [],
                'authorities': json.loads(s['body']).get('authorities', self.case()['authorities']),
                'evaluation_premises': json.loads(s['body']).get('evaluation_premises', self.case().get('evaluation_premises')),
                'integrity_metadata': integrity_metadata(),
                'audit': self.audit()}

def amount(data):
    principal = Decimal(str(data['principal']))
    require(principal >= 0, '本金不能为负')
    start = dt.date.fromisoformat(data['start'])
    end = dt.date.fromisoformat(data['end'])
    require(end >= start, '期间倒置')
    rate = Decimal(str(data['annual_rate']))
    require(rate >= 0, '利率不能为负')
    denominator = Decimal(str(data.get('day_basis', 365)))
    require(denominator in {Decimal(365), Decimal(360), Decimal(366)}, '须明确合法计价依据')
    days = (end - start).days
    interest = (principal * rate * Decimal(days) / denominator).quantize(Decimal('.01'), ROUND_HALF_UP)
    return {'principal': str(principal), 'days': days, 'annual_rate': str(rate), 'day_basis': str(denominator), 'interest': str(interest),
            'total': str((principal + interest).quantize(Decimal('.01'), ROUND_HALF_UP)),
            'convention': '开始日包含、结束日不包含；单利。部分支付/分段利率须拆段，不自动判断法律支持。'}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', default='.', help='独立案件工作区，勿放真实案卷到通用技能包')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('init', 'fork', 'advance', 'accept', 'finish', 'amount', 'supplement', 'claim', 'authority'):
        p = sub.add_parser(name)
        p.add_argument('--input', required=True, help='JSON文件')
        if name != 'amount':
            p.add_argument('--key', required=True)
        if name in {'fork', 'advance', 'supplement', 'claim', 'authority'}:
            p.add_argument('--scenario', required=True)
        if name in {'accept', 'finish'}:
            p.add_argument('--task', required=True)
        if name == 'fork':
            p.add_argument('--premises', help='预先固定的共同资料评价框架JSON；不包含旧裁判或私有策略')
    p = sub.add_parser('task')
    p.add_argument('--scenario', default='B0')
    p.add_argument('--role', choices=sorted(ROLES), required=True)
    p.add_argument('--phase', choices=STAGES, required=True)
    p.add_argument('--key', required=True)
    p.add_argument('--output', required=True)
    p = sub.add_parser('publish')
    p.add_argument('--tasks', nargs='+', required=True)
    p.add_argument('--key', required=True)
    for name in ('disclose', 'read'):
        p = sub.add_parser(name)
        p.add_argument('--scenario', default='B0')
        p.add_argument('--item', required=True)
        if name == 'read':
            p.add_argument('--role', choices=sorted(ROLES), required=True)
        else:
            p.add_argument('--key', required=True)
    p = sub.add_parser('cancel')
    p.add_argument('--task', required=True)
    p.add_argument('--key', required=True)
    p = sub.add_parser('review-task', help='冻结v2公开内容复核包；主控另行调用独立复核者')
    p.add_argument('--task', required=True)
    p.add_argument('--reviewer-call-id', required=True, help='宿主实际独立调用ID；字段本身不是身份认证')
    p.add_argument('--key', required=True)
    p.add_argument('--output', required=True)
    p = sub.add_parser('review-accept', help='接纳原复核者意见，绑定原稿和公开快照')
    p.add_argument('--review', required=True)
    p.add_argument('--input', required=True)
    p.add_argument('--key', required=True)
    p = sub.add_parser('reopen', help='v2裁判发布前恢复必要意见机会，保留全部旧稿')
    p.add_argument('--scenario', default='B0')
    p.add_argument('--target', choices=['evidence', 'debate'], required=True)
    p.add_argument('--reason', required=True)
    p.add_argument('--key', required=True)
    p = sub.add_parser('export')
    p.add_argument('--scenario', default='B0')
    p.add_argument('--audience', choices=sorted(ROLES | {'advisor'}), required=True)
    p.add_argument('--output', required=True)
    sub.add_parser('audit')
    args = parser.parse_args()
    if args.command == 'amount':
        result = amount(load(args.input))
    else:
        ledger = Ledger(args.workspace)
        if args.command == 'init':
            result = ledger.initialize(load(args.input), args.key)
        elif args.command == 'fork':
            result = ledger.fork(args.scenario, load(args.input), args.key, load(args.premises) if args.premises else None)
        elif args.command == 'advance':
            data = load(args.input)
            result = ledger.advance(args.scenario, data['target'], data.get('checklist', {}), args.key)
        elif args.command == 'supplement':
            data = load(args.input)
            result = ledger.supplement(args.scenario, data['item'], data['reason'], args.key)
        elif args.command == 'claim':
            data = load(args.input)
            result = ledger.add_claim(args.scenario, data['claim'], data['procedural_reason'], args.key)
        elif args.command == 'authority':
            data = load(args.input)
            result = ledger.register_authority(args.scenario, data['authority'], data['reason'], args.key)
        elif args.command == 'task':
            result = ledger.task(args.scenario, args.role, args.phase, args.key)
            save(args.output, result)
        elif args.command == 'accept':
            result = ledger.accept(args.task, load(args.input), args.key)
        elif args.command == 'publish':
            result = ledger.publish(args.tasks, args.key)
        elif args.command == 'finish':
            result = ledger.finish(args.task, load(args.input), args.key)
        elif args.command == 'disclose':
            result = ledger.disclose(args.scenario, args.item, args.key)
        elif args.command == 'read':
            result = ledger.read_item(args.scenario, args.role, args.item)
        elif args.command == 'cancel':
            result = ledger.cancel(args.task, args.key)
        elif args.command == 'review-task':
            result = ledger.review_task(args.task, args.reviewer_call_id, args.key)
            save(args.output, result)
        elif args.command == 'review-accept':
            result = ledger.review_accept(args.review, load(args.input), args.key)
        elif args.command == 'reopen':
            result = ledger.reopen(args.scenario, args.target, args.reason, args.key)
        elif args.command == 'export':
            result = ledger.export(args.scenario, args.audience)
            save(args.output, result)
        else:
            result = ledger.audit()
    print(json.dumps(result, ensure_ascii=False, indent=2))

if __name__ == '__main__':
    try:
        main()
    except (CourtError, KeyError, TypeError, sqlite3.Error, json.JSONDecodeError) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
