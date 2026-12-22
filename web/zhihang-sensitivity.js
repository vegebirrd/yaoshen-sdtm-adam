/* Center validation shares its primary source, evidence and request path for
   every upload. This page generates candidate source code only. */
const zhVariants = [
  ['lugano_fas', 'Lugano 2014', 'FAS'],
  ['cheson_ircev', 'Cheson 2007', 'IRC 疗效可评价集'],
  ['lugano_ircev', 'Lugano 2014', 'IRC 疗效可评价集']
];
const zhCommonInputs = [
  ['study','研究编号'],
  ['cohort','队列 1 · ADSL.COHORT'],
  ['assessor','评估者 · ADRS.RSEVAL'],
  ['assessor-id','评估者标识 · ADRS.RSEVALID'],
  ['response','应答值 · ADRS.AVALC'],
  ['derived','派生记录 · ADRS.DTYPE']
];
const zhConfirmations = [
  ['primary','我已核对主程序版本和用途，主要分析采用 IRC、Cheson 2007 和 FAS。'],
  ['sap','我已逐条对照 SAP，确认三项方案的引文和调整内容。'],
  ['pop','我已核实 FASFL 和 IRCEVFL 代表相应分析集，纳入标志均为 Y。'],
  ['response','我已核实 ORR、BOR 参数及应答编码，缺失应答记录的受试者保留在分母中并按未应答处理。'],
  ['assessor','我已核实 RSEVAL、RSEVALID 和 DTYPE 对应 IRC 派生记录。'],
  ['cohort','我已核实 COHORT 的实际取值对应队列 1。']
];

function zhResetStudyForm() {
  zhState.studySensitivityEpoch++;
  zhState.studySensitivity = null;
  zhState.studySensitivityError = '';
  zhState.studySensitivityBusy = false;
  zhState.studyInputs = {};
}

function zhSensitivityPayload() {
  const selected = Number(zhState.sensitivityPrimarySource);
  return zhPayload(zhState.files.filter((item,index) =>
    item.role !== 'main_analysis_sas' || index+1 === selected));
}

function zhPrimarySnapshot(primary) {
  return primary ? {text:primary.program, snapshot_id:primary.snapshot_id,
    sha256:primary.program_sha256, structural_issues:primary.structural_issues||[]} : null;
}

function zhMainChoices() {
  return zhState.files.map((item,k)=>({item, value:String(k+1)}))
    .filter(({item})=>item.role==='main_analysis_sas');
}

function zhEnsureSensitivityInputs() {
  if (!zhState.result || state.page !== 'validation') return;
  const choices = zhMainChoices();
  if (!zhState.sensitivityPrimarySource && !zhState.primary && choices.length===1) {
    zhChooseSensitivityPrimary(choices[0].value);
    return;
  }
  if (zhState.sensitivityPrimarySource && !zhSensitivityPrimary() && !zhState.sensitivityPrimaryReviewError) return;
  if (!zhState.sensitivityReadinessError) zhLoadSensitivityReadiness();
}

async function zhLoadSensitivityReadiness() {
  if (!zhState.result || zhState.sensitivityReadinessLoading || zhState.sensitivityReadiness) return;
  const epoch = ++zhState.sensitivityReadinessEpoch;
  zhState.sensitivityReadinessLoading = true;
  zhState.sensitivityReadinessError = '';
  const primary = zhSensitivityPrimary();
  try {
    const docs = await zhSensitivityPayload();
    if (epoch !== zhState.sensitivityReadinessEpoch) return;
    const ready = await zhRequest('/api/sdtm/sensitivity-readiness', {
      ...docs, primary_program: zhPrimarySnapshot(primary)
    });
    if (epoch !== zhState.sensitivityReadinessEpoch) return;
    zhState.sensitivityReadiness = ready;
    if (!zhState.sensitivityMethod) zhState.sensitivityMethod = 'generic';
    if (ready.available_methods?.includes('study')) {
      const defaults = zhStudyFieldHints(primary?.program||'', docs.documents);
      for (const [k,v] of Object.entries(defaults)) zhState.studyInputs[k] ??= v;
    }
  } catch (error) {
    if (epoch === zhState.sensitivityReadinessEpoch) zhState.sensitivityReadinessError = error.message;
  } finally {
    if (epoch === zhState.sensitivityReadinessEpoch) {
      zhState.sensitivityReadinessLoading = false;
      if (state.page==='validation') zhRefreshEntry();
    }
  }
}

// Show literal values only where the current program contains an unambiguous
// comparison. These suggestions never check a confirmation box.
function zhStudyFieldHints(source,documents) {
  const clean = source.replace(/\/\*[\s\S]*?\*\//g,' ').replace(/^\s*\*[^;]*;/gm,' ');
  const unique = values => values.size===1 ? Array.from(values)[0] : '';
  const literal = pattern => unique(new Set(Array.from(clean.matchAll(pattern),m=>m[2].trim())));
  const names = new Set();
  for (const file of documents.filter(doc=>doc.role==='adam_define')) {
    try {
      const bytes=Uint8Array.from(atob(file.content_base64),c=>c.charCodeAt(0));
      const xml=new DOMParser().parseFromString(new TextDecoder().decode(bytes),'application/xml');
      const name=xml.getElementsByTagNameNS('*','StudyName')[0]?.textContent?.trim();
      if(name) names.add(name);
    } catch { /* Leave the study identifier blank for manual confirmation. */ }
  }
  return {
    study:unique(names), cohort:literal(/\bCOHORT\s*=\s*(['"])([^'"\r\n]+)\1/gi),
    assessor:literal(/\bRSEVAL\s*=\s*(['"])([^'"\r\n]+)\1/gi),
    'assessor-id':literal(/\bRSEVALID\s*=\s*(['"])([^'"\r\n]+)\1/gi),
    derived:literal(/\bDTYPE\s*=\s*(['"])([^'"\r\n]+)\1/gi),
    response:literal(/\b(?:AVALC|orr_raw)\s*\)?\s*=\s*(['"])(是|Y|1)\1/gi)
  };
}

function zhSetSensitivityMethod(method) {
  if (method === zhState.sensitivityMethod) return;
  zhState.sensitivityPlan = null;
  zhDropStaleSensitivityPatches();
  zhState.sensitivityMethod = method;
  zhState.studySensitivityEpoch++;
  zhState.studySensitivityBusy=false;
  zhState.studySensitivity=zhState.sensitivity=null;
  zhState.studySensitivityError=zhState.sensitivityError='';
  zhClearSensitivityAi();
  zhRefreshEntry();
}

function zhSensitivityPanel() {
  const primary=zhSensitivityPrimary(), selected=zhState.sensitivityPrimarySource;
  const choices=zhMainChoices(), method=zhState.sensitivityMethod;
  const primaryOptions=choices.map(({item,value},index) =>
    `<option value="${value}" ${selected===value?'selected':''}>⑤ ${zhEsc(item.file.name)}${choices.length>1?' · 第 '+(index+1)+' 份':''}</option>`).join('');
  const sourceInfo = primary
    ? `<p>${primary.test_source?zhStatus('warn','主程序注明仅供测试'):''} ${zhEsc(primary.source_file||'程序复核')} · ${zhEsc(primary.snapshot_id)}</p>
       <details><summary>核对主程序源码与版本</summary><p>SHA-256 ${zhEsc(primary.program_sha256)}</p><pre>${zhEsc(primary.program)}</pre></details>`
    : selected ? (zhState.sensitivityPrimaryReviewError
      ? `<div class="zh-exp-error">${zhEsc(zhState.sensitivityPrimaryReviewError)} <button class="btn small" onclick="zhChooseSensitivityPrimary(zhState.sensitivityPrimarySource)">重试</button></div>`
      : '<p>正在读取主程序…</p>')
    : choices.length ? '<p>请在上方选择本次使用的主程序版本。</p>' :
      '<p>还缺主要结果程序。请到“资料与来源”第⑤栏添加主分析 SAS 并重新解析。已有“程序复核”快照时可直接选用。</p><button class="btn small" onclick="zhGo(\'sources\')">前往资料与来源</button>';
  const err = zhState.sensitivityReadinessError;
  return `<section class="zh-exp-card zh-study-sens-config" id="zh-sensitivity-panel">
    <div class="zh-exp-card-head"><div><h2>敏感性分析</h2><p>选定主程序，核对本轮规则，再生成可供审阅的 SAS 源码。</p></div>${zhStatus('neutral','SAS 未运行')}</div>
    <div class="zh-study-sens-grid">
      <label class="zh-study-sens-field"><b>主程序来源</b><select id="zh-sensitivity-primary" onchange="zhChooseSensitivityPrimary(this.value)">
        <option value="" ${!selected?'selected':''} ${!zhState.primary?'disabled':''}>${zhState.primary?'程序复核 · '+zhEsc(zhState.primary.snapshot_id):'请选择已登记的主要结果 SAS'}</option>${primaryOptions}</select></label>
      <label class="zh-study-sens-field"><b>编制方法</b><select id="zh-sensitivity-method" onchange="zhSetSensitivityMethod(this.value)">
        ${!method?'<option value="" disabled selected>正在检查本轮依据…</option>':''}
        <option value="generic" ${method==='generic'?'selected':''}>通用 · 按 SAP 调整主程序</option>
        ${zhState.sensitivityReadiness?.available_methods?.includes('study')?`<option value="study" ${method==='study'?'selected':''}>ORR/BOR 三方案</option>`:''}
        <option value="manual" ${method==='manual'?'selected':''}>逐段编写 · 单个方案</option></select></label>
    </div>${sourceInfo}
    ${err?`<div class="zh-exp-error">附加编制方法检查失败，${zhEsc(err)} <button class="btn small" onclick="zhLoadSensitivityReadiness()">重新检查</button></div>`:''}
    </section>
    ${method==='generic'?zhPlanView():method==='manual'?zhGenericSensitivityView():method==='study'&&zhState.sensitivityReadiness?zhStudySensitivityView():err?'':'<p class="zh-exp-hint">正在检查本轮 SAP、字段和主程序…</p>'}`;
}

function zhSensitivityReadinessView() {
  const ready=zhState.sensitivityReadiness;
  const checks=ready.checks;
  const missing=checks.filter(row=>row.required_for_generation && !row.ready);
  return `<details class="zh-study-sens-advanced" ${ready.can_generate_study_program?'':'open'}>
    <summary>敏感性分析准备情况 · ${ready.can_generate_study_program?'已找到生成所需材料':missing.length?'有 '+missing.length+' 项必需材料待补':'请核对材料用途'}</summary>
    <div class="zh-exp-check-grid">${checks.map(row=>`<article><b>${zhEsc(row.title)}</b>
    <span>${zhEsc(row.detail)}</span>${row.key==='center_execution'?zhStatus('neutral','后续验证'):row.ready?zhStatus('ok','已找到'):row.required_for_generation?zhStatus('warn','待补'):zhStatus('neutral','可选')}</article>`).join('')}</div>
    ${(ready.blockers||[]).filter(v=>!missing.some(m=>m.detail===v)).map(v=>`<p>${zhEsc(v)}</p>`).join('')}
  </details>`;
}

function zhNormalizedQuote(value) {
  return String(value||'').trim().replace(/^[•●▪◦-]\s*/,'').replace(/\s+/g,' ').replace(/\s+([,.;:])/g,'$1').toLowerCase();
}

function zhVariantBindings() {
  const input=zhState.studyInputs;
  return zhVariants.map(([id,criterion,population])=>{
    const evidence = zhState.sensitivityReadiness?.variant_evidence_candidates?.[id];
    const paragraph = zhNormalizedQuote(evidence?.quote);
    const matches = (zhState.result?.rules||[]).filter(rule=>{
      if(!evidence || rule.source!==evidence.source || (evidence.source_sha256 && evidence.source_sha256!==rule.source_sha256)) return false;
      const text=zhNormalizedQuote(rule.text);
      return /\borr\b/.test(text) && /\birc\b/.test(text) && text.includes(criterion.toLowerCase()) &&
        (population==='FAS'?/\bfas\b/:/\birc efficacy evaluable set\b/).test(text) &&
        paragraph.includes(text);
    });
    const candidates=matches.filter(rule=>zhState.confirmedRules.has(rule.id));
    const selected=candidates.find(r=>r.id===input['rule-'+id]) || (candidates.length===1?candidates[0]:null);
    const quote=(input['quote-'+id]??selected?.text??'').trim().replace(/^[•●▪◦-]\s*/,'');
    return {id,criterion,population,matches,candidates,selected,quote,evidence};
  });
}

function zhReviewVariant(search) {
  zhState.query=search;
  zhState.page=0;
  zhGo('rules');
  document.getElementById('zh-exp-search')?.scrollIntoView({block:'center'});
}

function zhVariantCard(binding,i) {
  const {id,criterion,population,matches,candidates,selected,quote,evidence}=binding;
  const hint = !evidence ? '未从 SAP 定位该项，请核对本轮材料。' :
    !matches.length ? '未提取到能与该项引文对应的规则，请核对 SAP 的条款与版本。' :
    !candidates.length ? '请到规则审阅核对本条具体方案，单独勾选总括句无法关联。' :
    !selected ? '有多个候选版本，请选择对应规则。' : '';
  return `<article class="zh-study-sens-evidence">
    <strong>方案 ${i+1} · IRC ${criterion} / ${population}</strong> ${zhStatus(selected?'ok':'warn',selected?'已关联':'待核对')}
    <p>${['只更换评估标准。','只更换分析人群。','同时更换评估标准和分析人群。'][i]}</p>
    ${candidates.length?`<label class="zh-study-sens-field">已核对的 SAP 规则
      <select id="zh-study-sens-rule-${id}" onchange="zhEditStudy(this)">
        ${!selected?'<option value="" selected disabled>请选择</option>':''}
        ${candidates.map(r=>`<option value="${zhEsc(r.id)}" ${selected===r?'selected':''}>${zhEsc(r.id+' · '+r.source+' · '+r.location)}</option>`).join('')}
      </select></label>`:''}
    ${selected?`<label class="zh-study-sens-field">原文引文<textarea rows="3" id="zh-study-sens-quote-${id}" oninput="zhEditStudy(this)">${zhEsc(quote)}</textarea></label>`:
      `<p>${zhEsc(evidence?.quote)}</p><p>${hint}</p>
       <button class="btn small" onclick="zhReviewVariant(${zhEsc(JSON.stringify(matches.length===1?matches[0].id:'ORR evaluated by IRC'))})">前往规则审阅</button>`}
  </article>`;
}

function zhInvalidateStudyOutput() {
  zhState.studySensitivityEpoch++;
  zhState.studySensitivityBusy=false;
  zhState.studySensitivity=null;
  zhState.studySensitivityError='';
  const panel=document.getElementById('zh-study-output');
  if (panel) panel.replaceChildren();
  zhSyncValidationStatus();
}

function zhValidationStatus() {
  const count=zhState.sensitivityPlan?.programs?.length || zhState.studySensitivity?.programs?.length ||
    (zhState.sensitivity ? 1 : 0);
  if(count) return `已生成 ${count} 份候选`;
  if(zhState.sensitivityPlan?.scenarios?.length) return '调整方案待核对';
  return zhSensitivityPrimary()||zhMainChoices().length?'已提供主程序':'待提供主程序';
}

function zhSyncValidationStatus() {
  if(state.page!=='validation') return;
  const label=document.querySelector('.zh-rail-step.active small');
  if(label) label.textContent=zhValidationStatus();
}

function zhEditStudy(element) {
  const key=element.id.slice('zh-study-sens-'.length), inputs=zhState.studyInputs;
  const value=element.type==='checkbox'?element.checked:element.value;
  if(inputs[key]===value) return;
  inputs[key]=value;
  zhInvalidateStudyOutput();
  if(element.type!=='checkbox') {
    const confirmation=key.startsWith('rule-')||key.startsWith('quote-')?'sap':
      key==='study'?'primary':key==='cohort'||key==='response'?key:
      ['derived','assessor','assessor-id'].includes(key)?'assessor':'tumor';
    inputs[confirmation+'-confirm']=false;
    const field=document.getElementById('zh-study-sens-'+confirmation+'-confirm');
    if(field) field.checked=false;
    if(key.startsWith('rule-')) {
      delete inputs['quote-'+key.slice(5)];
      zhRefreshEntry();
      return;
    }
  }
  zhUpdateStudyAction();
}

function zhStudyIssues() {
  const missing=[];
  const primary=zhSensitivityPrimary();
  const ready=zhState.sensitivityReadiness;
  if(!primary) missing.push('选择主程序');
  if(primary && (primary.structural_issues?.length || zhState.sensitivityPrimaryReview?.blockers?.length)) missing.push('处理主程序结构缺项');
  if(!ready?.can_generate_study_program) missing.push('查看上方准备情况并补齐必需材料');
  const unbound=zhVariantBindings().flatMap((b,i)=>!b.selected||!b.quote?[i+1]:[]);
  if(unbound.length) missing.push('核对方案 '+unbound.join('、')+' 的具体条款');
  const fields=zhCommonInputs.filter(([key])=>!zhState.studyInputs[key]?.trim());
  if(fields.length) missing.push('填写'+fields.map(([,label])=>label).join('、'));
  const count=zhConfirmations.filter(([key])=>!zhState.studyInputs[key+'-confirm']).length;
  if(count) missing.push('还有 '+count+' 项待确认');
  return missing;
}

function zhUpdateStudyAction() {
  const btn=document.getElementById('zh-study-generate');
  if(!btn) return;
  const issues=zhStudyIssues();
  btn.disabled=zhState.studySensitivityBusy||issues.length>0;
  btn.textContent=zhState.studySensitivityBusy?'正在生成…':'生成三方案 SAS 候选';
  document.getElementById('zh-study-status').textContent=issues.join('，')||'可生成三份候选源码。TFL 表壳为可选材料。';
}

const zhTumorInputs = [
  ['tumor-param','ADTR 参数编码','parameter_value'],
  ['tumor-change','变化百分比字段','percent_change_variable','PCHG'],
  ['tumor-visit','分析访视字段','visit_variable','AVISIT'],
  ['tumor-date','分析日期字段','date_variable','ADT'],
  ['tumor-assessor-var','肿瘤评估者字段','assessor_variable','TREVAL'],
  ['tumor-assessor','IRC 评估者值','assessor_value'],
  ['tumor-assessor-id-var','评估者标识字段','assessor_id_variable','TREVALID'],
  ['tumor-assessor-id','评估者标识值','assessor_id_value'],
  ['target-var','靶病灶分组字段','target_group_variable','TRGRPID'],
  ['target','靶病灶分组值','target_group_value'],
  ['window-end','ADSL 分析窗口终止日期字段','window_end_variable']
];

function zhStudyField([key,label,,suggestion]) {
  const inputs=zhState.studyInputs;
  if(suggestion && !(key in inputs)) {
    const hasField=(zhState.result.metadata.adam||[]).some(file=>
      file.datasets.some(ds=>ds.name==='ADTR'&&ds.variables.includes(suggestion)));
    if(hasField) inputs[key]=suggestion;
  }
  return `<label class="zh-study-sens-field"><b>${label}</b><input id="zh-study-sens-${key}" value="${zhEsc(inputs[key])}" maxlength="120" oninput="zhEditStudy(this)"></label>`;
}

function zhStudyCheck([key,label]) {
  return `<label><input id="zh-study-sens-${key}-confirm" type="checkbox" ${zhState.studyInputs[key+'-confirm']?'checked':''} onchange="zhEditStudy(this)">${label}</label>`;
}

function zhStudySensitivityView() {
  const issues=zhStudyIssues(), busy=zhState.studySensitivityBusy;
  const bindings=zhVariantBindings();
  return `<section class="zh-exp-card zh-study-sens-config">
    <div class="zh-exp-card-head"><div><h3>本研究三方案 SAS 候选生成</h3>
    <p>主分析采用 IRC 按 Cheson 2007 评估的全分析集（FAS）。三份候选按下列规则分别汇总已有 ADaM 中的客观缓解率（ORR）和最佳总体缓解（BOR）。主程序作为版本依据，系统不会自动改写其全部逻辑。</p></div></div>
    ${zhSensitivityReadinessView()}
    <h4>三项方案与 SAP 原文</h4>
    <div class="zh-study-sens-evidence-grid">${bindings.map(zhVariantCard).join('')}</div>
    <h4>核对本轮研究和字段值</h4>
    <p>字段名由 ORR/BOR 三方案预设。研究编号来自 ADaM 定义的 StudyName，其他建议值来自主程序。请按原文核实并补齐。字段名或方案不同，请在上方选择“通用 · 按 SAP 调整主程序”。</p>
    <div class="zh-study-sens-grid">${zhCommonInputs.map(zhStudyField).join('')}</div>
    <details class="zh-study-sens-advanced" ${zhState.studyInputs['tumor-confirm']?'open':''}>
      <summary>可选补齐方案 1 的靶病灶缩小输出</summary>
      <p>额外输出需要 ADTR 中的靶病灶参数、访视和分析窗口。窗口终止日期须覆盖 SAP 所列全部停止条件。未确认时，仅生成 ORR/BOR 部分。</p>
      <div class="zh-study-sens-grid">${zhTumorInputs.map(zhStudyField).join('')}</div>
      ${zhStudyCheck(['tumor','我已核实 ADTR 字段、取值和分析窗口，并确认覆盖 SAP 的全部停止条件。'])}
    </details>
    <div class="zh-study-sens-confirmations"><b>生成前逐项确认</b>${zhConfirmations.map(zhStudyCheck).join('')}</div>
    <div class="zh-exp-actions"><button class="btn primary" id="zh-study-generate" onclick="zhGenerateStudySensitivity()" ${issues.length||busy?'disabled':''}>${busy?'正在生成…':'生成三方案 SAS 候选'}</button>
      <span class="zh-exp-hint" id="zh-study-status" aria-live="polite">${zhEsc(issues.join('，')||'可生成三份候选源码。TFL 表壳为可选材料。')}</span></div>
  </section>
  <div id="zh-study-output" aria-live="polite">${zhStudyResults()}</div>`;
}

function zhStudyRequest() {
  const inputs=zhState.studyInputs;
  const val=key=>(inputs[key]||'').trim();
  const primary=zhSensitivityPrimary();
  const bindings=zhVariantBindings();
  const common={
    study_id:val('study'), subject_variable:'USUBJID',cohort_variable:'COHORT',
    cohort_value:val('cohort'),population_flag_value:'Y',
    assessor_variable:'RSEVAL',assessor_value:val('assessor'),
    assessor_id_variable:'RSEVALID',assessor_id_value:val('assessor-id'),
    derived_type_variable:'DTYPE',derived_type_value:val('derived'),
    response_yes_value:val('response'),sap_confirmed:inputs['sap-confirm'],
    population_confirmed:inputs['pop-confirm'],response_confirmed:inputs['response-confirm'],
    assessor_confirmed:inputs['assessor-confirm'],cohort_confirmed:inputs['cohort-confirm']
  };
  return {
    confirmed_rule_ids:[...zhState.confirmedRules],
    variant_rule_ids:Object.fromEntries(bindings.map(({id,selected})=>[id,selected.id])),
    variant_evidence_quotes:Object.fromEntries(bindings.map(({id,quote})=>[id,quote])),
    primary_program_reviewed:inputs['primary-confirm'],
    base_program_sha256:primary.program_sha256, primary_program:zhPrimarySnapshot(primary),
    common,
    tumor_reduction:inputs['tumor-confirm']?{
      confirmed:true,dataset:'ADTR',parameter_variable:'PARAMCD',
      ...Object.fromEntries(zhTumorInputs.map(([key,,field])=>[field,val(key)]))
    }:null
  };
}

async function zhGenerateStudySensitivity() {
  if (zhState.studySensitivityBusy || zhStudyIssues().length) return;
  zhInvalidateStudyOutput();
  const epoch=zhState.studySensitivityEpoch;
  const body=zhStudyRequest();
  zhState.studySensitivityBusy=true;
  zhUpdateStudyAction();
  try {
    const docs=await zhSensitivityPayload();
    if(epoch!==zhState.studySensitivityEpoch) return;
    const result=await zhRequest('/api/sdtm/generate-study-sensitivity',{...docs,...body});
    if(epoch!==zhState.studySensitivityEpoch) return;
    zhState.studySensitivity=result;
    zhPersistCurrentSnapshot();
  } catch(err) {
    if(epoch===zhState.studySensitivityEpoch) zhState.studySensitivityError=err.message;
  } finally {
    if(epoch===zhState.studySensitivityEpoch) {
      zhState.studySensitivityBusy=false;
      zhUpdateStudyAction();
      const output=document.getElementById('zh-study-output');
      if(output) {
        output.innerHTML=zhStudyResults();
        zhSyncValidationStatus();
        output.scrollIntoView({block:'start'});
      }
    }
  }
}

function zhStudyResults() {
  if(zhState.studySensitivityError) return `<div class="zh-exp-error">${zhEsc(zhState.studySensitivityError)}</div>`;
  const result=zhState.studySensitivity;
  if(!result) return '';
  return `<section class="zh-exp-card">
    <div class="zh-exp-card-head"><div><h2>三方案生成结果</h2>
    <p>${zhEsc(zhSensitivityPrimary()?.source_file||result.primary_program_reference)} · ${zhEsc(result.snapshot_id)}</p></div>
    ${zhStatus('warn',result.test_source?'测试主程序 · SAS 未运行':'候选源码 · SAS 未运行')}</div>
    <div class="zh-study-sens-results">${result.programs.map((item,i)=>`<article class="zh-exp-card zh-study-sens-result">
      <div class="zh-exp-card-head"><div><h3>方案 ${i+1} · ${zhEsc(item.title)}</h3>
      <p>${zhEsc(item.rule.source)} · ${zhEsc(item.rule.location)} · ${zhEsc(item.rule.id)}</p></div>${zhStatus(item.blockers.length?'warn':'neutral',item.status)}</div>
      <p>${zhEsc(item.diff_summary.join(' '))}</p>
      ${item.blockers.map(msg=>`<div class="zh-exp-notice">${zhEsc(msg)}</div>`).join('')}
      <details><summary>查看 SAS 候选源码</summary><pre>${zhEsc(item.program)}</pre></details>
      <details><summary>查看 SAP 依据、版本和静态检查</summary><p>${zhEsc(item.rule.quote)}</p><p>主程序 SHA-256 ${zhEsc(result.base_program_sha256)}</p><p>候选 SHA-256 ${zhEsc(item.program_sha256)}</p>
      <ul>${item.static_checks.map(v=>`<li>${zhEsc(v)}</li>`).join('')}</ul></details>
      <button class="btn small" onclick="zhDownloadStudyProgram(${i})">下载该方案 SAS</button></article>`).join('')}
    </div></section>`;
}

function zhDownloadStudyProgram(index) {
  const result=zhState.studySensitivity;
  const item=result?.programs[index];
  if(item) zhDownloadText((result.test_source?'test_':'')+item.id+'_sensitivity_candidate.sas',item.program);
}
