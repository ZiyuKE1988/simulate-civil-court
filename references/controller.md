# 案卷工具操作

`scripts/court.py` 使用 Python 标准库与 SQLite。它只执行数据、权限接口和状态检查，不理解全部法律语义，也不能阻止持有宿主文件权限的人直接绕过数据库。角色自身须按 runtime.md 另选隔离等级。

## 输入

新案必须设`hearing_profile: "adversarial_v2"`；它保留v1逐轮对抗，增加内容复核及唯一主文源。adversarial_v1及未设的旧案卷按原门槛保留，不追认新增验收。该字段为下述顶层白名单的新增可选项。具体输出字段见output-contract；账本仍不创建模型或审查全部法律语义。

案件 JSON 的顶层仅允许：case_id、user_side（plaintiff/defendant）、as_of、claims、intake、authorities、items，以及可选 title、fact_period、real_procedure、limitations、simulation_authorizations、evaluation_premises。私密信息放 items 并设置 visible_to，不能藏在共同metadata里。

- claims: `[{"id":"CL1","party":"plaintiff","against":"defendant","request":"具体给付请求","amount":"10000.00","creditor_name":"原告甲","debtor_name":"被告乙"}]`。v2逐项登记请求方与相对方；反诉party/against反向。已明确的具体给付对象用creditor_name/debtor_name，未明确的仅用原告方/被告方，不虚构共同原告个人份额。非金钱请求设nonmonetary=true且不填伪金额；主备位属于同一给付时只登记一项并注明互斥关系。
- intake: scope/jurisdiction/arbitration/prior_proceedings/deadlines 各含 status（verified/conditional/unknown/out_of_scope）、reason。
- authorities: 每项含 id、title、article、url、verified_at、status（verified/pending）、nature、use，并记录applicability、summary。将用于决定性判断的条文还须在text中提供完整相关上下款及但书，或给该角色获准读取的完整原文位置；summary只作索引，不代替原文。内容须来自已核验原文；未核者标pending，核验日期记录实际检索日期。新初始化和公开补录共用性质/用途校验，链接使用HTTPS。实体裁判须实际引用至少一项已核适格规范依据，不能靠空泛law文字或仅登记但未实际引用的法律卡放行。
- items: id、kind（E/S/I/H）、origin、content、source、visible_to、known_to、knowledge_basis。source至少locator；E另须actual_file_received=true，仅表示实际收到这个文件，original_obtained另外记录原件核验状态，可为false/unknown。用户提供的复印件、截图可以是E，不自动成为法律上的原件。实际保存的报道网页可以登记为E，但只证明报道内容；其中转述的案件材料用S/public_report派生记载，不能冒称已取得报道中的原始合同。I须derived_from并继承来源访问边界。
- H额外含 owner=defendant、anchor_ids、formation_path、extra_assumptions、purpose、weaknesses、verification、content_conditions。content必须完整；首次visible_to只能含defendant。常见载体与具体关键内容分别论证。

`nature`可作规范依据的枚举为`law/legislative_interpretation/judicial_interpretation/administrative_regulation/local_regulation/autonomous_regulation/separate_regulation`；其`use`可为`basis`或`reasoning`。`judicial_document/departmental_rule/local_government_rule/other_normative_document/guiding_case/reference_case/ordinary_case/commentary/customary_practice`只能为`use=reasoning`。显式`unknown`只接受`pending`与`reasoning`；缺失性质或不支持的分类拒绝，不默认法律。原文与类别是否相符、具体适用及习惯是否存在仍需语义/事实审查，见case-guidance.md。

新案卷内部冻结`authority_policy_version=2`，初始化事件与新packet顶层都携带版本；该字段不接受调用者在输入顶层自选。旧库无该标记，识别为历史第1版，只保留读取、审计、导出和原已完成幂等请求的只读回放，不追加审理操作；需要新版时从核对后的输入新建工作区。旧任务和裁判不注入字段、不改哈希，也不称已通过新策略验收。

## 典型调用

下例在客户已认可策略并明确同意模拟开庭后使用；不以脚本勾选代替客户答复。`$W`是独立案件目录，`$S`是技能包目录。真实案件勿保存在技能包内。全部写入须使用稳定且不重复占用的逻辑幂等键。

```bash
python3 "$S/scripts/court.py" --workspace "$W" init --input case.json --key intake-v1
python3 "$S/scripts/court.py" --workspace "$W" advance --scenario B0 --input advance.json --key prepare-v1
python3 "$S/scripts/court.py" --workspace "$W" task --role plaintiff --phase preparation --output plaintiff-packet.json --key prep-p
python3 "$S/scripts/court.py" --workspace "$W" task --role defendant --phase preparation --output defendant-packet.json --key prep-d
```

`advance.json`为`{"target":"preparation","checklist":{"conditional_scope_acknowledged":true}}`。未知程序事实必须保留；此勾选只表示用户选择了明确条件演练，不证明真实法院已受理或送达。

将每个packet交给各自干净角色调用。正式输出格式：

```json
{
  "task_id": "复制packet的task_id",
  "role": "plaintiff",
  "scenario_id": "B0",
  "revision": 1,
  "submissions": [{
    "kind": "argument",
    "issue": "当前争点",
    "claim_id": "CL1",
    "text": "逐要件论证，不增加现实事实",
    "citations": [{"item_id":"S01","quote":"必须是材料content中的准确片段"}],
    "authority_ids": ["LAW1"],
    "conditional_on": []
  }],
  "questions": [],
  "applications": [],
  "private_notes": "只保留本方策略，不进入正式庭审记录"
}
```

正式输出的栏目、类别、来源、授权及H条件继承统一按[输出协议](output-contract.md)；本页不另列一套字段合同。

`accept`接纳输出后，`publish`及`finish`在公开前仍须复查引用、权限和条件，旧staged稿不例外。受限材料先走`disclose`；驳回申请不自动删除、撤回或披露材料。私有复盘不公开，无显式编号的自然语言泄露或伪装仍须语义复核；这些操作不构成宿主硬隔离。

```bash
python3 "$S/scripts/court.py" --workspace "$W" accept --task TASK_P --input plaintiff-output.json --key accept-p
python3 "$S/scripts/court.py" --workspace "$W" accept --task TASK_D --input defendant-output.json --key accept-d
python3 "$S/scripts/court.py" --workspace "$W" publish --tasks TASK_P TASK_D --key exchange-prep
```

派发decision任务及接纳实体稿前，核对决定性法源的完整相关正文、获准位置与实际读取状态，方法见[法源核验](authorities.md)。缺失时由角色具体申请、主控补取并给必要意见；保留原稿，更新版本后重派，不代写适用结论或倒填已读。确属决定性且无法补核时保留条件及未完成范围，不能只凭verified标签或摘要放行；无关条文未读不阻断判断。

准备阶段必须双边同版本同时交换；一方先提交并不让另一方先看到。以后按次序派发和披露。正式引用受限材料前须先`disclose --scenario H1 --item H01 --key disclose-h01`，这会改变案卷版本；旧任务必须重派，不能偷偷把新证据塞入旧回答。

阶段顺序：intake→preparation→issues→evidence→debate→final→decision。advance的checklist：到issues需preparations_exchanged=true及实际双边交换；到evidence需法官实际争点整理；到debate/final/decision需response_opportunities_complete=true及上一阶段双方实际发言。实质回应是否充分还须法官审查，程序只检查存在。

调查或辩论的hearing_closure.ready针对当前阶段。debate已无必要互答缺口、只待辩论终结后的最后意见时，先由原法官真实闭合debate并完成独立阶段复核，再advance到final实际征询原告、被告最后意见，之后才进入decision；ready不表示全案审结，不能要求尚未进入的final先完成，也不能跳过final。

`fork --scenario H1 --input h-cards.json --key branch-h1`从当前冻结B0建立干净分支；输入是H卡数组。不会继承B0判决或庭审任务。每分支重新完成准备与程序。

比较分支前固定`evaluation_premises`非空对象，分别写明报道/输入如何参与分析、原件核验状态、未知事项及不能默认的条件；不固定证据权重或胜负。可在Case输入中给定，fork也可用`--premises premises.json`明确同一框架。组包带其规范JSON哈希`evaluation_premises_hash`；相应decision须原样回传该哈希，`unregistered_assumptions`为空。明确需要其他前提时另开情景。哈希只能核对框架身份，不能自动检查法官文字是否偷偷加强真实性，须语义复核。

`supplement`输入为`{"item":{...新材料...},"reason":"补充/更正原因，与原编号的关系"}`，新编号只追加；后期补证会重开evidence，旧任务和旧回应不能冒充新意见机会。H转为现实材料时新增E并关联旧H，不覆盖标签。

`claim`输入为`{"claim":{"id":"CC1","party":"defendant","against":"plaintiff","request":"具体反诉请求","basis_item_ids":["S01"]},"procedural_reason":"法官对关联、时点及管辖的处理理由"}`。该命令不代替法律审查；受理后重开调查与回应，并在后续裁判逐项处理。撤回本诉不能通过删掉claims模拟，须另记法官程序处理并继续跟踪反诉。

`authority --scenario B0 --input authority.json --key law-update-v2`处理法官/双方提出的公开法源补核。输入为`{"authority":{"id":"LAW1","title":"...","url":"https://官方原文...","article":"具体条文","verified_at":"核验日期","status":"verified或pending","nature":"law","use":"basis","applicability":"时间与本案适用理由","text":"已核原文片段及准确位置"},"reason":"何时由谁提出何种法律问题"}`。性质和用途须按实际来源填写，案例不能照抄示例的law/basis。在当前分支版本追加公开更新事件；同ID保留旧登记快照，终结裁判不回写，其他分支不自动污染，后续从该冻结基线建立的新分支可继承公开法律资料。新规则使旧任务版本失效，必要时重开证据/法律意见交换；取消旧任务、用新幂等键和新输出文件重派。未经核实的决定性规则不能用于声称依据完备的实体裁判。法律材料进入Authority，不伪装成用户提供的案件事实E/S。

## 裁判、中断和审计

v1及v2准备原稿含私有pretrial_strategy，formal不公开。之后每次只publish一个角色任务；下一角色重派，并在responds_to指实际历史task_id。调查和辩论双方各回应本阶段对方，最后judge给hearing_closure（summary非空、ready=true），才advance。字段门槛不证明实质回应，须读发言核对。庭后advisor的my_pretrial_strategies仅含我方原始策略与作者task/摘要，不含对手策略。三文书按原作者稿件生成，v1 judgment_text原样展示，v2由render_judgment将唯一orders装入原法官正文预留位，审计和JSON留内部目录。

法官在decision任务的顶层提交正式`decision`并accept，再把同一原始对象交给`finish --task TASK_J --input decision.json --key finish-v1`；哈希绑定，不允许装配者修改。字段及全部请求、反诉的覆盖门槛依[输出协议](output-contract.md)，v2主文与独立复核按下节；历史原稿不追认新版要求。

`decision.status`、`completed_opportunities`的精确类型和终态含义依[输出协议](output-contract.md)。`accept`提前校验，正文与实际机会记录仍须语义核对；中间安排不能据此finish。失败的未提交稿由原角色修正；已staged则先cancel旧任务、重派新元数据，不覆盖原稿。

新接收的decided、incomplete须按[输出协议](output-contract.md)在`decision.proof_table`提交正式证明表，accept前核实际位置、行数、内容及引用条件；顶层辅助表不替代正式表，缺失交原法官修正。历史已接纳的其他完整列名按实际字段展示，不输出空列、不改原对象，也不冒称通过新版门槛。已终结后才发现遗漏，保留记录并说明；非正式附表不能冒作正式补正。

中断用advance，target=incomplete，checklist.reason说明原因；v2另须completed_scope/necessary_gaps/next_steps，按真实有效记录说明范围、必要缺口及下一步。程序终结/超范围用procedural/out_of_scope；不能以中断冒称实体判决。恢复读取工作区同一SQLite，未结束阶段重新派发有效任务。cancel --task TASK --key cancel-v1使任务失效；新任务另用新key。

`amount`的类型、有限性与未知表示依[输出协议](output-contract.md)，accept及finish均校验且不改写原输出。请求边界、给付对象、计算与法律支持范围另行核对，不能以格式通过代替内容判断。

`export --scenario B0 --audience advisor --output report-data.json`只允许在该分支终结后给顾问公开记录及我方私有笔记。judge/plaintiff/defendant分别只能导出各自材料；导出命令本身不构成宿主权限边界。

`audit`检查事件链、H封存和来源派生范围。`amount --input calculation.json`输入principal/start/end/annual_rate/day_basis，十进制单利并明确日数口径；分期支付与变动利率拆段、去重，并另核法律支持。数据库和哈希不能证明原证据历史真实性，也不是防有完全宿主权限者重写整库的外部存证。

## v2内容复核与唯一主文

共同原告请求可登记`creditor_members`，其成员范围、受领人选择及`recipient_basis`的精确绑定依[内容复核](quality-review.md)。该字段不证明实体共有或份额，不增加独立请求；实际权利与必要意见仍由法官判断。

法官任务顶层`author_call_id`绑定宿主实际委派记录，是追溯声明而非CLI身份认证。原法官完整decided稿在`judgment_text`恰留一次`{{ORDERS}}`，由`court.render_judgment(decision)`装配唯一正式orders，不改原作者理由。orders的枚举、请求对象、金额/公式/履行互斥及期限条件依[内容复核](quality-review.md)。

`decision.authority_analysis`的逐项覆盖与适用说明依[内容复核](quality-review.md)；所用原文来自法源text，不以summary冒充正文。

调查和辩论法官实际闭合后，以及decided原稿接纳但未finish前，建立独立复核：

```bash
python3 "$S/scripts/court.py" --workspace "$W" review-task --task TASK_J --reviewer-call-id HOST_REVIEW_CALL --output review-packet.json --key review-dispatch-v1
python3 "$S/scripts/court.py" --workspace "$W" review-accept --review REVIEW_ID --input review-output.json --key review-accept-v1
```

主控必须另行实际调用干净复核者，提供生成的公开包和quality-review，不能自己填写通过。复核原输出精确含review_id/reviewer_call_id/candidate_hash/snapshot_hash/checks。checks按本包全部请求及required_categories覆盖，每项为category/claim_id/verdict(pass/block/disagreement)/analysis/citations。引文每项只选一类：`{item_id,quote}`、`{authority_id,quote}`、`{task_id,quote}`、`{claim_id,quote}`或裁判JSON指针`{decision_path:"/orders/0/result",quote:"not_supported"}`，quote须为对应实际可见原文的准确非空子串；法条引用读text，不读summary冒充正文。

未通过或无复核不得合格推进/完成实体交付；有理由的disagreement可以保留。旧稿、旧快照及取消任务的通过意见失效。阶段失败继续同阶段必要答复再闭合；待发布裁判需要新意见时，可用 `reopen --scenario B0 --target evidence或debate --reason 原因 --key 唯一键`，保留旧稿后恢复程序。纯原稿错误先cancel旧staged法官任务，再创建新task，由原法官提交完整新稿，accept后重新review-task；不原地覆盖已接纳输出，不让复核者或主控改判。初检后同类问题最多两轮修正，仍未解决交真实incomplete说明，不能换复核者刷通过。v2的procedural/settled/incomplete/out_of_scope均须completed_scope、necessary_gaps、next_steps三个真实状态说明字段，不能靠切换终态规避。

法官在decision任务中尚不能提交裁判、只提出恢复程序申请时，保留原始申请；不要为通过accept补造decision。由宿主据该实际申请cancel旧任务并reopen必要阶段，再派同一原法官的新阶段task，由原法官重绑定元数据、确认程序文字后接纳公开，随后双方作必要回应。若此时还需登记新法源或计算资料，authority会自动恢复到evidence并刷新回应版本；按该阶段完成有限回应、法官闭合及独立复核后顺序推进，不能直接跳回debate或把未取得资料写成已取得。已完成且没有新问题的其他争点不机械重写。

## 文书与独立复盘装配

接待期由Agent1先按策略模板形成并向客户交付可读策略；客户认可稿和开庭同意记录保存在我方私有接案记录中。主控仅排版，准备任务的pretrial_strategy使用该认可稿。下述导出器用于结束后的归档装配，不是庭前首次交付入口，不等待它才给客户策略，也不提前伪造笔录和判决。

结束后运行`python3 scripts/export_documents.py --workspace "$W" --output-dir "$W/交付" --format md`，从唯一我方庭前策略、实际公开记录及原法官稿件装配恰好三文件。v2实体交付还核独立复核回执与当前原稿绑定。合法非实体终态可无完整judgment_text，按已提交completed_scope/necessary_gaps/next_steps和有效原稿输出状态说明；早期尚无策略/发言须如实标未形成，不补演。已有交付目录非空时拒绝覆盖，使用新目录保留旧稿。需要Word时使用宿主提供的获准python-docx运行环境并选`--format docx`；成功生成不等于排版通过，须另行渲染并检查全部页。稿件缺失须返回原作者，不用装配器创作。内部来源核对回执保存在workspace，不进入三文件目录。

Word可用`--font`选择可渲染中文字体。实际Agent1读取结束后的我方案卷，按复盘模板独立成稿；增加`--post-review 文件路径`导出第四份《庭后复盘报告》。不提供该参数只交前三份，不能宣称复盘已完成；阶段复盘直接交付实际原稿，不伪造终态调用本导出器。旧版`--strategy-addendum`仍可用于重现历史追加稿，不能与独立复盘参数并用。保留完整封存庭前稿；原稿摘要不证明作者身份，宿主须保留实际委派和原稿记录。
