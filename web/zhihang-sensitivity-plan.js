/* Confirmed rules select independent edits against a common program version.
   Keep the working plan and any pending model proposals in this page only. */
function zhNewPlan(useEstimand=false) {
  const sources=new Set();
  const rules=(zhState.result?.rules||[]).filter(rule=>{
    if(!zhState.confirmedRules.has(rule.id)) return false;
    const key=JSON.stringify([rule.source,rule.source_sha256,rule.location,rule.text]);
    if(sources.has(key)) return false;
    sources.add(key);
    return true;
  });
  const link=useEstimand && zhState.estimand?.handoff;
  const estimand=link && [link.main,link.target].every(id=>rules.some(r=>r.id===id)) ? link : null;
  return {rules,estimand,primaryId:estimand?.main||'',variants:new Set(estimand?[estimand.target]:[]),scenarios:[],programs:[],
    planId:'',busy:'',revision:0,errors:'',datasets:[],warnings:[]};
}

function zhPlanGoTo(id) {
  document.getElementById(id)?.scrollIntoView({block:'start'});
}

function zhPlanRule(p,id) {
  return p.rules.find(r=>r.id===id);
}

function zhPlanStart(p) {
  const reviewed=zhState.sensitivityReviewSnapshot===zhSensitivityPrimary()?zhState.sensitivityPrimaryReview:null;
  const blockers=[
    ...(zhSensitivityPrimary()?.structural_issues||[]), ...(reviewed?.blockers||[]),
    ...(!zhState.result.metadata.adam?.length?['请在资料与来源第②栏补充本轮 ADaM define.xml 并重新解析。']:[]),
    ...(p.rules.length<2?['请在规则审阅核对主分析原文和具体调整条款。若两种口径仅见于同一条规则，可选择“逐段编写”。']:[])
  ];
  const main=zhPlanRule(p,p.primaryId);
  const ready=!!(main && p.variants.size && reviewed && !blockers.length);
  const picked=p.rules.filter(rule=>rule.id!==p.primaryId);
  const showSpecial=zhState.sensitivityReadiness?.available_methods?.includes('study');
  return `<section class="zh-exp-card zh-study-sens-config zh-plan-section" id="zh-plan-start">
    <div class="zh-exp-card-head"><div><h3>1　选择主分析和调整条款</h3>
      <p>从已核对的 SAP 原文中选择。每条调整单独生成一份程序，均从同一版主程序出发。</p></div>
      ${zhStatus('neutral',p.rules.length+' 条已核对原文')}</div>
    ${showSpecial?'<p class="zh-exp-notice">本轮资料还支持 ORR/BOR 三方案。要使用这套研究方法，请在上方“编制方法”选择该项。</p>':''}
    ${p.estimand?`<div class="zh-exp-notice"><b>已带入估计目标 · ${zhEsc(p.estimand.attribute)}</b>
      <p>主分析　${zhEsc(p.estimand.review[0].value)}</p><p>调整后　${zhEsc(p.estimand.review[1].value)}</p>
      请对照下方两条原文核实主程序适用范围。<button class="btn small" onclick="nav('estimand')">查看估计目标</button></div>`:''}
    ${zhPlanNotes(blockers)}
    ${zhPlanNotes(reviewed?.environment_warnings)}
    ${p.rules.length<2?'<button class="btn small" onclick="zhReviewVariant(&quot;&quot;)">前往规则审阅</button>':''}
    ${!reviewed && zhSensitivityPrimary()?`<p>${zhEsc(zhState.sensitivityPrimaryReviewError||'正在检查主程序…')}
      ${zhState.sensitivityPrimaryReviewError?'<button class="btn small" onclick="zhInspectSensitivityPrimary()">重试主程序检查</button>':''}</p>`:''}
    <fieldset ${p.busy?'disabled':''}>
    <label class="zh-study-sens-field"><b>主分析依据</b>
      <select id="zh-plan-primary-rule" onchange="zhPlanSelect(this.value)">
        <option value="">选出描述主要结果如何计算的条款</option>
        ${p.rules.map(r=>`<option value="${zhEsc(r.id)}" ${p.primaryId===r.id?'selected':''}>${zhEsc(r.id+' · '+r.text.slice(0,120))}</option>`).join('')}
      </select>
    </label>
    ${main?`<div class="zh-plan-quote"><small>${zhPlanReference(main)}</small><p>${zhEsc(main.text)}</p></div>
      <h4>本轮要编制的调整方案</h4>
      <p>逐条选择写明如何调整的原文。总括句和章节标题不能说明具体改法。</p>
      ${picked.length>8?'<input type="search" class="zh-plan-filter" placeholder="筛选已核对条款" oninput="zhFilterPlanRows(this.value)">':''}
      <div class="zh-plan-rules">${picked.map(rule=>`<label class="zh-plan-row">
        <input type="checkbox" class="zh-plan-rule" value="${zhEsc(rule.id)}" ${p.variants.has(rule.id)?'checked':''} onchange="zhPlanToggleRule(this)">
        <span><small>${zhPlanReference(rule)}</small>${zhEsc(rule.text)}</span>
      </label>`).join('')}</div>`:''}
    </fieldset>
    <div class="zh-exp-actions">
      <button id="zh-plan-prepare" class="btn primary" onclick="zhPreparePlan()" ${!ready||p.busy||p.planId?'disabled':''}>${p.busy==='prepare'?'正在定位代码…':'生成修改建议'}</button>
      <span class="zh-exp-hint" id="zh-plan-count">${main?zhPlanSelectionLabel(p):'请先选择主分析依据。'}</span></div>
    <div id="zh-plan-error" role="alert">${!p.planId&&p.errors?`<div class="zh-exp-error">${zhEsc(p.errors)}</div>`:''}</div>
  </section>`;
}

function zhPlanSelectionLabel(p) {
  return p.variants.size?'已选 '+p.variants.size+' 项调整 · 本地检查，无需模型':'请至少选一条调整依据。';
}
function zhPlanReference(rule) {
  return zhEsc([rule.id,rule.source,rule.location].filter(Boolean).join(' · '));
}
function zhPlanNotes(messages) {
  return messages?.length?`<ul class="zh-exp-notice">${messages.map(v=>`<li>${zhEsc(v)}</li>`).join('')}</ul>`:'';
}
function zhFilterPlanRows(query) {
  for (const row of document.querySelectorAll('.zh-plan-row')) {
    row.hidden=!row.textContent.toLowerCase().includes(query.trim().toLowerCase());
  }
}
function zhPlanSelect(value) {
  const old=zhState.sensitivityPlan;
  if (old.primaryId===value) return;
  if(old.estimand && zhState.estimand) zhState.estimand.handoff=null;
  const p=zhState.sensitivityPlan=zhNewPlan();
  p.primaryId=value;
  zhRefreshEntry();
}
function zhPlanToggleRule(input) {
  let p=zhState.sensitivityPlan;
  if (p.variants.size>=20&&input.checked) {
    input.checked=false;
    toast('一次最多编制 20 个方案，请分批选择。');
    return;
  }
  if (p.planId) {
    const next=zhNewPlan();
    next.primaryId=p.primaryId;
    next.estimand=p.estimand;
    next.variants=new Set(p.variants);
    p=zhState.sensitivityPlan=next;
  }
  if(p.estimand?.target===input.value && !input.checked){
    p.estimand=null;
    if(zhState.estimand) zhState.estimand.handoff=null;
  }
  if(input.checked) p.variants.add(input.value);
  else p.variants.delete(input.value);
  p.errors='';
  const query=document.querySelector('.zh-plan-filter')?.value;
  const offset=document.querySelector('.zh-plan-rules')?.scrollTop;
  zhRefreshEntry();
  if(query && document.querySelector('.zh-plan-filter')) {
    document.querySelector('.zh-plan-filter').value=query;
    zhFilterPlanRows(query);
  }
  const rules=document.querySelector('.zh-plan-rules');
  if(rules) rules.scrollTop=offset||0;
}

function zhPlanRequest(p) {
  return {
    primary_program:zhPrimarySnapshot(zhSensitivityPrimary()),
    confirmed_rule_ids:[p.primaryId,...p.variants],
    primary_rule_id:p.primaryId,variant_rule_ids:[...p.variants]
  };
}

async function zhPreparePlan() {
  const p=zhState.sensitivityPlan;
  if(!p||p.busy||p.planId||!p.primaryId||!p.variants.size) return;
  p.busy='prepare'; p.errors='';
  const body=zhPlanRequest(p);
  zhRefreshEntry();
  try {
    const documents=await zhSensitivityPayload();
    if(zhState.sensitivityPlan!==p) return;
    const plan=await zhRequest('/api/sdtm/sensitivity-plan',{...documents,...body});
    if(zhState.sensitivityPlan!==p) return;
    p.planId=plan.plan_id;
    p.warnings=plan.warnings;
    p.datasets=plan.datasets;
    p.scenarios=plan.scenarios.map(s=>({...s,confirmed:false,ai:null,consent:false,
      attribute:p.estimand?.target===s.rule_id?zhEstDescription(p.estimand):s.attribute,
      source:s.patches.length?'本地匹配':'待补充'}));
  } catch(e) {p.errors=e.message;}
  finally {
    p.busy='';
    if(zhState.sensitivityPlan===p && state.page==='validation') {
      zhRefreshEntry();
      zhPlanGoTo(p.planId?'zh-plan-review':'zh-plan-error');
    }
  }
}

function zhPlanPatchesComplete(s) {
  return Boolean(s.attribute.trim() && s.patches.length && s.patches.every(edit=>
    ['affected_step','rationale','before','after','evidence_quote'].every(k=>edit[k]?.trim())
    &&edit.before.trim()!==edit.after.trim()));
}

function zhPlanImpact(edit) {
  const formatRange=(a,b)=>a===b?String(a):a+'–'+b;
  return `${edit.line_start?`<span>主程序第 ${formatRange(edit.line_start,edit.line_end)} 行${edit.new_line_start?' → 候选第 '+formatRange(edit.new_line_start,edit.new_line_end)+' 行':''}</span>`:''}
    ${edit.upstream?.length?`<p>上游来源　${zhEsc(edit.upstream.join('，'))}</p>`:''}
    ${edit.downstream?.length?`<p>下游步骤　${zhEsc(edit.downstream.join('，'))}</p>`:''}`;
}

function zhPlanCode(edit,i,j) {
  const field=(k,label,rows)=>`<label class="zh-study-sens-field"><b>${label}</b>
    <textarea rows="${rows}" spellcheck="false" oninput="zhEditPlan(${i},${j},'${k}',this.value)">${zhEsc(edit[k])}</textarea>
  </label>`;
  return `<div class="zh-plan-edit" data-edit="${j}">
    <div class="zh-exp-card-head"><b>改动 ${j+1}</b><button class="btn small" onclick="zhPlanChangeEdits(${i},${j})">移除改动</button></div>
    <div class="zh-plan-locations">${zhPlanImpact(edit)}</div>
    <div class="zh-study-sens-grid">
      ${field('before','主程序原代码',Math.max(2,Math.min(8,edit.before.split('\n').length+1)))}
      ${field('after','拟调整为',Math.max(2,Math.min(8,edit.after.split('\n').length+1)))}
    </div>
    <div class="zh-study-sens-grid">
      ${field('affected_step','影响步骤',2)}
      ${field('rationale','修改理由',2)}
    </div>
  </div>`;
}

function zhPlanModel(s,i) {
  const answer=s.ai;
  return `<details class="zh-plan-ai" ${answer||s.aiBusy?'open':''}>
    <summary>可选 AI 辅助 · 根据本方案原文建议改法</summary>
    <p>请先填写调整属性。模型会收到调整属性中的文字、本轮主程序、相关字段定义、主分析条款和当前一条调整依据。建议须核对后才能使用。</p>
    <label class="zh-plan-row"><input type="checkbox" class="zh-plan-auth" ${s.consent?'checked':''} ${s.aiBusy?'disabled':''}
      onchange="zhPlanConsent(${i},this.checked)">我已核对主程序与两条依据，并获准将上述材料发给已配置的模型服务。</label>
    <button class="btn small zh-plan-ask" ${!s.consent||!s.attribute.trim()||s.aiBusy?'disabled':''}
      onclick="zhPlanAsk(${i})">${s.aiBusy?'正在请求模型…':'请求本方案的修改建议'}</button>
    <div class="zh-plan-answer">${answer?`<p>${zhEsc(answer.error||'本次可回查的建议共 '+answer.suggestions.length+' 项。')}
        ${answer.model_invocation_id?`<a href="/api/ai/manifest/${encodeURIComponent(answer.model_invocation_id)}" target="_blank" rel="noopener">查看调用记录</a>`:''}</p>
      ${zhPlanNotes(answer.blockers)}
      ${(answer.suggestions||[]).map(row=>`<p>${zhEsc(row.rationale)} · ${zhEsc(row.evidence_quote)}</p>
        <pre>${zhEsc(row.before)}\n↓\n${zhEsc(row.after)}</pre><small>${zhEsc(row.field_references?.join('、'))}</small>`).join('')}
      ${answer.suggestions?.length&&!answer.blockers?.length?`<button class="btn small" onclick="zhPlanUseAI(${i})">用本组建议替换该方案的草稿</button>`:''}`:''}</div>
  </details>`;
}

function zhPlanScenario(p,s,i) {
  const rule=zhPlanRule(p,s.rule_id);
  return `<article class="zh-plan-scenario" id="zh-plan-item-${i}">
    <div class="zh-exp-card-head"><h3>方案 ${i+1} · ${zhEsc(rule.id)}</h3>${zhStatus(s.patches.length?'neutral':'warn',s.source)}</div>
    <div class="zh-plan-quote"><small>${zhPlanReference(rule)}</small><p>${zhEsc(rule.text)}</p></div>
    ${zhPlanNotes(s.warnings.filter(w=>!p.warnings?.includes(w)))}
    <fieldset ${p.busy||s.aiBusy?'disabled':''}>
      <label class="zh-study-sens-field"><b>调整属性</b>
        <input value="${zhEsc(s.attribute)}" placeholder="按本研究规定填写，例如分析人群、观察时间、缺失处理" maxlength="300" oninput="zhEditPlan(${i},-1,'attribute',this.value)">
      </label>
      ${s.patches.map((edit,j)=>zhPlanCode(edit,i,j)).join('')}
      <button class="btn small" onclick="zhPlanChangeEdits(${i},-1)" ${s.patches.length>=20?'disabled':''}>＋ 添加代码改动</button>
      ${zhPlanModel(s,i)}
      <label class="zh-plan-row zh-plan-check">
        <input type="checkbox" class="zh-plan-confirm" ${s.confirmed?'checked':''} ${zhPlanPatchesComplete(s)&&p.datasets.length?'':'disabled'}
          onchange="zhConfirmPlanItem(${i},this.checked)">
        <span>我已核对主程序版本、条款和本方案的改动，选入本次生成。</span>
      </label>
      <small class="zh-plan-gap">${!p.datasets.length?'未识别到匹配的 ADaM 数据集。':zhPlanPatchesComplete(s)?'':'请补齐调整属性和代码改动，再逐项核对。'}</small>
    </fieldset>
  </article>`;
}

function zhPlanResults(p) {
  if(!p.programs.length) return '';
  return `<section class="zh-exp-card zh-plan-section" id="zh-plan-output">
    <div class="zh-exp-card-head"><h2>已生成 ${p.programs.length} 份敏感性 SAS 候选</h2>${zhStatus('warn','SAS 未运行')}</div>
    <p>每份程序都与主程序单独比较。请在运行前核查下游计算、宏依赖和输出内容。</p>
    ${p.programs.map((program,k)=>{
      const index=p.scenarios.findIndex(s=>s.rule_id===program.rule_id);
      const change=program.adjustment;
      return `<article class="zh-plan-result">
        <div class="zh-exp-card-head"><h3>方案 ${index+1} · ${zhEsc(change.attribute)}</h3>
        ${zhStatus('neutral',program.test_source?'测试材料 · 候选未运行':'待独立复核')}</div>
        <p>主分析　${zhEsc(change.primary_definition)}</p><p>本方案　${zhEsc(change.sensitivity_definition)}</p>
        <small>${zhPlanReference(zhPlanRule(p,program.rule_id))}</small>
        ${program.patches.map(edit=>`<div class="zh-plan-locations">${zhPlanImpact(edit)}<p>${zhEsc(edit.rationale)}</p></div>`).join('')}
        ${zhPlanNotes([...(program.warnings||[]),...(program.impact?.warnings||[])])}
        <pre class="zh-plan-diff">${zhEsc(program.diff)}</pre>
        <details><summary>查看完整 SAS 和版本依据</summary>
          <p>主程序 ${zhEsc(program.base_snapshot_id)} · ${zhPlanReference(zhPlanRule(p,program.primary_rule_id))}</p>
          <p>候选 SHA-256 ${zhEsc(program.program_sha256)}</p><pre>${zhEsc(program.program)}</pre>
        </details>
        <div class="zh-plan-buttons"><button class="btn primary" onclick="zhPlanDownload(${k},'sas')">下载 SAS 候选</button>
          <button class="btn small" onclick="zhPlanDownload(${k},'diff')">下载代码差异</button>
          <button class="btn small" onclick="zhPlanDownload(${k},'json')">下载修改依据</button></div></article>`;
    }).join('')}
  </section>`;
}

function zhPlanDownload(k,kind) {
  const p=zhState.sensitivityPlan;
  const item=p?.programs[k];
  if(!item) return;
  const contents=kind==='sas'?item.program:kind==='diff'?item.diff:JSON.stringify({
    ...item, plan_id:p.planId, estimand_review:p.estimand?.target===item.rule_id?p.estimand:undefined, source_file:zhSensitivityPrimary()?.source_file,
    proposal_source:p.scenarios.find(s=>s.rule_id===item.rule_id)?.source
  },null,2);
  zhDownloadText((item.test_source?'test_':'')+'sensitivity_'+item.rule_id+'_'+item.program_sha256.slice(0,8)+'.'+kind,contents);
}

function zhPlanView() {
  if(!zhSensitivityPrimary()) return '';
  const p=zhState.sensitivityPlan??=zhNewPlan(true);
  const count=p.scenarios.filter(s=>s.confirmed).length;
  return zhPlanStart(p)+(!p.planId?'':`<section class="zh-exp-card zh-study-sens-config zh-plan-section" id="zh-plan-review">
    <h3>2　核对每个方案的改动</h3>
    <p>主程序与本轮 ADaM 定义匹配到 ${p.datasets.length} 个数据集。展开可查字段。</p>
    ${p.datasets.map(ds=>`<details><summary>${zhEsc(ds.name)} · ${ds.fields.length} 个字段</summary><p>${zhEsc(ds.fields.join('、'))}</p></details>`).join('')}
    ${zhPlanNotes(p.warnings)}
    ${p.scenarios.map((s,i)=>zhPlanScenario(p,s,i)).join('')}
    <div id="zh-plan-message" role="alert">${p.errors?`<div class="zh-exp-error">${zhEsc(p.errors)}</div>`:''}</div>
    <div class="zh-exp-actions">
      <button class="btn primary" id="zh-plan-generate" onclick="zhGeneratePlan()" ${p.busy||p.scenarios.some(s=>s.aiBusy)||!count?'disabled':''}>${p.busy==='generate'?'正在编制…':'生成已确认方案的 SAS 候选'}</button>
      <span class="zh-exp-hint" id="zh-plan-selected">本次选入 ${count} / ${p.scenarios.length} 份</span>
    </div>
  </section>${zhPlanResults(p)}`);
}

function zhPlanClearResults(p) {
  p.revision++;
  p.programs=[];
  p.errors='';
  document.getElementById('zh-plan-output')?.remove();
  document.getElementById('zh-plan-message')?.replaceChildren();
  zhSyncValidationStatus();
}

function zhPlanRefreshActions(p) {
  const count=p.scenarios.filter(s=>s.confirmed).length;
  const btn=document.getElementById('zh-plan-generate');
  if(!btn) return;
  btn.disabled=!!p.busy||!count||p.scenarios.some(s=>s.aiBusy);
  document.getElementById('zh-plan-selected').textContent=`本次选入 ${count} / ${p.scenarios.length} 份`;
}

function zhConfirmPlanItem(i,checked) {
  const p=zhState.sensitivityPlan;
  const s=p.scenarios[i];
  s.confirmed=checked && zhPlanPatchesComplete(s);
  zhPlanClearResults(p);
  zhPlanRefreshActions(p);
}

function zhEditPlan(i,j,key,value) {
  const p=zhState.sensitivityPlan, s=p.scenarios[i];
  const el=document.getElementById('zh-plan-item-'+i);
  if(j<0) s.attribute=value;
  else {
    s.patches[j][key]=value;
    if(['before','after'].includes(key)) {
      for(const field of ['line_start','line_end','new_line_start','new_line_end','upstream','downstream']) delete s.patches[j][field];
      el.querySelector(`[data-edit="${j}"] .zh-plan-locations`)?.replaceChildren();
    }
  }
  s.source='人工修订';
  el.querySelector('.zh-exp-status').textContent=s.source;
  s.consent=false; s.ai=null;
  el.querySelector('.zh-plan-answer').replaceChildren();
  el.querySelector('.zh-plan-auth').checked=false;
  el.querySelector('.zh-plan-ask').disabled=true;
  const box=el.querySelector('.zh-plan-confirm');
  box.checked=false;
  box.disabled=!zhPlanPatchesComplete(s)||!p.datasets.length;
  el.querySelector('.zh-plan-gap').textContent=box.disabled?'请核对数据集、调整属性、代码与修改原因。':'';
  zhConfirmPlanItem(i,false);
}

function zhPlanChangeEdits(i,j) {
  const p=zhState.sensitivityPlan, s=p.scenarios[i];
  if(j<0) {
    if(s.patches.length>=20) return;
    s.patches.push({rule_id:s.rule_id,evidence_quote:s.sensitivity_definition,
      affected_step:'',rationale:'',before:'',after:''});
  } else s.patches.splice(j,1);
  s.source='人工修订';
  s.confirmed=false; s.ai=null; s.consent=false;
  zhPlanClearResults(p);
  zhRefreshEntry();
  zhPlanGoTo('zh-plan-item-'+i);
}

function zhPlanConsent(i,checked) {
  const s=zhState.sensitivityPlan.scenarios[i];
  s.consent=checked;
  document.querySelector('#zh-plan-item-'+i+' .zh-plan-ask').disabled=!checked||!s.attribute.trim();
}

async function zhPlanAsk(i) {
  const p=zhState.sensitivityPlan, s=p.scenarios[i];
  if(!s.consent||!s.attribute.trim()||s.aiBusy||p.busy) return;
  const request={
    confirmed_rule_ids:[p.primaryId,s.rule_id], target_rule_id:s.rule_id,
    primary_program:zhPrimarySnapshot(zhSensitivityPrimary()),
    adjustment:{attribute:s.attribute,primary_definition:s.primary_definition,
      sensitivity_definition:s.sensitivity_definition,specification_confirmed:true},
    primary_program_reviewed:true,model_use_confirmed:true
  };
  s.consent=false; s.aiBusy=true; s.ai=null; s.confirmed=false;
  zhPlanClearResults(p);
  zhRefreshEntry();
  try {
    const docs=await zhSensitivityPayload();
    if(zhState.sensitivityPlan!==p) return;
    const result=await zhRequest('/api/sdtm/sensitivity-ai-suggest',{...docs,...request});
    s.ai=result;
  } catch(e) {s.ai={error:e.message,suggestions:[]};}
  finally {
    s.aiBusy=false;
    if(zhState.sensitivityPlan===p&&state.page==='validation') zhRefreshEntry();
  }
}

function zhPlanUseAI(i) {
  const p=zhState.sensitivityPlan, s=p.scenarios[i];
  if(s.ai?.blockers?.length||!s.ai?.suggestions?.length||s.ai.suggestions.some(v=>v.rule_id!==s.rule_id)) return;
  s.patches=s.ai.suggestions.map(edit=>({...edit}));
  s.source='模型建议 · '+s.ai.model_invocation_id;
  s.ai=null; s.confirmed=false; s.consent=false;
  zhPlanClearResults(p);
  zhRefreshEntry();
  zhPlanGoTo('zh-plan-item-'+i);
}

async function zhGeneratePlan() {
  const p=zhState.sensitivityPlan;
  if(!p||p.busy||!p.planId||p.scenarios.some(s=>s.aiBusy)) return;
  const scenarios=p.scenarios.filter(s=>s.confirmed).map(s=>({
    rule_id:s.rule_id, attribute:s.attribute, primary_definition:s.primary_definition,
    sensitivity_definition:s.sensitivity_definition,confirmed:s.confirmed,
    patches:s.patches.map(({rule_id,evidence_quote,affected_step,rationale,before,after})=>
      ({rule_id,evidence_quote,affected_step,rationale,before,after}))
  }));
  if(!scenarios.length) return;
  const body={...zhPlanRequest(p),plan_id:p.planId,primary_program_reviewed:true,scenarios};
  p.busy='generate'; p.programs=[];p.errors='';
  const revision=p.revision;
  const current=()=>zhState.sensitivityPlan===p&&p.revision===revision;
  zhRefreshEntry();
  try {
    const docs=await zhSensitivityPayload();
    if(!current()) return;
    const result=await zhRequest('/api/sdtm/generate-sensitivity-candidate',{...docs,...body});
    if(!current()) return;
    p.programs=result.programs;
    zhPersistCurrentSnapshot();
  } catch(e) {if(current()) p.errors=e.message;}
  finally {
    p.busy='';
    if(current()&&state.page==='validation') {
      zhRefreshEntry();
      zhPlanGoTo(p.errors?'zh-plan-message':'zh-plan-output');
    }
  }
}
