(() => {
  'use strict';
  const desktop=['127.0.0.1','localhost'].includes(location.hostname) && location.port==='8318';
  if (!desktop && !globalThis.document?.currentScript?.hasAttribute('data-review-server')) return;
  const prefix='/api/reviews/local63', memory='wuyuConfirmed63Job';
  window.WuyuReviewAnalysis={mount({create:el,field}){
    const btn=(text,type='button')=>el('button',{type,class:'send-btn'},text);
    const help=text=>el('p',{class:'review-field-hint'},text);
    const month=el('input',{type:'month',required:'',id:'review63Month'});
    const file=el('input',{type:'file',accept:'.xlsx',required:'',id:'review63File'});
    const product=el('input',{type:'text',minlength:'2',maxlength:'60',required:'',autocomplete:'off',placeholder:'填写当月限定产品名称'});
    const send=btn('下一步，确认关键词','submit');
    const upload=el('form',{class:'store-form review-upload-form'},
      field('评价月份',month),field('点评原件',file,'请选择当月的 Excel 文件（.xlsx），最大 32 MB。'),
      field('期间限定产品',product),send);
    const status=el('p',{class:'review-status',role:'status','aria-live':'polite'});
    const box=el('section',{class:'r63-box'});
    const restart=btn('上传其他文件'),reuse=btn('用原文件重新分析');
    const skill=el('details',{class:'r63-skill'},el('summary',{},'Skill 下载与版本管理'));
    let pendingChange=null, taskState=null;
    const ruleLine=el('p',{class:'r63-version'});
    const choice=el('div',{class:'r63-choice'});
    ruleLine.hidden=choice.hidden=true;
    function taskVersion(st,latest){
      taskState=st;
      ruleLine.hidden=!st.skill_version;
      if(!st.skill_version)return;
      const different=latest && latest!==st.skill_version;
      ruleLine.textContent='全部品牌 · 14 张表 · 本单规则 V'+st.skill_version+
        (different?'。当前已更新到 V'+latest+'，如需使用新版，请用原文件重新分析。':'');
      if(st.status==='draft' && different && st.can_reuse)reuse.hidden=false;
    }
    async function chooseVersion(){
      const own=pendingChange;
      const state=await api('/skill');
      if(!own && !state.updating)return state.generation;
      choice.hidden=false;
      const answer=await new Promise(resolve=>{
        const wait=btn('等待更新后提交'),now=btn('使用当前 V'+state.version),cancel=btn('取消提交');
        choice.replaceChildren(help('点评规则正在更新，请选择本次使用的版本。'),wait,now,cancel);
        wait.onclick=()=>resolve('wait');now.onclick=()=>resolve('current');cancel.onclick=()=>resolve('cancel');
      });
      choice.hidden=true;choice.replaceChildren();
      if(answer==='cancel'){message('已取消提交。');return null}
      if(answer==='current')return state.generation;
      message('等待规则更新，文件尚未提交。');
      if(own){
        const updated=await own;
        if(updated)return updated.generation;
      }else{
        for(let n=0;n<70;n++){
          await new Promise(resolve=>setTimeout(resolve,2000));
          const next=await api('/skill');
          if(!next.updating){
            if(!window.confirm('当前生效的是 V'+next.version+'，确认按此版本提交文件？')){message('已取消提交。');return null}
            return next.generation;
          }
        }
      }
      message('规则更新未完成，文件尚未提交。请刷新版本后重试。',true);
      return null;
    }
    function controls(label,act){
      const toggle=el('button',{type:'button'},'暂停');
      const stop=el('button',{type:'button'},'终止');
      const bar=el('div',{class:'r63-controls',role:'group','aria-label':label+'控制'},toggle,stop);
      bar.hidden=true;
      let paused=false;
      async function click(action){
        if(stop.disabled)return;
        if(action==='terminate' && !window.confirm('确认终止'+label+'？终止后无法继续。'))return;
        toggle.disabled=stop.disabled=true;
        try{await act(action)}finally{toggle.disabled=stop.disabled=false}
      }
      toggle.onclick=()=>click(paused?'resume':'pause');
      stop.onclick=()=>click('terminate');
      return {bar,show(state){
        bar.hidden=!['running','preparing','queued','paused','failed'].includes(state);
        paused=state==='paused'||state==='failed';
        toggle.textContent=paused?'继续':'暂停';
      }};
    }
    let pollSerial=0;
    const reviewControl=controls('点评分析',async action=>{
      const id=job;
      ++pollSerial;clearTimeout(timer);
      try{await api('/'+id+'/'+action,{method:'POST'})}
      catch(e){if(id===job)message(actionError(e),true)}
      if(id===job)await poll();
    });
    const panel=el('section',{id:'reviewAnalysisPanel',class:'r63'},
      upload,status,choice,ruleLine,box,reviewControl.bar,el('div',{class:'store-form-actions'},reuse,restart),skill);
    panel.hidden=restart.hidden=reuse.hidden=true;
    let job='',timer,clock,active=false;
    const remember=v=>{job=v;try{if(v)localStorage.setItem(memory,v);else localStorage.removeItem(memory)}catch{}};
    const message=(txt,error=false)=>{
      status.className='review-status'+(error?' review-error':'');
      if(status.textContent!==txt)status.textContent=txt;
    };
    function actionError(err){
      if(err.code===422)return err.message.replace('32 MiB','32 MB');
      if(err.code===409)return err.message;
      return '操作未完成，请稍后重试。';
    }
    const api=async(path,opts={})=>{
      const resp=await fetch(prefix+path,{cache:'no-store',credentials:'same-origin',...opts});
      const obj=await resp.json();
      if(!resp.ok){const err=new Error(typeof obj.detail==='string'?obj.detail:'请求未成功，请核对内容。');err.code=resp.status;throw err}
      return obj;
    };
    let loaded=false;
    skill.ontoggle=async()=>{
      if(!skill.open || loaded)return;
      loaded=true;
      const info=el('p',{role:'status','aria-live':'polite',class:'r63-notice'},'正在读取版本…');
      const area=el('section',{class:'r63-rules'},info);
      skill.append(area);
      const versions=el('select',{'aria-label':'选择 Skill 版本'});
      const summary=el('p',{class:'r63-summary'});
      const request=el('textarea',{'aria-label':'点评分析需求',rows:'3',maxlength:'1000',
        placeholder:'例如，把等位太久和上菜太慢分成两个主题。请勿填写个人信息。'});
      const publish=btn('提交需求并更新'),reload=el('button',{type:'button'},'刷新版本'),restore=btn('还原此版本');
      const download=el('a',{class:'r63-export'},'下载 Skill');
      const upload=el('button',{type:'button'},'上传新 Skill');
      const tools=el('div',{class:'r63-skill-tools',role:'group','aria-label':'Skill 文件操作'},reload,download,upload);
      const remove=el('button',{type:'button',class:'r63-delete',disabled:'',title:'删除所选 Skill 版本'},'删除');
      const manage=el('div',{class:'r63-actions'},restore);
      const picker=el('input',{type:'file',accept:'.md',hidden:'','aria-label':'选择 Skill 文件'});
      let list=[],current;
      let changeId='',revision=0;
      const skillControl=controls('修改 Skill',async action=>{
        if(!changeId)return;
        const id=changeId;
        ++revision;
        try{
          const next=await api('/skill/updates/'+id+'/'+action,{method:'POST'});
          if(changeId===id)display(next);
        }catch(e){info.textContent=e.message}
      });
      function display(job){
        skillControl.show(job.state==='failed'?'':job.state);
        if(job.state==='paused')info.textContent='修改已暂停。继续后会重新提交同一需求。';
        if(job.state==='running')info.textContent='正在根据需求更新规则…';
        if(job.state==='terminated')info.textContent='已终止修改，原版本未变。';
      }
      async function track(job){
        changeId=job.id;
        display(job);
        let errors=0;
        try{
          for(;;){
            await new Promise(resolve=>setTimeout(resolve,1200));
            const before=revision;
            try{job=await api('/skill/updates/'+changeId);errors=0}
            catch(e){
              if(e.code===404||++errors>=5)throw e;
              info.textContent='正在重新连接…';continue;
            }
            if(before!==revision)continue;
            display(job);
            if(job.state==='running'||job.state==='paused')continue;
            if(job.state==='terminated')return null;
            if(job.state==='failed'){info.textContent=job.message;return null}
            const latest=await api('/skill');
            if(latest.version!==job.version){
              show(latest,'规则已再次更新，请确认当前版本。');return null;
            }
            return latest;
          }
        }finally{changeId='';skillControl.show('')}
      }
      function updateDelete(){
        const item=list.find(x=>x.version===Number(versions.value));
        const locked=!item || item.protected || item.version===1;
        remove.disabled=versions.disabled || locked;
        remove.title=locked?'受保护的版本，不能删除':'删除 Skill V'+item.version;
      }
      function select(){
        const item=list.find(x=>x.version===Number(versions.value));
        download.href=prefix+'/skill/download?version='+item.version;
        restore.hidden=item.version===current;
        updateDelete();
        manage.hidden=restore.hidden;
        summary.hidden=item.version===1 || !item.summary;
        summary.textContent=summary.hidden?'':item.summary;
      }
      function show(row,notice){
        list=row.versions;
        current=list[0].version;
        versions.replaceChildren(...list.map((v,i)=>
          el('option',{value:String(v.version)},'V'+v.version+(v.version===1?' 原始版':'')+' · '+v.updated+(i?'':'（当前）'))));
        versions.value=String(current);
        select();
        if(taskState)taskVersion(taskState,current);
        info.textContent=notice;
      }
      function busy(value){
        for(const node of [request,versions,publish,reload,restore,upload,picker])node.disabled=value;
        updateDelete();
      }
      async function load(){
        busy(true);
        try{
          const state=await api('/skill');
          show(state,'');
          tools.replaceChildren(reload,download,upload,remove);
          area.replaceChildren(versions,tools,picker,summary,manage,
            help('支持上传 UTF-8 编码的 .md 文件，最大 32 KB。版本时间为北京时间。'),
            field('希望如何调整点评分析？',request),
            help('始终分析全部品牌，保留 14 张工作表。可按场景调整主题、关键词和情感规则，新版本仅用于新任务。'),publish,info,skillControl.bar);
          if(state.update){
            const operation=track(state.update);
            pendingChange=operation;
            try{
              const latest=await operation;
              if(latest)show(latest,'当前使用 V'+latest.version+'。');
            }finally{if(pendingChange===operation)pendingChange=null}
          }
        }catch{area.replaceChildren(info,reload);info.textContent='读取失败，请刷新版本。'}
        finally{busy(false)}
      }
      async function change(action,body){
        const operation=submitChange(action,body);
        pendingChange=operation;
        try{return await operation}
        finally{if(pendingChange===operation)pendingChange=null}
      }
      async function submitChange(action,body){
        busy(true);
        info.textContent=action==='requests'?'正在根据需求更新规则…':'正在保存新版本…';
        try{
          const options=action==='upload'?{body}:{headers:{'Content-Type':'application/json'},
            body:JSON.stringify({version:current,...body})};
          if(action==='requests')options.headers['X-Review-Mode']='task';
          let row=await api('/skill/'+action,{method:'POST',...options});
          if(row.update)row=await track(row.update);
          if(!row)return null;
          const notice=action==='delete'?'已删除 V'+body.target+'，当前使用 V'+row.versions[0].version+'。':
            row.version===current?'内容与当前版本一致，未新建版本。':'V'+row.version+' 已生效。';
          show(row,notice);
          if(action==='requests')request.value='';
          return row;
        }catch(e){info.textContent=e.code?e.message:'连接中断，请刷新版本确认结果。'}
        finally{busy(false)}
      }
      versions.onchange=()=>{select();info.textContent=''};
      reload.onclick=load;
      publish.onclick=async()=>{
        const requirement=request.value.trim();
        if(requirement.length<2){info.textContent='请填写具体的分析需求。';return}
        if(window.confirm('确认基于当前 V'+current+' 更新所有新任务的点评规则？'))
          await change('requests',{requirement});
      };
      restore.onclick=async()=>{
        const target=Number(versions.value);
        if(target!==current && window.confirm('确认还原到 V'+target+'？将生成新版本，现有版本仍可下载。'))
          await change('restore',{target});
      };
      remove.onclick=async()=>{
        const target=Number(versions.value);
        if(target===1 || remove.disabled)return;
        const after=list.find(v=>v.version!==target).version;
        const effect=target===current?'新任务将改用 V'+after+'。':'当前使用的 V'+current+' 不变。';
        if(window.confirm('确定永久删除 V'+target+'？'+effect+'已有任务不受影响。'))
          await change('delete',{target,after});
      };
      upload.onclick=()=>picker.click();
      picker.onchange=async()=>{
        const f=picker.files[0];picker.value='';
        if(!f)return;
        if(!/\.md$/i.test(f.name)||!f.size||f.size>32768){info.textContent='请选择非空且不超过 32 KB 的 .md 文件。';return}
        if(!window.confirm('将“'+f.name+'”作为新 Skill 应用于所有新任务？当前版本将保留。'))return;
        const body=new FormData();body.append('version',String(current));body.append('file',f);
        await change('upload',body);
      };
      await load();
    };
    function clear(){
      ++pollSerial;reviewControl.show('');
      taskState=null;ruleLine.hidden=choice.hidden=true;
      clearTimeout(timer);clearTimeout(clock);remember('');upload.reset();box.replaceChildren();message('');
      upload.hidden=send.disabled=restart.hidden=false;
      restart.hidden=reuse.hidden=true;
    }
    restart.onclick=clear;
    function drawDraft(st){
      const draft=st.draft,brands=Object.keys(draft.brands);
      const brand=el('select',{required:''},el('option',{value:''},'请选产品所属品牌'),
        ...brands.map(k=>el('option',{value:k},k+'（'+draft.brands[k].count+' 条）')));
      const terms=el('div',{class:'analysis-term-list'});
      const ok=el('input',{type:'checkbox',required:''});
      const submit=btn('确认并开始分析','submit');
      const form=el('form',{class:'store-form'},el('h3',{},'确认限定关键词'),
        help(draft.month+'　'+draft.product+'。请保留 1 至 5 个能识别该产品的关键词。'),
        field('所属品牌',brand),terms,
        el('label',{class:'r63-check'},ok,'我已确认品牌、产品和关键词，同意将点评正文和评分发送至外部分析服务。传输过程未加密。'),submit);
      let fields=[];
      function renderTerms(){
        terms.replaceChildren();fields=[];ok.checked=false;
        if(!brand.value)return;
        const list=draft.brands[brand.value].words;
        if(!list.length)terms.append(help('没有自动候选，请根据本月原文补充实际称呼。'));
        for(let i=0;i<5;i++){
          const word=list[i],input=el('input',{type:'text',maxlength:'40',placeholder:'补充关键词，可留空'});
          input.value=word?.term||'';fields.push(input);
          input.oninput=()=>{ok.checked=false};
          const row=el('div',{class:'analysis-term-entry'},field('关键词 '+(i+1),input));
          if(word)row.append(el('details',{class:'analysis-term-evidence'},el('summary',{},'查看“'+word.term+'”的点评原文'),help('第 '+word.row+' 行　'+word.example)));
          terms.append(row);
        }
      }
      brand.onchange=renderTerms;
      if(brands.length===1){brand.value=brands[0];renderTerms()}
      form.onsubmit=async e=>{
        e.preventDefault();if(submit.disabled)return;
        const body={confirmed:ok.checked,revision:draft.revision,brand:brand.value,
          terms:[...new Set(fields.map(x=>x.value.trim()).filter(Boolean))]};
        if(reuse.disabled)return;
        if(!body.terms.length||!body.confirmed){message('请填写关键词并勾选确认。',true);return}
        const hideReuse=reuse.hidden;
        submit.disabled=true;restart.hidden=reuse.hidden=true;
        try{
          await api('/'+job+'/confirm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
          box.replaceChildren();message('正在准备分析');poll();
        }catch(err){
          if(err.code===422){message(actionError(err),true);restart.hidden=false;reuse.hidden=hideReuse;submit.disabled=false}
          else poll();
        }
      };
      box.replaceChildren(form);
    }
    function drawTime(st){
      if(!Number.isFinite(st.elapsed))return;
      const live=st.status==='running';
      const updated=Number.isFinite(st.updated)?st.updated*1000:Date.now();
      const time=el('span',{class:'r63-time',role:'timer'});
      const pad=n=>String(n).padStart(2,'0');
      function tick(){
        const seconds=Math.floor(st.elapsed+(live?Math.max(0,Date.now()-updated)/1000:0));
        time.textContent=(st.status==='done'?'总用时 ':'已用时间 ')+
          [Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(pad).join(':');
        if(live)clock=setTimeout(tick,1000);
      }
      tick();
      box.append(time);
    }
    function drawProgress(st){
      const total=st.total||0, count=Math.max(0,Math.min(st.processed||0,total));
      const failed=st.status==='failed';
      if(failed){
        let hint='分析已暂停，请继续未完成的任务。';
        if(!st.confirmed)hint='无法读取点评，请核对文件和月份后重新上传。';
        else if(/关键词|确认词|新建任务|重新确认/.test(st.message))hint='请用原文件重新分析，重新确认品牌和关键词。';
        else if(/重新上传/.test(st.message))hint='请核对原文件后重新上传。';
        message(hint,true);
      }else if(st.status==='paused')message('已暂停，已保存进度。');
      else if(st.status==='terminated')message('已终止，可用原文件重新分析。');
      else if(st.status==='queued')message('等待处理');
      else if(st.status==='preparing')message(st.confirmed?'正在准备分析':'正在读取点评');
      else if(total && count===total)message('正在生成点评总表');
      else message('正在分析点评');
      if(!total)return;
      const percent=Math.floor(count*100/total);
      const detail='已分析 '+count.toLocaleString('zh-CN')+' / '+total.toLocaleString('zh-CN')+' 条点评';
      box.append(el('div',{class:'r63-progress'},
        el('progress',{max:total,value:count,'aria-label':'点评分析进度','aria-valuetext':detail}),
        el('div',{class:'r63-count'},el('span',{},detail),el('strong',{},percent+'%'))));
    }
    async function poll(){
      const id=job,serial=++pollSerial;clearTimeout(timer);if(!id)return;
      try{
        const st=await api('/'+id);if(id!==job || serial!==pollSerial)return;
        const legacy=!st.engine ? Boolean(st.total && st.status!=='preparing') : st.engine==='legacy';
        const previous=st.engine==='agent' && st.page_limit===500;
        clearTimeout(clock);
        upload.hidden=true;reviewControl.show(st.status);
        reuse.hidden=!st.can_reuse || (st.status==='draft' && !legacy && !previous);
        restart.hidden=!['failed','draft','done','terminated'].includes(st.status);
        taskVersion(st,st.latest_skill_version);
        if(st.status==='draft'){message(st.total?'已读取 '+st.total.toLocaleString('zh-CN')+' 条点评':'');drawDraft(st);return}
        box.replaceChildren();
        if(st.status==='done'){
          message('分析完成');
          drawTime(st);
          box.append(help([st.month,st.brand,st.product].filter(Boolean).join('　')),
            el('p',{class:'r63-result'},'好评 '+st.labels['好评']+'　中立 '+st.labels['中立']+'　差评 '+st.labels['差评']),
            el('a',{class:'review-download',href:prefix+'/'+job+'/download/report'},'下载点评总表'));
        }else{
          drawProgress(st);
          drawTime(st);
          if(!['failed','terminated'].includes(st.status))timer=setTimeout(poll,3000);
        }
      }catch(err){
        if(id!==job || serial!==pollSerial)return;
        if(err.code===404){clear();message('本浏览器没有可恢复的任务，请重新上传。',true);return}
        clearTimeout(clock);
        message('正在重新连接，已提交的任务无需重复操作。',true);timer=setTimeout(poll,5000);
      }
    }
    reuse.onclick=async()=>{
      if(reuse.disabled)return;
      reuse.disabled=restart.disabled=true;
      try{
        const gen=await chooseVersion();
        if(gen===null)return;
        const data=await api('/'+job+'/reuse'+(gen?'?skill_generation='+gen:''),{method:'POST'});
        ruleLine.hidden=true;taskState=null;
        remember(data.id);box.replaceChildren();
        restart.hidden=reuse.hidden=true;
        message('正在读取点评');poll();
      }catch(err){message(actionError(err),true)}
      finally{reuse.disabled=restart.disabled=false}
    };
    upload.onsubmit=async e=>{
      e.preventDefault();if(send.disabled)return;
      const f=file.files[0];if(!f||f.size>32*1024*1024){message('请选择不超过 32 MB 的 Excel 原件。',true);return}
      const fd=new FormData();fd.append('file',f);fd.append('month',month.value);fd.append('product',product.value.trim());
      send.disabled=true;message('正在保存原件。');
      try{
        const gen=await chooseVersion();
        if(gen===null){send.disabled=false;if(!status.textContent.includes('尚未提交'))message('已取消提交。');return}
        if(gen)fd.append('skill_generation',String(gen));
        const data=await api('/draft',{method:'POST',body:fd});remember(data.id);upload.hidden=true;poll()
      }
      catch(err){send.disabled=false;message(actionError(err),true)}
    };
    return {panel,compact:true,activate(){if(active)return;active=true;try{job=localStorage.getItem(memory)||''}catch{}if(job){upload.hidden=true;poll()}}};
  }};
})();
