/* This working copy belongs to a single parse. Only the reviewer can associate
   an interpretation with an original rule or send a pair to a sensitivity plan. */
const zhEstFields = {
  population:['目标人群','哪些受试者进入统计，依据哪个分析集？'],
  treatment:['治疗条件','研究治疗、对照和给药方案如何定义？'],
  endpoint:['终点变量','对每位受试者测量什么，由谁在什么时间评价？'],
  intercurrent:['伴发事件处理策略','停药、救援治疗等事件发生后怎样处理？仅有缺失值说明不足以确定策略。'],
  summary:['人群层面汇总方式','如何汇总或比较疗效？核对比例、均值差等统计量及区间。']
};
const zhEstKeys = Object.keys(zhEstFields);
const zhEstFiles = () => zhState.files.filter(item=>item.role==='screened_rules');
const zhEstSame = (a,b) => a && b && a.rule_id===b.rule_id && a.source===b.source && a.location===b.location && a.quote===b.quote && a.source_type===b.source_type;
const zhEstShort = s => s.length>110 ? s.slice(0,109)+'…' : s;
function zhEstNew(){
  return {key:'population',rows:{},pool:[],pending:'',loaded:false,error:'',warnings:[],
    calls:[],chosen:new Set(),consent:false,handoff:null};
}
function zhEstRule(c){
  if(!c?.rule_id) return null;
  const rules=zhState.result.rules.filter(r=>r.id===c.rule_id && r.source===c.source && r.location===c.location && r.source_sha256===c.source_sha256);
  return rules.length===1 ? rules[0] : null;
}
function zhEstOptions(e,key,kind){
  const group = e.pool.filter(c=>c.attribute===key && c.kind===kind);
  // Put reviewed evidence first on initial selection. Do not alter saved drafts.
  return group.slice().sort((a,b)=>Number(zhState.confirmedRules.has(b.rule_id))-Number(zhState.confirmedRules.has(a.rule_id)));
}
function zhEstDraft(e,key,kind){
  const id=key+'-'+kind;
  if(!e.rows[id]){
    const c=zhEstOptions(e,key,kind)[0]||null;
    e.rows[id]={c,value:c?.value||c?.quote||'',confirmed:false};
  }
  return e.rows[id];
}
function zhEstShow(){
  if(state.page==='estimand') zhRefreshEntry();
}
async function zhEstLoad(ai=false){
  const e=zhState.estimand;
  if(!e || e.pending || !zhState.attested) return;
  const files=zhEstFiles();
  const indices=[...e.chosen];
  if(!files.length || (ai && (!indices.length || !e.consent))) return;
  e.pending=ai?'ai':'local'; e.consent=false; e.error='';
  zhEstShow();
  try{
    const body=await zhPayload(files);
    if(zhState.estimand!==e) return;
    if(ai) Object.assign(body,{use_model:true,model_use_confirmed:true,model_source_indices:indices});
    const response=await zhRequest('/api/sdtm/estimands',body);
    if(zhState.estimand!==e) return;
    const additions=response.candidates.filter(c=>!ai || c.source_type==='ai');
    if(!ai) e.pool=[];
    for(const c of additions){
      if(!zhEstKeys.includes(c.attribute)||!['primary','sensitivity'].includes(c.kind)||!c.quote) continue;
      if(!e.pool.some(a=>a.kind===c.kind && a.attribute===c.attribute && zhEstSame(a,c) && a.value===c.value)){
        e.pool.push({...c,invocation_id:c.source_type==='ai'?response.model_invocation_id:undefined});
      }
    }
    e.loaded=true;
    e.warnings=response.warnings||[];
    if(ai){
      e.calls.push({id:response.model_invocation_id,status:response.model_status,count:additions.length});
      zhState.modelAudit=null;
      // Preserve reviewer edits. Populate only untouched, previously empty rows.
      for(const [id,row] of Object.entries(e.rows)){
        if(!row.c && !row.value && !row.edited) delete e.rows[id];
      }
    }
  } catch(err){e.error=err.message;}
  finally{
    if(zhState.estimand===e){e.pending='';zhEstShow();}
  }
}
function zhEstRevoke(ruleId){
  const e=zhState.estimand;
  if(!e) return;
  for(const row of Object.values(e.rows)){
    if(row.c?.rule_id===ruleId) row.confirmed=false;
  }
  if(e.handoff && [e.handoff.main,e.handoff.target].includes(ruleId)) e.handoff=null;
}
function zhEstInvalidateLink(e){
  if(e.handoff?.key!==e.key) return;
  e.handoff=null;
  if(zhState.sensitivityPlan?.estimand) zhState.sensitivityPlan=null;
}
function zhEstSearch(input){
  const query=input.value.trim().toLowerCase();
  const select=input.parentElement.querySelector('select');
  let matches=0;
  for(const option of select.options){
    const ok=!query || option.textContent.toLowerCase().includes(query);
    option.hidden=!ok && !option.selected && !!option.value;
    if(ok && option.value) matches++;
  }
  input.nextElementSibling.textContent=query?'匹配 '+matches+' 项，当前选项保留。请展开下拉框选择。':'';
}
function zhEstPick(kind,ref){
  const e=zhState.estimand,row=zhEstDraft(e,e.key,kind);
  let c=null;
  if(ref.startsWith('r')){
    const r=zhState.result.rules[Number(ref.slice(1))];
    if(r?.source_sha256) c={attribute:e.key,kind,rule_id:r.id,source:r.source,location:r.location,
      source_type:'manual',source_sha256:r.source_sha256,quote:r.text,value:r.text};
  } else if(ref!=='') c=e.pool[Number(ref)];
  zhEstInvalidateLink(e);
  Object.assign(row,{c,value:c?.value||c?.quote||'',confirmed:false,edited:true,ref});
  zhEstShow();
}
function zhEstEdit(kind,value){
  const e=zhState.estimand,row=zhEstDraft(e,e.key,kind);
  zhEstInvalidateLink(e);
  row.value=value;row.edited=true;
  const panel=document.getElementById('est-'+kind);
  panel.querySelector('.est-check input').disabled=!value.trim() || !row.c;
}
function zhEstConfirm(kind,yes){
  const e=zhState.estimand,row=zhEstDraft(e,e.key,kind),r=zhEstRule(row.c);
  if(yes && (!row.value.trim()||!row.c)) return;
  if(yes && r && !zhState.confirmedRules.has(r.id)){
    if(zhState.sensitivityPlan?.planId && !confirm('新增已核对规则会重置现有敏感性草稿。请先下载需保留的内容。继续确认？')){
      zhEstShow();return;
    }
    // A new rule does not change the contents of an existing primary snapshot.
    zhState.confirmedRules.add(r.id);
    zhState.selectedRuleIds.delete(r.id);
    zhResetSensitivityWork();
    zhPersistCurrentSnapshot();
  }
  if(!yes) zhEstInvalidateLink(e);
  row.confirmed=yes;
  row.time=yes?new Date().toISOString():null;
  zhEstShow();
}
function zhEstPair(e){
  const a=zhEstDraft(e,e.key,'primary'),b=zhEstDraft(e,e.key,'sensitivity');
  if(!a.confirmed||!b.confirmed) return {why:'确认本次要调整的主分析和调整依据即可，其他属性可保留待核。'};
  const one=zhEstRule(a.c),two=zhEstRule(b.c);
  if(!one||!two) return {why:'缺少唯一的规则编号。请选用已解析的 SAP 规则，或补充对应规则摘录后重新解析。'};
  if(one.id===two.id||one.text.trim().toLowerCase()===two.text.trim().toLowerCase()||a.value.trim()===b.value.trim())
    return {why:'原文或口径相同，请核实实际调整内容并选择两条不同的规则。'};
  if(![one,two].every(r=>zhState.confirmedRules.has(r.id))) return {why:'规则确认状态已改变，请重新核对两条依据。'};
  if(!zhState.result.metadata.adam?.length) return {why:'进入程序编制还需第②栏 ADaM define.xml。请先导出核对记录，补充材料并重新解析。'};
  if(!zhMainChoices().length&&!zhState.primary) return {why:'请先在代码工作台形成主程序快照，或在第⑤栏登记主程序并重新解析。'};
  return {key:e.key,main:one.id,target:two.id,attribute:zhEstFields[e.key][0],primary:one.text,sensitivity:two.text};
}
function zhEstDescription(link){
  const values=link.review.map(row=>row.value.trim().replace(/\s+/g,' '));
  const text=link.attribute+' · '+values.join(' → ');
  // The API accepts at most 300 characters. Keep both full values in the review.
  return text.length<=300?text:link.attribute;
}
function zhEstSend(){
  const e=zhState.estimand,pair=zhEstPair(e);
  if(pair.why || e.pending) return;
  if(zhState.sensitivityPlan?.planId && !confirm('切换到本组条款会替换已有方案草稿。请先下载需保留的文件。继续？')) return;
  e.handoff={...pair,review:JSON.parse(JSON.stringify([zhEstDraft(e,e.key,'primary'),zhEstDraft(e,e.key,'sensitivity')]))};
  zhState.sensitivityPlan=null;
  if(zhState.sensitivityMethod!=='generic') zhSetSensitivityMethod('generic');
  nav('validation');
}
function zhEstExport(){
  const e=zhState.estimand;
  const items=zhEstKeys.map(key=>({key,name:zhEstFields[key][0],primary:zhEstDraft(e,key,'primary'),sensitivity:zhEstDraft(e,key,'sensitivity')}));
  const materials=zhState.result.materials.filter(f=>f.role==='screened_rules').map(({filename,role,sha256})=>({filename,role,sha256}));
  zhDownloadText('估计目标核对记录.json',JSON.stringify({materials,items,model_calls:e.calls,
    generated_at:new Date().toISOString(),note:'本轮核对记录，未确认内容仅供审阅。未执行 SAS。'},null,2),'application/json');
}
function zhEstSide(e,kind){
  const row=zhEstDraft(e,e.key,kind),c=row.c,rule=zhEstRule(c),options=zhEstOptions(e,e.key,kind);
  const isMain=kind==='primary';
  const opt=(value,label,selected)=>`<option value="${value}" ${selected?'selected':''}>${zhEsc(label)}</option>`;
  const group=options.map(o=>opt(e.pool.indexOf(o),[o.source_type==='ai'?'AI':'本地',o.rule_id,o.location,zhEstShort(o.quote)].filter(Boolean).join(' · '),c===o)).join('');
  const checked=rule && zhState.confirmedRules.has(rule.id);
  const label=isMain?'主分析':'敏感性分析';
  const needsManual=!rule && c;
  const note=!c?'未选依据':row.confirmed?'已确认':'待核对';
  const sources=zhState.result.materials.filter(f=>f.role==='screened_rules');
  const supplemental=zhState.result.rules.map((r,i)=>({r,i})).filter(({r})=>
    sources.some(f=>f.filename===r.source && f.sha256===r.source_sha256) && !options.some(a=>a.rule_id===r.id));
  return `<article class="est-side" id="est-${kind}">
    <div class="est-line"><h4>${isMain?'主分析依据':'调整依据'}</h4>${zhStatus(row.confirmed?'ok':'neutral',note)}</div>
    <div class="est-field"><label for="est-select-${kind}">${label}原文 · ${options.length} 项候选</label>
      ${!row.confirmed && options.length+supplemental.length>10?`<input type="search" aria-label="筛选${label}原文" placeholder="输入规则编号、页码或开头关键词" oninput="zhEstSearch(this)"><small role="status"></small>`:''}
      <select id="est-select-${kind}" aria-label="${label}原文" onchange="zhEstPick('${kind}',this.value)" ${row.confirmed?'disabled':''}>
        <option value="">${options.length?'暂不选择':'未识别明确依据，可从其他规则选择'}</option>
        ${group?'<optgroup label="相关候选">'+group+'</optgroup>':''}
        ${supplemental.length?'<optgroup label="其他 SAP 规则 · 可按编号选择">'+supplemental.map(({r,i})=>opt('r'+i,[r.id,r.location,zhEstShort(r.text)].join(' · '),row.ref==='r'+i)).join('')+'</optgroup>':''}
      </select></div>
    ${c?`<div class="est-source"><div>${zhEsc([c.source,c.location,c.rule_id].filter(Boolean).join(' · '))}</div>
      <p>${zhEsc(c.quote)}</p>
      ${rule && rule.text!==c.quote?`<details><summary>关联规则全文</summary><p>${zhEsc(rule.text)}</p></details>`:''}
      <div>${c.source_type==='ai'?'AI 候选':c.source_type==='manual'?'手动选取':'本地候选'} · ${checked?'规则已核对':rule?'规则待核对':'仅作阅读依据'}
      ${rule?`<button class="btn small" onclick="zhEstViewRule('${kind}')">回查规则</button>`:''}</div></div>`:
      '<div class="est-missing">缺少明确依据时保留待核。可在上方选择与此属性相关的 SAP 原文。</div>'}
    <label class="est-field">${label}口径 · 可编辑
      <textarea rows="4" maxlength="3200" placeholder="填写核对说明，不确定时留空" oninput="zhEstEdit('${kind}',this.value)" ${row.confirmed?'readonly':''}>${zhEsc(row.value)}</textarea>
    </label>
    <label class="est-check"><input type="checkbox" onchange="zhEstConfirm('${kind}',this.checked)" ${row.confirmed?'checked':''} ${!row.value.trim()||!c?'disabled':''}>
      <span>${row.confirmed?'口径已确认，取消勾选可编辑':!checked && rule?'已核对原文及口径，同步标记该规则为已核对':'已核对原文及此项口径'}</span></label>
    ${needsManual?'<small>这段原文未唯一关联规则，可核对记录，暂不能带入程序。</small>':''}
  </article>`;
}
function zhEstViewRule(kind){
  const e=zhState.estimand,rule=zhEstRule(zhEstDraft(e,e.key,kind).c);
  if(!rule) return;
  zhState.query=rule.id;zhState.page=0;
  nav('rules');zhPlanGoTo('zh-exp-search');
}
function zhEstToggleFile(i,yes){
  const e=zhState.estimand;
  if(yes) e.chosen.add(i); else e.chosen.delete(i);
  e.consent=false;
  document.getElementById('est-consent').checked=false;
  document.getElementById('est-send-ai').disabled=true;
}
function zhEstAi(e,files){
  const last=e.calls[e.calls.length-1];
  return `<details class="est-ai" ${e.pending==='ai'||last||e.error?'open':''}>
    <summary>可选 AI 辅助 · 从选定材料中补充五项属性</summary>
    <p>仅将下方选中的 SAP 或方案文字送至已配置的外部模型。建议须能回查原文，不能自动覆盖已编辑的口径。</p>
    <fieldset ${e.pending?'disabled':''}>
    ${files.map((f,i)=>`<label class="est-check"><input type="checkbox" class="est-file" onchange="zhEstToggleFile(${i},this.checked)" ${e.chosen.has(i)?'checked':''}>${zhEsc(f.file.name)}</label>`).join('')}
    <label class="est-check"><input type="checkbox" id="est-consent" onchange="zhState.estimand.consent=this.checked;document.getElementById('est-send-ai').disabled=!this.checked||!zhState.estimand.chosen.size" ${e.consent?'checked':''}>已核对所选文件，并获准将其中的规则文字发送给模型服务</label>
    <button class="btn" id="est-send-ai" onclick="zhEstLoad(true)" ${e.pending||!e.consent||!e.chosen.size?'disabled':''}>${e.pending==='ai'?'正在请求模型…':'请求 AI 补充候选'}</button></fieldset>
    ${last?`<p role="status">${last.status==='succeeded'?'模型已返回':last.status==='failed'?'请求未成功':'未获得有效建议'} · 可回查的 AI 候选 ${last.count} 项。请在对应下拉框查看标有“AI”的条目。
      ${last.id?`<a target="_blank" rel="noopener" href="/api/ai/manifest/${encodeURIComponent(last.id)}">查看调用记录</a>`:''}</p>`:''}</details>`;
}
function zhEstPanel(){
  const files=zhEstFiles();
  if(!files.length || !zhState.result || !zhState.attested){
    const msg=!files.length?'请在项目资料第③栏添加研究方案或 SAP。单独提供 SAP 即可开始核对。':
      '已登记 '+files.length+' 份规则材料。请在项目资料页确认材料声明并点击“解析目前已上传材料”。';
    return `<section class="zh-exp-card"><h2>估计目标核对</h2><p>${msg}</p><button class="btn" onclick="nav('sources')">返回项目资料</button></section>`;
  }
  const e=zhState.estimand??=zhEstNew();
  if(!e.loaded && !e.pending && !e.error){
    queueMicrotask(()=>{if(zhState.estimand===e && !e.loaded && !e.pending) zhEstLoad();});
  }
  const count=zhEstKeys.filter(k=>e.rows[k+'-primary']?.confirmed).length;
  const pair=e.loaded?zhEstPair(e):null;
  return `<section class="zh-exp-card est-main"><div class="zh-exp-card-head"><div><h2>估计目标核对</h2>
    <p>本轮第③栏已登记 ${files.length} 份材料。逐项对照原文，选择本次要调整的属性。未确认的内容只供阅读。</p></div>
    ${zhStatus(count===5?'ok':'neutral','主分析已确认 '+count+' / 5')}</div>
    ${e.error?`<div class="zh-exp-error">${zhEsc(e.error)} ${!e.loaded?'<button class="btn small" onclick="zhEstLoad()">重新提取</button>':''}</div>`:''}
    ${zhPlanNotes(e.warnings)}
    ${e.loaded?`<div class="est-tabs">${zhEstKeys.map((key,i)=>{
      const num=zhEstOptions(e,key,'primary').length;
      return `<button type="button" data-est-tab="${key}" aria-pressed="${key===e.key}" onclick="zhState.estimand.key='${key}';zhEstShow()"><b>${zhEstFields[key][0]}</b>
        <small>${e.rows[key+'-primary']?.confirmed?'主分析已确认':num?num+' 项主分析候选':'待补依据'} · ${zhEstOptions(e,key,'sensitivity').length} 项调整候选</small></button>`;
    }).join('')}</div>
    <div class="est-line"><h3>${zhEstFields[e.key][1]}</h3><button class="btn small" onclick="zhEstExport()">导出核对记录</button></div>
    <div class="est-sides">${zhEstSide(e,'primary')}${zhEstSide(e,'sensitivity')}</div>
    <div class="est-foot"><div>${zhEsc(pair.why||'将带入两条已核对原文和你确认的前后口径。代码改动仍须单独核对。')}<small>本页仅保留本轮选择。重新解析或刷新前请先导出。撤销口径确认不撤销独立的规则核对。</small></div>
      <button class="btn primary" id="est-transfer" onclick="zhEstSend()" ${pair.why||e.pending?'disabled':''}>带入中心验证 →</button></div>
      ${zhEstAi(e,files)}`:e.error?'':'<p role="status">正在从本轮材料定位五项属性，不调用外部模型…</p>'}
    </section>`;
}
