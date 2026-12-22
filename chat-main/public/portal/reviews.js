(() => {
  'use strict';
  const trigger = document.querySelector('[data-upload="reviews"]');
  const mount = document.getElementById('reviewPageMount');
  if (!mount && !trigger) return;
  const standalone=!!mount;
  const API = '/api/reviews/stars';
  const background = document.querySelector('.page');
  const create = (tag, attrs = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    node.append(...children);
    return node;
  };
  const button = (id, text, cls = 'store-action') => create('button', {id, type:'button', class:cls}, text);
  const input = (id, type = 'text', extra = {}) => create('input', {id, type, ...extra});
  const field = (title, node, hint='') => create('label', {class:'review-field'}, create('span',{class:'review-field-label'},title),create('span',{class:'review-field-control'},node,...(hint?[create('span',{class:'review-field-hint'},hint)]:[])));
  const modal = create('div', standalone?{class:'review-modal review-page'}:{id:'reviewDialog', class:'modal review-modal', role:'dialog', 'aria-modal':'true', 'aria-labelledby':'reviewTitle'});
  modal.hidden = !standalone;
  const close = standalone?null:button('reviewClose', '×', 'close-btn');
  if(close)close.setAttribute('aria-label','关闭点评分析');
  const reviewIntro=create('p', {id:'reviewIntro',class:'review-intro'}, '星级评价与点评分析相互独立：可只做星级表，也可单独上传原始点评确认限定词、生成点评总表。');
  const panel = create('section', {class:'modal-panel'}, create('div', {class:'modal-handle'}),
    create('div', {class:'modal-head'}, create(standalone?'h1':'h2', {id:'reviewTitle'}, '点评分析 · 星级评价'), ...(close?[close]:[])),
    reviewIntro);
  const work = create('div', {id:'reviewWork'}); work.hidden = true;
  const uploadTab = button('reviewUploadTab', '星级评价', 'procurement-tab is-active');
  const storesTab = button('reviewStoresTab', '门店维护', 'procurement-tab');
  const analysisTab = button('reviewAnalysisTab', '点评分析', 'procurement-tab');
  const tabs = create('div', {class:'procurement-tabs'}, uploadTab, analysisTab, storesTab);
  const analysis = window.WuyuReviewAnalysis?.mount({create,field});
  analysisTab.hidden=!analysis;
  if(!analysis)reviewIntro.textContent='上传当月原始点评，按已确认模板生成星级评价；新月份横向追加，历史月份保留。';
  const analysisPanel = analysis?.panel || create('section',{id:'reviewAnalysisPanel'},'点评分析组件未加载，请刷新页面。');analysisPanel.hidden=true;
  const month = input('reviewMonth', 'month', {required:''});
  function previousMonth(){
    const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).formatToParts(new Date());
    let year=Number(parts.find(p=>p.type==='year').value),mon=Number(parts.find(p=>p.type==='month').value)-1;
    if(!mon){mon=12;year--;}
    return `${year}-${String(mon).padStart(2,'0')}`;
  }
  month.value=previousMonth();
  const templateInfo=create('p',{id:'reviewTemplateInfo',class:'modal-tip'});
  const templateConfirm=button('reviewTemplateConfirm','确认并保存模板版本');
  const templateDownload=create('a',{id:'reviewTemplateDownload',href:API+'/template/download'},'下载已确认模板');templateDownload.hidden=true;
  const templatePanel=create('section',{class:'review-template'},create('h3',{},'模板版本'),templateInfo,create('div',{class:'store-form-actions'},templateConfirm,templateDownload));
  const file = input('reviewRaw','file',{accept:'.xlsx',required:''});
  const templateFile = input('reviewTemplateFile','file',{accept:'.xlsx'});
  const templatePreview=create('section',{id:'reviewTemplatePreview',class:'review-template-preview','aria-live':'polite'});templatePreview.hidden=true;
  const replace = input('reviewReplace','checkbox');
  const generate = create('button',{id:'reviewGenerate',type:'submit',class:'send-btn'},'生成星级评价表');
  const upload = create('form',{id:'reviewUpload',class:'store-form review-upload-form'},field('统计月份',month),field('原始点评文件',file,'支持 .xlsx，单个文件最大 32MB'),
    field('上传最新模板（选填）',templateFile,'不上传时使用已保存模板；上传前预检门店和区域，新增门店须确认预计开放月份。'),templatePreview,
    create('label',{class:'review-check'},replace,'重算所选月份（仅更新所选月份，其他月份数据不变）'),generate);
  const status = create('p',{id:'reviewStatus',role:'status','aria-live':'polite',class:'review-status'});
  const alerts = create('div',{id:'reviewAlerts',class:'review-alerts'});alerts.hidden=true;
  const download = create('a',{id:'reviewDownload',class:'review-download'},'下载星级评价 Excel');download.hidden=true;
  const refresh = button('reviewRefresh','刷新任务状态');refresh.hidden=true;
  const uploadPanel = create('section',{id:'reviewUploadPanel'},upload,templatePanel,create('div',{class:'review-result'},status,alerts,create('div',{class:'review-result-actions'},download,refresh)),create('p',{class:'modal-tip'},'下载表仅展示到所选月份；停用门店从生效月起留空，历史月份保留。'));
  const storeName=input('reviewStoreName','text',{required:'',maxlength:'120',placeholder:'例如：示例甲店（示范门店）'});
  const brand=create('select',{id:'reviewStoreBrand',required:''});
  const region=create('select',{id:'reviewStoreRegion',required:''});
  const start=input('reviewStoreStart','month',{required:''});start.value=month.value;
  const storeSave=create('button',{id:'reviewStoreSave',type:'submit',class:'send-btn'},'保存新增门店');
  const cancel=button('reviewStoreCancel','取消编辑','store-cancel');cancel.hidden=true;
  const storeNote=create('p',{class:'modal-tip'},'门店维护与已保存模板同步。模板中已开放的门店正常统计；未开放门店保留模板行，开放前的评论只提示数量，不计入星级表。停用月份起留空，历史月份保留。');
  const storeForm=create('form',{id:'reviewStoreForm',class:'store-form'},field('门店全名',storeName,'按完整名称和已有别名查重，不同门店分别保留'),field('品牌',brand),field('区域',region),field('投入使用月份',start,'该月起纳入统计；此前评论只提示数量，不计入星级表。'),create('div',{class:'store-form-actions'},storeSave,cancel));
  const search=input('reviewStoreSearch','search',{placeholder:'搜索门店','aria-label':'搜索门店'});
  const endMonth=input('reviewStoreEnd','month',{required:''});endMonth.value=month.value;
  const storeStatus=create('p',{id:'reviewStoreStatus',role:'status','aria-live':'polite'});
  const list=create('div',{id:'reviewStores',class:'store-list'});
  const storePanel=create('section',{id:'reviewStorePanel'},storeNote,storeForm,storeStatus,field('停用／删除生效月份',endMonth),create('div',{class:'store-maintenance-toolbar'},search),list);storePanel.hidden=true;
  work.append(tabs,uploadPanel,analysisPanel,storePanel);
  const errorLine=create('p',{id:'reviewError',role:'alert',class:'review-error'});
  panel.append(work,errorLine);modal.append(panel);(mount||document.body).append(modal);
  if(!standalone)trigger.setAttribute('aria-controls','reviewDialog');
  let items=[],editing=null,token=null,busy=false,timer=null,config=null,lastJob=null,monthTouched=false,viewSequence=0,previousOverflow='',previousInert=false,previousHidden=null,templateSavedForJob=false;
  let pendingTemplate=null,templateSequence=0;
  let storeMutation=false;
  async function api(route,options={}) {
    let response;
    try{response=await window.fetch(API+route,{credentials:'same-origin',...options});}
    catch{
      const error=new Error('点评服务连接已断开，请检查网络或联系管理员确认服务状态。已保存的模板和结果会保留。');
      error.network=true;throw error;
    }
    let data;
    try{data=await response.json();}
    catch{
      const error=new Error(`点评服务未能正常返回结果（HTTP ${response.status}），请稍后重试或联系管理员。`);
      error.status=response.status;throw error;
    }
    if(!response.ok){
      const error=new Error(typeof data.detail==='string'?data.detail:`请求失败（${response.status}）`);error.status=response.status;throw error;
    }
    return data;
  }
  const json = (method,data) => ({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  function setBusy(value){busy=value;generate.disabled=value||(!config?.template?.confirmed&&!templateFile.files?.length);templateConfirm.disabled=value;file.disabled=value;templateFile.disabled=value;month.disabled=value;replace.disabled=value;generate.textContent=value?'正在处理，请稍候…':'生成星级评价表';}
  function renderTemplate(){
    const t=config.template;
    templateInfo.textContent=t.confirmed?`${t.filename} · ${t.version} · 保存于 ${(t.saved_at||'').replace('T',' ').slice(0,19)}`:t.awaiting_upload?'点评数据已清空，请上传最新模板建立底表，再新增门店或生成星级评价。':'请确认现有星级表样式，并保存为固定模板版本。';
    templateDownload.hidden=!t.confirmed;
  }
  function refreshOptions(){
    for(const [node,values] of [[brand,config.brands],[region,config.regions]]){
      const selected=node.value;node.replaceChildren(...values.map(value=>create('option',{value},value)));node.value=values.includes(selected)?selected:(values[0]||'');
    }
  }
  async function refreshConfig(){config=await api('/config');renderTemplate();refreshOptions();}
  function clearTemplatePreview(){pendingTemplate=null;templateSequence++;templatePreview.replaceChildren();templatePreview.hidden=true;}
  function invalidateResult(){
    lastJob=null;token=null;viewSequence++;
    if(timer)window.clearTimeout(timer);timer=null;
    alerts.replaceChildren();alerts.hidden=true;download.hidden=true;refresh.hidden=true;
    status.classList.remove('is-success');
  }
  function showTemplatePreview(preview,selected,generateAfter){
    templatePreview.replaceChildren(create('h3',{},'模板预检结果'));templatePreview.hidden=false;
    if(preview.restored_months?.length)templatePreview.append(create('p',{},'将补齐 '+preview.restored_months.join('、')+' 的表头和格式，数据根据原始点评重新计算，不复制旧结果。'));
    if(preview.restored_stores?.length)templatePreview.append(create('p',{},'将补齐已登记门店：'+preview.restored_stores.map(s=>s.name).join('、')+'。沿用门店维护中的投入使用月份，无需重复新增；当月数据按原始点评计算。'));
    if(preview.new_regions?.length)templatePreview.append(create('p',{},'新增区域：'+preview.new_regions.map(r=>r.name).join('、')));
    const months=(preview.new_stores||[]).map((store,i)=>{
      const value=input('reviewTemplateStoreMonth'+i,'month',{required:''});value.value=month.value;
      templatePreview.append(field(store.name+' · 预计开放月份',value,store.region));return value;
    });
    if(preview.missing_stores?.length){
      templatePreview.append(create('p',{class:'review-danger'},'上传模板缺少已有历史数据的门店：'+preview.missing_stores.map(s=>s.name).join('、')+'。门店登记仍保留，请使用已保存模板，或下载已确认模板修改后再上传。'));
      const useSaved=button('reviewTemplateUseSaved','使用已保存模板');useSaved.disabled=!config?.template?.confirmed;
      useSaved.addEventListener('click',()=>{if(busy)return;templateFile.value='';clearTemplatePreview();errorLine.textContent='';status.textContent='已使用当前保存的模板，门店与历史数据保留。可直接点击“生成星级评价表”。';});
      templatePreview.append(useSaved,create('a',{href:API+'/template/download'},'下载已确认模板'));
    }
    if(!preview.can_upload||preview.missing_stores?.length){pendingTemplate=null;status.textContent=preview.message||'模板未保存，请先处理预检提醒。';return;}
    pendingTemplate={preview,selected,months,generateAfter};
    templatePreview.append(create('p',{},months.length?'请逐店确认预计开放月份。模板保留门店行；开放前的评论只提示数量，不计入星级表。':'已登记门店沿用原投入使用月份，确认后补齐门店行并保存模板。'));
    const apply=button('reviewTemplateApply',months.length?'确认门店月份并保存模板':'确认补齐门店并保存模板');const dismiss=button('reviewTemplateCancel','取消','store-cancel');
    apply.addEventListener('click',async()=>{
      if(busy||!pendingTemplate)return;
      const pending=pendingTemplate;
      if(pending.months.some(value=>!/^20\d{2}-(0[1-9]|1[0-2])$/.test(value.value))){errorLine.textContent='请为每家新增门店确认有效的预计开放月份。';return;}
      if(pending.generateAfter)await submitGeneration(pending);else await saveTemplate(pending);
    });
    dismiss.addEventListener('click',()=>{if(busy)return;clearTemplatePreview();status.textContent='已取消，模板和点评均未提交。';});
    templatePreview.append(create('div',{class:'store-form-actions'},apply,dismiss));status.textContent=months.length?'模板尚未保存，请确认新增门店的预计开放月份。':'模板尚未保存，请确认补齐已登记门店。';
  }
  async function saveUploadedTemplate(generateAfter=false,approved=null){
    const selected=templateFile.files?.[0];
    if(!selected)return false;
    if(templateFile.files.length!==1||!selected.name.toLowerCase().endsWith('.xlsx'))throw new Error('请选择一个 .xlsx 最新模板文件。');
    if(selected.size>32*1024*1024)throw new Error('模板文件不能超过32MB。');
    let preview;
    if(approved){
      if(approved!==pendingTemplate||approved.selected!==selected)throw new Error('模板文件已改变，请重新预检。');
      preview=approved.preview;
    }else{
      clearTemplatePreview();const sequence=templateSequence;
      const form=new FormData();form.append('file',selected);form.append('expected_hash',config.template.candidate_hash);form.append('month',month.value);
      status.textContent='正在预检模板中的门店和区域…';
      preview=await api('/template/preview',{method:'POST',body:form});
      if(sequence!==templateSequence||templateFile.files?.[0]!==selected)return false;
      if(preview.new_stores?.length||preview.restored_stores?.length||preview.missing_stores?.length||!preview.can_upload){showTemplatePreview(preview,selected,generateAfter);return false;}
      const regions=preview.new_regions?.length?'\n新增区域：'+preview.new_regions.map(r=>r.name).join('、'):'';
      const restored=preview.restored_months?.length?'\n将补齐 '+preview.restored_months.join('、')+' 的表头和格式，数据根据原始点评重新计算，不复制旧结果。':'';
      const initial=preview.initial_store_count?'\n首次导入 '+preview.initial_store_count+' 家模板门店，保留模板已有历史。后续新店请通过门店维护设置预计开放月份。':'';
      if(!window.confirm('将所选文件保存为最新模板版本？本次及后续生成均使用此模板，旧版本保留。即使点评生成失败，新模板仍会保存。'+regions+restored+initial)){status.textContent='已取消，模板和点评均未提交。';return false;}
    }
    const newStores=(preview.new_stores||[]).map((store,i)=>({name:store.name,start_month:approved.months[i].value}));
    const form=new FormData();form.append('file',selected);form.append('expected_hash',preview.candidate_hash);form.append('confirm','true');form.append('new_stores',JSON.stringify(newStores));form.append('file_hash',preview.file_hash);form.append('month',month.value);
    status.textContent='正在保存最新模板…';
    const metadata=await api('/template/upload',{method:'POST',body:form});
    templateSavedForJob=true;templateFile.value='';clearTemplatePreview();invalidateResult();
    config.template=metadata;renderTemplate();status.textContent='模板已保存，将用于本次及后续生成。';
    await refreshConfig();await loadStores();await selectMonth();
    status.textContent='模板已保存，将用于本次及后续生成。'+status.textContent;
    return true;
  }
  async function handleTemplateConflict(error){
    if(error.status!==409)return;
    clearTemplatePreview();
    try{await refreshConfig();}catch{/* Keep the actionable original conflict message. */}
  }
  function setTab(stores){
    if(stores==='analysis'&&!analysis)stores=false;
    const full=stores==='analysis',maintenance=stores===true;
    // Star/template errors belong to their own views; analysis reports its own status.
    errorLine.hidden=full;
    uploadPanel.hidden=full||maintenance;storePanel.hidden=!maintenance;analysisPanel.hidden=!full;
    for(const [tab,active] of [[uploadTab,!full&&!maintenance],[storesTab,maintenance],[analysisTab,full]]){
      tab.classList.toggle('is-active',active);tab.setAttribute('aria-pressed',String(active));
    }
    const compact=full && !!analysis?.compact;
    reviewIntro.hidden=compact;
    document.getElementById('reviewTitle').textContent=compact?'点评分析':full?'点评分析 · 评价分析':'点评分析 · 星级评价';
    document.getElementById('reviewIntro').textContent=full?'点评分析：上传原始点评，确认限定关键词后生成点评总表。':analysis?.compact?'上传当月原件，按门店维护中的区域和门店生成星级评价表。':'星级评价：按原始星级在本地生成星级评价表；与点评分析互不强制先后。';
    if(full)analysis?.activate();
  }
  function storePeriod(s){
    const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).formatToParts(new Date());
    const current=parts.find(p=>p.type==='year').value+'-'+parts.find(p=>p.type==='month').value;
    const date=`${s.start_month.slice(0,4)}年${Number(s.start_month.slice(5))}月`;
    const startText=s.start_month==='2000-01'?'模板既有门店':
      s.start_month<=current?`${date}起投入使用`:`预计${date}投入使用`;
    return startText+(s.end_month?`；${s.end_month}${s.end_month<=current?'起已停用':'起停用'}`:'');
  }
  const storeKey=name=>String(name||'').normalize('NFKC').replace(/乙店连锁/g,'乙店').replace(/[\s·•・]/g,'').toLowerCase();
  function localDuplicate(){
    const key=storeKey(storeName.value);
    return key&&items.find(s=>s.id!==editing&&[s.name,...(s.aliases||[])].some(n=>storeKey(n)===key));
  }
  function duplicateMessage(s){return `门店已存在：${s.name}（${s.region}）。`+(s.deleted?'此门店已归档，名称保留以保护历史记录。':s.end_month?'请在下方搜索该门店，点击“恢复使用”，勿重复新增。':'请维护已有门店，勿重复新增。');}
  async function checkDuplicate(){
    const local=localDuplicate();
    if(local)return local;
    if(!storeName.value.trim())return null;
    const result=await api('/stores/check',json('POST',{name:storeName.value.trim(),exclude_id:editing}));
    return result.duplicate;
  }
  storeName.addEventListener('input',()=>{const duplicate=localDuplicate();storeStatus.textContent=duplicate?duplicateMessage(duplicate):'';});
  storeName.addEventListener('blur',async()=>{
    const name=storeName.value,ident=editing;
    try{const duplicate=await checkDuplicate();if(name===storeName.value&&ident===editing)storeStatus.textContent=duplicate?duplicateMessage(duplicate):'';}
    catch(err){if(name===storeName.value)storeStatus.textContent=err.message;}
  });
  function renderStores(){
    list.replaceChildren();const query=search.value.trim().toLowerCase();
    const visible=items.filter(s=>s.name.toLowerCase().includes(query));
    if(!visible.length){list.append(create('p',{class:'store-empty'},'没有符合条件的门店'));return;}
    for(const s of visible){
      const edit=button('','编辑');edit.hidden=!!s.locked;
      edit.disabled=storeMutation;
      edit.addEventListener('click',()=>{
        editing=s.id;storeName.value=s.name;brand.value=s.brand;region.value=s.region;start.value=s.start_month;
        for(const n of [storeName,brand,region,start])n.disabled=!!s.locked;
        storeSave.textContent='保存修改';cancel.hidden=false;storeName.focus();
      });
      const stop=button('reviewStop'+s.id,s.end_month?'恢复使用':'停用');stop.disabled=storeMutation;
      const remove=button('reviewDelete'+s.id,'删除','store-action review-danger');
      remove.disabled=storeMutation;
      stop.addEventListener('click',()=>changeState(s,false,!!s.end_month));remove.addEventListener('click',()=>changeState(s,true));
      list.append(create('div',{class:'store-row'},create('div',{class:'store-row-info'},create('strong',{},s.name),
        create('span',{},`${s.region}；${storePeriod(s)}`)),create('div',{class:'store-form-actions'},edit,stop,remove)));
    }
  }
  async function loadStores(){items=(await api('/stores')).stores;renderStores();}
  function resetStore(){editing=null;storeName.value='';start.value=month.value;storeSave.textContent='保存新增门店';cancel.hidden=true;for(const n of [storeName,brand,region,start])n.disabled=false;}
  async function changeState(s,deleting,restoring=false){
    if(storeMutation)return;
    const effective=s.end_month||endMonth.value;
    if(!/^20\d{2}-(0[1-9]|1[0-2])$/.test(effective)){storeStatus.textContent='请选择有效的生效月份。';return;}
    const action=restoring?'恢复使用':deleting?(s.locked?'删除并归档':'删除'):'停用';
    const message=restoring?`确认恢复使用“${s.name}”？\n撤销${effective}起的停用，保留原门店及投入使用月份。已生成文件保留；需要重新上传原始点评计算受影响月份。`:
      `确认${action}“${s.name}”？\n${effective}及之后不统计，重新下载的表格对应月份留空。此前历史和已生成旧文件保留。`;
    if(!window.confirm(message))return;
    storeMutation=true;storeSave.disabled=true;renderStores();
    storeStatus.textContent=`正在${action}“${s.name}”，同步模板，请稍候…`;
    storeStatus.scrollIntoView?.({block:'nearest'});
    try{
      await api('/stores/'+s.id+(restoring?'/restore':deleting?'':'/stop'),json(deleting?'DELETE':'POST',{month:effective,confirm:true}));
      resetStore();await loadStores();clearTemplatePreview();invalidateResult();await refreshConfig();await selectMonth();
      storeStatus.textContent=restoring?'门店已恢复使用，最新模板已同步。请重新上传原始点评计算受影响月份；旧下载文件保留。':`门店已${action}，最新模板已同步。请重新下载当前月份表格，旧下载文件不会被覆盖。`;
    }catch(e){storeStatus.textContent=e.message;}
    finally{storeMutation=false;storeSave.disabled=false;renderStores();}
  }
  async function selectMonth(){
    const sequence=++viewSequence,selected=month.value;
    errorLine.textContent='';
    alerts.hidden=true;alerts.replaceChildren();refresh.hidden=true;
    const available=config?.available_months||[];
    download.hidden=!available.includes(month.value);
    download.setAttribute('href',`${API}/history/download?month=${encodeURIComponent(month.value)}`);
    status.textContent=download.hidden?'所选月份尚无保存的结果，请上传该月原始点评。':`${month.value}及以前的星级数据已保存，可下载。后续月份不显示。`;
    status.classList.remove('is-success');
    if(lastJob?.month===month.value){
      reportJob(lastJob);
      if(lastJob.status==='failed')errorLine.textContent=(templateSavedForJob?'模板已保存。本次生成失败：':'')+(lastJob.error||'本次重算失败，之前保存的结果仍可下载。');
    }
    try{
      const state=await api('/history?month='+encodeURIComponent(selected));
      if(sequence!==viewSequence||selected!==month.value)return;
      download.hidden=!state.available;
      if(state.report)reportJob({status:'succeeded',month:selected,report:state.report});
    }catch(e){if(sequence===viewSequence)errorLine.textContent=e.message;}
  }
  function reportJob(job){
    alerts.replaceChildren();download.hidden=true;alerts.hidden=true;
    status.classList.toggle('is-success',job.status==='succeeded');
    if(job.status==='running'){
      setBusy(true);
      const wait=job.model_retry_at?`，约 ${Math.max(0,Math.ceil(job.model_retry_at-Date.now()/1000))} 秒后继续`:'';
      status.textContent=(job.stage||'正在本地生成星级评价表')+wait+'。可稍后回来查看。';return false;
    }
    setBusy(false);refresh.hidden=false;
    if(job.status!=='succeeded'){
      status.textContent=(templateSavedForJob?'模板已保存。':'')+(job.error||'生成失败，请重新上传。');
      for(const row of job.report?.errors||[])alerts.append(create('p',{},`原始第${row.row}行：${row.reason}`));
      alerts.hidden=!alerts.children.length;return true;
    }
    const r=job.report;
    status.textContent=`${job.month} 已生成并保存。原始 ${r.raw_count} 条，纳入 ${r.matched_count} 条，排除 ${r.excluded_count} 条。参与统计 ${r.store_count} 家门店。星级表可下载；如需主题与限定统计，可切换到“点评分析”单独上传同一或任意原始文件。`;
    if(r.platform_filter_applied)status.textContent+=` 来源筛选：点评 ${r.platform_included_count} 条，非点评已排除 ${r.platform_excluded_count} 条。`;
    if(r.preopening?.length){
      alerts.hidden=false;
      alerts.append(create('strong',{},'未开放门店已有评论（未计入星级表）'));
      const early=create('ul');
      early.append(...r.preopening.map(s=>create('li',{},`${s.name}：${s.count} 条；预计 ${s.start_month} 开放，模板行保留`)));
      alerts.append(early);
    }
    if(r.unmatched?.length){
      alerts.hidden=false;
      alerts.append(create('strong',{},`以下 ${r.unmatched.length} 家门店未纳入本月统计（共 ${r.unmatched.reduce((total,s)=>total+s.count,0)} 条）`),
        create('p',{},'这些评论未写入当月统计。未登记门店请先在门店维护新增并同步模板；已停用门店保留历史、当月留空。'));
      const ul=create('ul',{id:'reviewAlertList'});
      const rows=r.unmatched.map((s,i)=>{const row=create('li',{},`${s.name}：${s.count} 条；${s.reason}`);row.hidden=i>=3;return row;});
      ul.append(...rows);
      alerts.append(ul);
      if(rows.length>3){
        const toggle=button('reviewAlertsToggle',`查看全部 ${rows.length} 条提醒`,'review-alert-toggle');
        toggle.setAttribute('aria-expanded','false');toggle.setAttribute('aria-controls','reviewAlertList');
        toggle.addEventListener('click',()=>{const expanded=toggle.getAttribute('aria-expanded')!=='true';toggle.setAttribute('aria-expanded',String(expanded));rows.forEach((row,i)=>{row.hidden=!expanded&&i>=3;});toggle.textContent=expanded?'收起提醒':`查看全部 ${rows.length} 条提醒`;});
        alerts.append(toggle);
      }
    }
    download.setAttribute('href',`${API}/history/download?month=${encodeURIComponent(month.value)}`);download.hidden=false;
    return true;
  }
  async function poll(){
    if(!token)return;
    const polledToken=token;
    if(timer)window.clearTimeout(timer);
    try{
      const job=await api('/jobs/'+polledToken);
      if(token!==polledToken)return;
      errorLine.textContent='';
      lastJob=job;
      if(lastJob.status==='running'){reportJob(lastJob);timer=window.setTimeout(poll,2000);}
      else{
        const freshConfig=await api('/config');
        if(token!==polledToken)return;
        config=freshConfig;renderTemplate();refreshOptions();setBusy(false);await selectMonth();
      }
    }
    catch(e){
      if(token!==polledToken)return;
      errorLine.textContent=e.message;refresh.hidden=false;
      if(e.network){
        setBusy(true);status.textContent='任务已提交，暂时无法读取进度。连接恢复后将自动继续查询。';
        timer=window.setTimeout(poll,5000);
      }else setBusy(false);
    }
  }
  async function initialize(){
    work.hidden=false;
    try{
      config=await api('/config');work.hidden=false;errorLine.textContent='';
      if(config.template.awaiting_upload){invalidateResult();clearTemplatePreview();templateSavedForJob=false;}
      if(!monthTouched)month.value=config.default_month||previousMonth();
      start.value=month.value;endMonth.value=month.value;
      renderTemplate();setBusy(false);
      refreshOptions();
      await loadStores();
      if(config.active_job){
        token=config.active_job.token;month.value=config.active_job.month;
        start.value=month.value;endMonth.value=month.value;setBusy(true);
        await poll();
      }else{
        token=token||config.latest_job;await selectMonth();if(token)await poll();
      }
    }catch(e){errorLine.textContent=e.message;}
  }
  async function openDialog(event){
    if(event){event.preventDefault();event.stopImmediatePropagation();}
    previousOverflow=document.body.style.overflow;previousInert=background.inert;previousHidden=background.getAttribute('aria-hidden');
    background.inert=true;background.setAttribute('aria-hidden','true');document.body.style.overflow='hidden';
    modal.hidden=false;modal.classList.add('show');trigger.setAttribute('aria-expanded','true');close.focus();
    await initialize();
  }
  if(!standalone)trigger.addEventListener('click',openDialog,true);
  function hide(){
    resetStore();
    modal.hidden=true;modal.classList.remove('show');background.inert=previousInert;document.body.style.overflow=previousOverflow;
    if(previousHidden===null)background.removeAttribute('aria-hidden');else background.setAttribute('aria-hidden',previousHidden);
    trigger.setAttribute('aria-expanded','false');trigger.focus();
  }
  if(close)close.addEventListener('click',hide);
  if(!standalone)modal.addEventListener('click',e=>{if(e.target===modal)hide();});
  document.addEventListener('keydown',e=>{
    if(standalone||modal.hidden)return;
    if(e.key==='Escape'){e.preventDefault();hide();}
    if(e.key==='Tab'){
      const nodes=Array.from(modal.querySelectorAll('button,input,select,textarea,a[href]')).filter(n=>!n.disabled&&n.getClientRects().length);
      const first=nodes[0],last=nodes[nodes.length-1];
      if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}
      else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}
    }
  });
  async function saveTemplate(approved=null){
    if(busy)return;
    errorLine.textContent='';templateSavedForJob=false;setBusy(true);
    try{
      if(templateFile.files?.length){await saveUploadedTemplate(false,approved);}
      else{
        if(config.template.awaiting_upload)throw new Error('请先选择并上传最新模板文件。');
        if(!window.confirm('将当前完整历史底表保存为后端模板版本？已保存的版本和历史数据均保留。'))return;
        await api('/template/confirm',json('POST',{expected_hash:config.template.candidate_hash}));await initialize();
      }
    }catch(err){await handleTemplateConflict(err);errorLine.textContent=(templateSavedForJob?'模板已保存，但刷新失败：':'')+err.message;}finally{setBusy(false);}
  }
  templateConfirm.addEventListener('click',()=>saveTemplate());
  templateFile.addEventListener('change',()=>{clearTemplatePreview();setBusy(busy);});
  month.addEventListener('change',async()=>{clearTemplatePreview();monthTouched=true;endMonth.value=month.value;if(!editing)start.value=month.value;await selectMonth();});
  uploadTab.addEventListener('click',()=>setTab(false));
  storesTab.addEventListener('click',async()=>{setTab(true);try{await loadStores();}catch(e){errorLine.textContent=e.message;}});
  analysisTab.addEventListener('click',()=>setTab('analysis'));
  async function submitGeneration(approved=null){
    if(busy)return;errorLine.textContent='';download.hidden=true;alerts.hidden=true;
    const raw=file.files?.[0];
    if(!raw||file.files.length!==1||!raw.name.toLowerCase().endsWith('.xlsx')){errorLine.textContent='请选择一个 .xlsx 原始点评文件。';return;}
    if(raw.size>32*1024*1024){errorLine.textContent='原始文件不能超过32MB。';return;}
    const form=new FormData();form.append('month',month.value);form.append('replace_month',String(replace.checked));form.append('file',raw);
    setBusy(true);templateSavedForJob=false;
    try{
      if(templateFile.files?.length&&!(await saveUploadedTemplate(true,approved))){setBusy(false);return;}
      status.textContent=templateSavedForJob?'模板已保存，正在上传原始点评…':'正在上传原始点评…';
      const result=await api('/jobs',{method:'POST',body:form});token=result.token;
      try{window.localStorage.setItem('wuyuReviewJob',token);}catch{/* storage may be disabled */}
      await poll();
    }catch(err){
      await handleTemplateConflict(err);setBusy(false);errorLine.textContent=err.message;
      status.textContent=err.network
        ?(templateSavedForJob?'模板已保存。':'')+'暂时无法确认本次提交状态，请恢复连接后重新打开点评页面核对。'
        :templateSavedForJob?'模板已保存，本次点评未提交成功。后续生成仍使用新模板。':'未提交成功。';
    }
  }
  upload.addEventListener('submit',async e=>{e.preventDefault();await submitGeneration();});
  refresh.addEventListener('click',poll);
  cancel.addEventListener('click',resetStore);
  search.addEventListener('input',renderStores);
  brand.addEventListener('change',()=>{region.value=brand.value==='示例甲店'?'示例甲店区域1':brand.value;});
  storeForm.addEventListener('submit',async e=>{
    e.preventDefault();if(storeMutation)return;storeSave.disabled=true;storeStatus.textContent='';
    const body={name:storeName.value.trim(),brand:brand.value,region:region.value,start_month:start.value};
    try{const duplicate=await checkDuplicate();if(duplicate){storeStatus.textContent=duplicateMessage(duplicate);return;}
      await api(editing?'/stores/'+editing:'/stores',json(editing?'PATCH':'POST',body));resetStore();await loadStores();clearTemplatePreview();invalidateResult();await refreshConfig();await selectMonth();storeStatus.textContent='门店已保存，最新模板已同步；投入使用前的评论只提示数量，不计入星级表。';}
    catch(err){storeStatus.textContent=err.message;}finally{storeSave.disabled=false;}
  });
  if(new URLSearchParams(window.location.search||'').get('reviewTab')==='analysis')setTab('analysis');
  if(standalone)initialize();
  else if(new URLSearchParams(window.location.search||'').get('reviews')==='1')openDialog();
})();
