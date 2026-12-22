(() => {
  'use strict';
  window.WuyuReviewAnalysis = {mount({create, field}) {
    const API='/api/reviews/analysis';
    const file=create('input',{id:'analysisFile',type:'file',accept:'.xlsx',required:'',multiple:''});
    const product=create('input',{id:'analysisProduct',type:'text',required:'',maxlength:'60',placeholder:'输入经确认的本月限定产品'});
    const generate=create('button',{id:'analysisGenerate',type:'submit',class:'send-btn'},'提交点评分析');
    const upload=create('form',{id:'analysisSourceForm',class:'store-form review-upload-form'},
      field('原始点评文件',file,'可一次上传同月多份原件，核对关键词后后台生成总表'),field('限定主题',product,'填写当月产品名称，不沿用上月限定'),generate);
    const termHeading=create('h3',{},'限定产品关键词');
    const termInfo=create('p',{id:'analysisTermInfo',class:'review-field-hint'});
    const termList=create('div',{id:'analysisTerms',class:'analysis-term-list'});
    const brand=create('select',{id:'analysisBrand',required:''});
    const confirmButton=create('button',{id:'analysisConfirm',type:'submit',class:'send-btn'},'确认关键词并生成点评文件');
    const confirmForm=create('form',{id:'analysisConfirmForm',class:'store-form'},termHeading,termInfo,field('产品所属品牌',brand,'限定统计仅纳入该品牌，请负责人确认'),termList,confirmButton);confirmForm.hidden=true;
    const status=create('p',{id:'analysisStatus',role:'status','aria-live':'polite',class:'review-status'});
    const resumeButton=create('button',{id:'analysisResume',type:'button',class:'send-btn'},'继续任务');resumeButton.hidden=true;
    const manualButton=create('button',{id:'analysisManualTerms',type:'button',class:'send-btn'},'手动填写关键词');manualButton.hidden=true;
    const newButton=create('button',{id:'analysisNew',type:'button',class:'send-btn'},'新建本月分析');newButton.hidden=true;
    const cancelButton=create('button',{id:'analysisCancel',type:'button',class:'send-btn'},'结束任务并重新开始');cancelButton.hidden=true;
    const download=create('a',{id:'analysisDownload',class:'review-download'},'下载点评分析总表');download.hidden=true;
    const recovery=create('div',{class:'store-form-actions'},cancelButton,resumeButton,manualButton,newButton);
    const panel=create('section',{id:'reviewAnalysisPanel'},upload,confirmForm,status,recovery,download);panel.hidden=true;
    let jobId=null,timer=null,revision=0,busy=false,initialized=false,draft=null,termInputs=[],analysisMode=null,restored=false,pendingConfirmation=null,pendingCancellation=null;

    async function api(route,options={}){
      let response,data;
      try{response=await window.fetch(API+route,{cache:'no-store',credentials:'same-origin',...options});}
      catch{const error=new Error('点评服务连接已断开，请检查网络或服务状态。已保存的任务会保留。');error.network=true;throw error;}
      try{data=await response.json();}
      catch{const error=new Error(`点评服务返回异常（HTTP ${response.status}），请稍后重试。`);error.status=response.status;throw error;}
      if(!response.ok){const error=new Error(typeof data.detail==='string'?data.detail:`请求失败（${response.status}）`);error.status=response.status;throw error;}
      return data;
    }
    function setBusy(value){busy=value;file.disabled=value;product.disabled=value;brand.disabled=value;generate.disabled=value||!!draft;confirmButton.disabled=value;resumeButton.disabled=value;manualButton.disabled=value;newButton.disabled=value;termInputs.forEach(input=>{input.disabled=value;});}
    function rememberJob(){try{window.localStorage.setItem('wuyuAnalysisPanelJob',jobId);}catch{}}
    function clearConfirmation(){pendingConfirmation=null;try{window.localStorage.removeItem?.('wuyuAnalysisConfirmation');}catch{}}
    function message(text,error=false){status.textContent=text;status.className=error?'review-status review-error':'review-status';}
    function invalidate(){
      if(busy)return;
      revision++;jobId=null;draft=null;termInputs=[];termList.replaceChildren();confirmForm.hidden=true;
      download.hidden=true;window.clearTimeout(timer);message('');
      cancelButton.hidden=true;
      resumeButton.hidden=true;manualButton.hidden=true;newButton.hidden=true;restored=false;
      try{window.localStorage.removeItem?.('wuyuAnalysisPanelJob');}catch{}
      clearConfirmation();setBusy(false);
    }
    function resetAfterCancellation(){
      setBusy(false);invalidate();file.value='';product.value='';cancelButton.hidden=true;cancelButton.disabled=false;
      pendingCancellation=null;
      try{window.localStorage.removeItem?.('wuyuAnalysisCancellation');}catch{}
      message('后台任务已完全结束，可以重新选择文件并提交。已保存的历史文件保留。');
    }
    async function stopAndReset(){
      if(!jobId||pendingCancellation)return;
      pendingCancellation=jobId;
      try{window.localStorage.setItem('wuyuAnalysisCancellation',jobId);}catch{}
      revision++;window.clearTimeout(timer);setBusy(true);cancelButton.disabled=true;
      confirmForm.hidden=true;clearConfirmation();
      message('正在结束后台进程并关闭自动重试，请稍候…');
      await poll(revision);
    }
    cancelButton.addEventListener('click',stopAndReset);
    function showTerms(result){
      jobId=result.draft_id;rememberJob();
      cancelButton.hidden=false;
      draft=result;termInputs=[];termList.replaceChildren();
      termInfo.textContent=result.candidates.length?`${result.month} · 原文支持 ${result.candidates.length} 个候选词。请负责人核对产品关系，可修改、补充后确认。`:
        `${result.month} · 未找到有原文依据的候选。请核对产品名称、品牌和上传范围，或手动填写后确认。`;
      if(result.platform_filter_applied)termInfo.textContent+=` 来源筛选：上传共 ${result.source_row_count} 条，保留点评 ${result.platform_included_count} 条，排除非点评 ${result.platform_excluded_count} 条。`;
      else if(result.input_count)termInfo.textContent+=` 本次上传 ${result.input_count} 条原始评价。`;
      termInfo.textContent+=' 产品是否为当月限定仍需负责人确认。';
      const brands=result.available_brands?.length?result.available_brands:['示例甲店'];
      brand.replaceChildren(create('option',{value:''},'请选择品牌'),...brands.map(name=>create('option',{value:name},name)));
      brand.value=result.target_brand||(brands.length===1?brands[0]:'');
      for(let index=0;index<5;index++){
        const item=result.candidates[index];
        const input=create('input',{id:'analysisTerm'+index,type:'text',maxlength:'40',placeholder:'填写关键词'});
        input.value=item?.term||'';termInputs.push(input);
        const evidence=item?`原文含词 ${item.review_count} 条 · ${item.store_count} 家门店；不等于限定产品确认条数`:'可补充当期产品的其他称呼，无可靠依据时留空';
        const entry=create('div',{class:'analysis-term-entry'},field(`关键词 ${index+1}`,input,evidence));
        if(item?.relation)entry.append(create('p',{class:'review-field-hint'},`产品关系：${item.relation}`));
        if(item?.example){
          const details=create('details',{class:'analysis-term-evidence'},create('summary',{},'查看原文依据'),
            ...(item.product_evidence?[create('p',{},`关联依据：${item.product_evidence}`)]:[]),
            create('p',{},`原始第 ${item.source_row} 行：${item.example}`));
          entry.append(details);
        }
        termList.append(entry);
      }
      confirmForm.hidden=false;
    }
    function phaseText(job){
      if(!['topic_grouping','summary','report_generation'].includes(job.analysis_phase))return '';
      const count=job.total>0?`评价分析已完成 ${job.processed}/${job.total} 条；`:'';
      if(job.analysis_phase!=='topic_grouping')return count;
      return count+`主题归并已完成 ${job.grouping_completed||0}/${job.grouping_total||0} 个品牌`+
        (job.grouping_brand?`，当前：${job.grouping_brand}`:'')+'。';
    }
    async function poll(expectedRevision=revision){
      window.clearTimeout(timer);
      try{
        if(pendingCancellation){
          const stopped=await api('/jobs/'+pendingCancellation+'/cancel',{method:'POST'});
          if(expectedRevision!==revision)return;
          if(['cancelled','succeeded'].includes(stopped.status)){resetAfterCancellation();return;}
          message('正在等待后台进程退出，结束后可重新提交…');
          timer=window.setTimeout(()=>poll(expectedRevision),1500);return;
        }
        const job=await api('/jobs/'+jobId);if(expectedRevision!==revision)return;
        cancelButton.hidden=['succeeded','cancelled'].includes(job.status);
        if(job.status==='cancelled'){
          setBusy(false);draft=null;confirmForm.hidden=true;clearConfirmation();
          resumeButton.hidden=true;manualButton.hidden=true;newButton.hidden=false;
          message('后台任务已结束，可以点击“新建本月分析”重新上传。');return;
        }
        analysisMode=job.analysis_mode;
        resumeButton.textContent=job.analysis_phase==='topic_grouping'?'继续主题归并':'继续任务';
        if(job.analysis_id){
          jobId=job.analysis_id;rememberJob();clearConfirmation();draft=null;confirmForm.hidden=true;
          return poll(expectedRevision);
        }
        if(job.status==='failed'&&job.retryable&&(job.auto_retry_count||0)<(job.retry_limit??8)){
          setBusy(true);confirmForm.hidden=true;resumeButton.hidden=true;
          message(phaseText(job)+'已保存进度，后台正在安排自动恢复，无需操作…');
          timer=window.setTimeout(()=>poll(expectedRevision),2500);return;
        }
        if(job.status==='failed'){
          setBusy(false);resumeButton.hidden=!job.resumable;manualButton.hidden=!(job.resumable&&job.kind==='keywords');
          newButton.hidden=false;
          const hint=job.resumable?(job.analysis_phase==='topic_grouping'?
            ' 已保存评价分析和已完成的品牌归并结果，点击“继续主题归并”处理剩余品牌。':job.kind==='keywords'?
            (job.checkpoint_available?' 已保存完成批次，可继续提取或手动填写关键词。':' 可重新提取或手动填写关键词。'):
            job.checkpoint_available?(job.analysis_mode==='whole_table_summary'?
            ' 已保存通过校验的分析结果，点击“继续任务”复用已完成部分。':' 已保存完成批次，点击“继续任务”从未完成部分继续。'):
            job.analysis_mode==='whole_table_summary'?' 整表任务可点击“继续任务”重新分析，也可新建本月分析。':
            ' 该任务尚无可复用批次，点击“继续任务”将重新分析。'):'';
          const details=[job.filename,job.created_at?.slice(0,10)].filter(Boolean).join('，');
          const previous=restored?`上次任务${details?'（'+details+'）':''}未完成，以下为此前保存的错误，并非本次新上传结果：` : '';
          message(previous+phaseText(job)+(job.error||'任务未完成。')+hint,true);return;
        }
        resumeButton.hidden=true;manualButton.hidden=true;newButton.hidden=true;
        if(job.kind==='keywords'&&job.status==='draft'){
          if(pendingConfirmation?.draft_id===jobId){
            try{await submitConfirmation(expectedRevision);return;}
            catch(error){
              if(!error.status||error.status>=500||[408,429].includes(error.status))throw error;
              clearConfirmation();
            }
          }
          const result=await api('/drafts/'+jobId);if(expectedRevision!==revision)return;
          product.value=result.product;showTerms(result);setBusy(false);
          message('请核对限定产品关键词，确认后生成点评文件。');return;
        }
        if(job.status!=='succeeded'){
          const retryAt=job.next_retry_at||job.model_retry_at;
          const wait=retryAt?`，约 ${Math.max(0,Math.ceil(retryAt-Date.now()/1000))} 秒后自动继续`:'，请稍候…';
          const activity=[];
          if(job.status==='running'){
            if(job.analysis_phase==='topic_grouping'){
              if(job.phase_elapsed_seconds>0)activity.push(`本阶段已用 ${job.phase_elapsed_seconds} 秒`);
              if(job.phase_received_characters>0)activity.push(`本阶段已接收 ${Math.ceil(job.phase_received_characters/1000)} 千字符`);
              if(job.model_oldest_request_seconds>0)activity.push(`当前请求最长 ${job.model_oldest_request_seconds} 秒`);
            }
          }
          if(job.model_retry_reason==='rate_limit')activity.push('接口限流');
          if(job.model_retry_reason==='upstream_unavailable')activity.push('模型通道暂不可用');
          const detail=activity.length?'（'+activity.join('；')+'）':'';
          const stage=job.analysis_phase==='topic_grouping'?phaseText(job):phaseText(job)+(job.stage||'后台正在处理');
          setBusy(true);confirmForm.hidden=true;
          message(stage+detail+wait+' 无需再次提交，关闭页面后任务仍会继续。');
          timer=window.setTimeout(()=>poll(expectedRevision),2500);return;
        }
        draft=null;clearConfirmation();setBusy(false);download.href=job.download_url;download.hidden=false;
        confirmForm.hidden=true;
        message(job.metrics?.detail_mode==='representative_reviews'?
          `${job.month} 点评总表已生成；差评明细展示代表性原文。`:
          `${job.month} 点评总表已生成，包含完整差评明细。`);
        if(job.metrics?.platform_filter_applied)status.textContent+=` 来源筛选：点评 ${job.metrics.platform_included_count} 条，非点评已排除 ${job.metrics.platform_excluded_count} 条。`;
      }catch(error){
        if(expectedRevision!==revision)return;
        if(error.status===404){
          if(pendingCancellation){resetAfterCancellation();return;}
          jobId=null;setBusy(false);
          try{window.localStorage.removeItem?.('wuyuAnalysisPanelJob');}catch{}
          message('此前任务不存在或已清理，请重新上传本月原始点评。',true);return;
        }
        message(pendingCancellation?'正在重新连接并确认后台任务已结束，请勿重复提交…':error.message+'，正在重试读取任务状态…',true);
        timer=window.setTimeout(()=>poll(expectedRevision),5000);
      }
    }
    upload.addEventListener('submit',async event=>{
      event.preventDefault();if(busy||draft)return;
      const originals=Array.from(file.files||[]),topic=product.value.trim();
      if(!originals.length||originals.length>16||originals.some(raw=>!raw.name.toLowerCase().endsWith('.xlsx')||raw.size>32*1024*1024)
        ||originals.reduce((sum,raw)=>sum+raw.size,0)>128*1024*1024){message('请选择 1 至 16 份 .xlsx 原件，每份不超过 32MB，合计不超过 128MB。',true);return;}
      if(!topic){message('请输入本月限定主题。',true);return;}
      revision++;const current=revision;jobId=null;draft=null;confirmForm.hidden=true;download.hidden=true;
      resumeButton.hidden=true;manualButton.hidden=true;newButton.hidden=true;restored=false;
      setBusy(true);message('正在提取限定产品关键词…');
      const body=new FormData();originals.forEach(raw=>body.append('file',raw));body.append('product',topic);body.append('async_mode','true');
      try{
        const result=await api('/candidates',{method:'POST',body});
        if(current!==revision)return;
        if(result.draft_id){
          showTerms(result);setBusy(false);
          message('请核对限定产品关键词，确认后生成点评文件。');
        }else{
          jobId=result.id;
          try{window.localStorage.setItem('wuyuAnalysisPanelJob',jobId);}catch{}
          await poll(current);
        }
      }catch(error){if(current===revision){setBusy(false);message(error.message,true);}}
    });
    resumeButton.addEventListener('click',async()=>{
      if(busy||!jobId)return;
      restored=false;
      const current=revision;setBusy(true);message(analysisMode==='whole_table_summary'?'正在继续整表分析…':'正在从已保存的批次继续…');
      try{
        await api('/jobs/'+jobId+'/resume',{method:'POST'});
        if(current!==revision)return;
        resumeButton.hidden=true;manualButton.hidden=true;
        await poll(current);
      }catch(error){if(current===revision){setBusy(false);message(error.message,true);}}
    });
    newButton.addEventListener('click',async()=>{if(!busy)await stopAndReset();});
    manualButton.addEventListener('click',async()=>{
      if(busy||!jobId)return;
      const current=revision;setBusy(true);
      try{
        const result=await api('/jobs/'+jobId+'/manual-candidates',{method:'POST'});
        if(current!==revision)return;
        product.value=result.product;showTerms(result);setBusy(false);
        resumeButton.hidden=true;manualButton.hidden=true;
        message('请填写并确认限定产品关键词，确认后再生成点评文件。');
      }catch(error){if(current===revision){setBusy(false);message(error.message,true);}}
    });
    async function submitConfirmation(current){
      const job=await api('/confirm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(pendingConfirmation)});
      if(current!==revision)return;
      jobId=job.id;rememberJob();clearConfirmation();draft=null;confirmForm.hidden=true;
      await poll(current);
    }
    confirmForm.addEventListener('submit',async event=>{
      event.preventDefault();if(busy||!draft)return;
      if(!brand.value){message('请确认限定产品所属品牌。',true);return;}
      const terms=termInputs.map(input=>input.value.trim()).filter(Boolean);
      if(!terms.length||terms.some(term=>term.length<2||term.length>40)||new Set(terms).size!==terms.length){
        message('请填写不重复的限定关键词，每词 2–40 字。',true);return;
      }
      const current=revision;
      pendingConfirmation={draft_id:draft.draft_id,limited_config:{confirmed:true,product:draft.product,brand:brand.value,terms}};
      try{window.localStorage.setItem('wuyuAnalysisConfirmation',JSON.stringify(pendingConfirmation));}catch{}
      setBusy(true);confirmForm.hidden=true;message('关键词已提交，后台持续生成点评文件…');
      try{
        await submitConfirmation(current);
      }catch(error){if(current===revision){
        if(!error.status||error.status>=500||[408,429].includes(error.status)){
          message('正在自动核对关键词提交状态，无需再次确认…');timer=window.setTimeout(()=>poll(current),5000);
        }else{clearConfirmation();confirmForm.hidden=false;setBusy(false);message(error.message,true);}
      }}
    });
    file.addEventListener('change',invalidate);product.addEventListener('input',invalidate);
    async function activate(){
      if(initialized)return;initialized=true;
      try{
        const params=new URLSearchParams(window.location.search||'');
        let saved=params.get('job');
        if(!saved){try{saved=window.localStorage.getItem('wuyuAnalysisPanelJob');}catch{}}
        try{pendingConfirmation=JSON.parse(window.localStorage.getItem('wuyuAnalysisConfirmation'));}catch{}
        try{pendingCancellation=window.localStorage.getItem('wuyuAnalysisCancellation');}catch{}
        if(pendingCancellation&&/^[a-f0-9]{32}$/.test(pendingCancellation)){
          jobId=pendingCancellation;setBusy(true);cancelButton.disabled=true;await poll();return;
        }
        pendingCancellation=null;
        if(saved&&/^[a-f0-9]{32}$/.test(saved)){jobId=saved;restored=true;await poll();}
      }catch(error){message(error.message+'，可重新上传文件。',true);}
    }
    return {panel,activate};
  }};
})();
