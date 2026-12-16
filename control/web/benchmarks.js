'use strict';
(() => {
  const base='/api/v1/benchmarks';
  let catalog=null, selected=[], reviewed=null, timer=null, serial=0, fingerprint='', editing=false, reviewEpoch=0, previewController=null;
  let returnToReview=false, imageSaving=false;
  const node=id=>document.getElementById('bench-'+id);
  const val=id=>node(id).value;
  const message=value=>{node('message').textContent=value;};
  const active=()=>Boolean(token && !$('#app').hidden && /^#benchmarks(?:\/|$)/.test(location.hash));
  const current=()=>location.hash.split('/')[1]||'';
  const post=(path,data,signal)=>api(base+path,{method:'POST',body:JSON.stringify(data),signal});
  const num=n=>Number.isFinite(n)?n.toLocaleString(undefined,{maximumFractionDigits:3}):'—';
  const ratio=n=>Number.isFinite(n)?n.toFixed(2)+'×':'—';
  const names={'pool-comparison':'Compare pools','direct-onednn':'Intel direct oneDNN','ampere-pytorch':'Ampere PyTorch',inference:'CPU inference',copper:'LAMMPS copper',cavity:'OpenFOAM cavity'};
  const link=(id,text)=>'<a class="bench-history-item" href="#benchmarks/'+esc(id)+'">'+esc(text)+'</a>';
  function showReviewStatus(text='',state=''){const s=node('review-status');s.dataset.state=state;s.textContent=text;}
  function focusAndReveal(el){el.focus({preventScroll:true});el.scrollIntoView({block:el===node('review')?'start':'nearest',behavior:'instant'});}
  function imageRequirement(){
    if(!catalog?.live)return '';
    if(imageSaving)return 'saving';
    if(editing&&val('image').trim()!==catalog.image)return 'unsaved';
    return catalog.image?'':'missing';
  }
  function syncImageRequirement(){
    const state=imageRequirement(),button=node('preview');
    node('image-state').textContent = {
      missing: 'Setup required', unsaved: 'Unsaved changes', saving: 'Saving…'
    }[state] || (catalog?.image ? 'Saved' : '');
    button.disabled=!catalog?.live||!catalog.workers.length||!val('goal')||Boolean(state)||button.getAttribute('aria-busy')==='true';
    node('image-requirement').hidden=!state;
    if(!state){button.removeAttribute('aria-describedby');return;}
    node('image-requirement-text').textContent={
      missing:'No science image is saved. Set the registry image and its SHA-256 digest before reviewing this experiment.',
      unsaved:'Your science image has unsaved changes. Select Save image before reviewing this experiment.',
      saving:'Saving the science image. Review will be available once the operator confirms the digest.'
    }[state];
    node('go-image').hidden=state==='saving';
    node('go-image').textContent=state==='missing'?'Set science image':'Go to Science image';
    button.setAttribute('aria-describedby','bench-image-requirement-text');
  }
  function invalidate(){
    ++reviewEpoch;previewController?.abort();reviewed=null;node('review').hidden=true;node('preview').setAttribute('aria-expanded','false');showReviewStatus();
  }
  function settingsChanged(){
    const needsReview=Boolean(reviewed)||['checking','changed'].includes(node('review-status').dataset.state);
    invalidate();
    if(needsReview)showReviewStatus('Settings changed. Review again to check this selection.','changed');
  }
  async function checkWorkers(f){
    const controller=new AbortController();previewController=controller;
    const deadline=setTimeout(()=>controller.abort(),120_000);
    try{return await post('/preview',f,controller.signal);}
    catch(err){
      if(controller.signal.aborted)throw Error('The operator did not return a review within two minutes. Check your UI tunnel, then review again.');
      if(err instanceof TypeError)throw Error('Could not reach the operator. Check your UI tunnel, then review again.');
      throw err;
    }finally{clearTimeout(deadline);if(previewController===controller)previewController=null;}
  }
  const workloadButtons = document.querySelectorAll('[data-first-run]');
  const scienceDrafts = new Map();
  let openWorkload = null;
  let scienceWorkload = 'cavity';

  function updateScienceFields(){
    const app = val('app');
    node('science-title').textContent = app === 'both' ? 'OpenFOAM and LAMMPS' : names[app];
    node('partition-field').hidden = app === 'copper';
  }

  function showWorkload(app){
    if(app !== openWorkload) returnToReview = false;
    if(openWorkload!==app)window.sciencePools?.invalidate();
    openWorkload = app;
    if(app === 'cavity' || app === 'copper'){
      const panel = node('panel-' + app);
      const settings = node('science-settings');
      // Both simulations use one form, including the option to run them together.
      if(settings.parentElement !== panel) panel.appendChild(settings);
      const switching=scienceWorkload!==app;
      if(switching){
        scienceDrafts.set(scienceWorkload,{scope:val('scope'),goal:val('goal'),pool:val('pool'),workers:selected.slice(),paths:val('paths')});
        const draft=scienceDrafts.get(app);
        node('scope').value=draft?.scope||'one';node('goal').value=draft?.goal||'';node('paths').value=draft?.paths||'auto';
        selected=draft?.workers||[];
        scienceWorkload=app;
        drawScience(draft?.pool||'');
      }
      const keepBoth = !switching && val('app') === 'both';
      if(!keepBoth && val('app') !== app){
        node('app').value = app;
        settingsChanged();
      }
      scienceWorkload = app;
      updateScienceFields();
    }
    for(const button of workloadButtons){
      const expanded = button.dataset.firstRun === app;
      button.setAttribute('aria-expanded', String(expanded));
      node('panel-' + button.dataset.firstRun).hidden = !expanded;
    }
  }

  function clearResult(){
    const box=node('result');
    box.hidden=true;
    box.replaceChildren();
    delete box.dataset.run;
    delete box.dataset.comparison;
    fingerprint='';
  }

  function leaveSelectedRun(){
    if(!current())return;
    history.pushState(null,'','#benchmarks');
    clearResult();
    void load(!catalog);
  }

  document.getElementById('benchmarks').addEventListener('change',event=>{
    if(['infer-goal','bench-goal','bench-app','xp-kind','pc-mode'].includes(event.target.id))leaveSelectedRun();
  });
  document.getElementById('infer-compare').addEventListener('click',leaveSelectedRun);
  for(const button of workloadButtons){
    button.addEventListener('click', ()=>{
      const app = button.dataset.firstRun;
      if(openWorkload!==app)leaveSelectedRun();
      showWorkload(openWorkload === app ? null : app);
    });
  }
  node('app').addEventListener('change', ()=>{
    if(val('app') === 'both'){
      updateScienceFields();
    }else{
      showWorkload(val('app'));
      node('app').focus({preventScroll:true});
    }
  });
  const includeControllers=()=>node('include-controllers').checked===true;
  const cpuPath=w=>w.network==='standard'||val('goal')==='local'||val('paths')==='tcp';
  const eligible=w=>cpuPath(w)?(w.cpu_eligible??w.eligible)||(includeControllers()&&(w.cpu_with_controllers??w.eligible_with_controllers)===true):w.eligible||(includeControllers()&&w.eligible_with_controllers===true);
  function updateSelection(){node('selection').textContent=selected.length?'Selected order: '+selected.join(' → '):'Choose workers for this test.';settingsChanged();}
  let allCatalog=null;
  function poolWorkers(select, canUse, minimum, preferred=select.value){
    const groups=new Map();
    for(const w of allCatalog.workers){
      const key=JSON.stringify([w.pool||'rdma',w.shape||'',w.arch||'',w.zone||'']);
      if(!groups.has(key))groups.set(key,[]);
      groups.get(key).push(w);
    }
    const choices=[new Option('Choose a pool','')];
    let available=0, workers=[];
    for(const [key,group] of groups){
      const w=group[0],count=group.filter(canUse).length;
      if(count<minimum)continue;
      available++;
      const label=[w.pool||'RDMA',w.shape,w.arch,w.zone,w.network==='standard'?'TCP':'RDMA + TCP'].filter(Boolean).join(' · ');
      choices.push(new Option(label+' · '+count+' eligible',key));
      if(key===preferred)workers=group;
    }
    select.replaceChildren(...choices);
    select.value=workers.length?preferred:'';
    select.disabled=!available;
    return workers;
  }
  function drawInference(){
    if(!allCatalog)return;
    const field=id=>document.getElementById('infer-'+id);
    const goal=field('goal').value;
    const local=['replicas','shard','kernels'].includes(goal);
    field('pool-step').hidden=!local;
    if(!local){
      window.inferenceCatalog?.({...allCatalog,workers:[]});
      return;
    }
    const shard=goal==='shard';
    const workers=poolWorkers(field('pool'),w=>{
      if(goal==='kernels'&&w.paired_backend!=='mkl'&&!window.inferenceLegacyIntel?.(w))return false;
      return shard&&w.network!=='standard'?w.eligible:(w.cpu_eligible??w.eligible);
    },shard?2:1);
    field('pool-help').textContent=field('pool').disabled?
      (shard?'Sharding needs two eligible workers in one pool.':'No pool has an eligible worker for this test.'):
      workers.length?(workers[0].network==='standard'?'Standard networking · TCP':'RDMA pool · TCP and RDMA available for sharding'):'';
    window.inferenceCatalog?.({...allCatalog,workers});
  }
  function drawCatalog(raw){
    allCatalog=raw;
    window.poolCompareCatalog?.(raw);window.vendorExperimentCatalog?.(raw);
    drawInference();drawScience();
  }
  function drawScience(preferred=val('pool')){
    if(!allCatalog)return;
    const goal=val('goal'),transport=goal==='transport';
    if(transport)node('paths').value='auto';
    node('scope-field').hidden=!goal;
    const multi=Boolean(goal && val('scope')==='many');
    window.sciencePools?.setup(multi ? allCatalog : null, scienceWorkload, goal);
    if(multi){
      catalog={...allCatalog,workers:[]};
      for(const key of ['pool-step','science-fields','image-panel'])node(key).hidden=true;
      invalidate();
      return;
    }
    node('pool-step').hidden=!goal;
    if(!goal)node('pool').value='';
    const workers=goal?poolWorkers(node('pool'),w=>(!transport||w.network!=='standard')&&eligible(w),goal==='local'?1:2,preferred):[];
    const c={...allCatalog,workers},std=workers[0]?.network==='standard';
    node('science-fields').hidden=!workers.length;
    node('image-panel').hidden=!workers.length;
    node('pool-help').textContent=!goal?'':node('pool').disabled?
      (transport?'TCP/RDMA comparison needs a pool with at least two RDMA-ready workers.':'No pool has enough eligible workers for this test.'):
      workers.length?(std?'Standard networking · TCP':'RDMA pool · '+(goal==='local'?'local CPU':val('paths')==='tcp'?'TCP':'RDMA and TCP')):'';
    node('path-field').hidden=!['strong','weak'].includes(goal);
    node('paths').disabled=goal==='local'||transport;
    node('port-field').hidden=std||goal==='local'||val('paths')==='tcp';
    catalog=c;
    selected=selected.filter(n=>c.workers.some(w=>w.name===n&&eligible(w)));
    if(goal==='local')selected=selected.slice(0,1);
    node('nodes').innerHTML=c.workers.map(w=>`<label class="bench-worker"><input type="${goal==='local'?'radio':'checkbox'}" name="science-workers" value="${esc(w.name)}" ${eligible(w)?'':'disabled'} ${selected.includes(w.name)?'checked':''}><span>${esc(w.name)}</span><small>${esc((cpuPath(w)?(w.cpu_reasons||w.reasons):w.reasons).join(' ')||[w.shape,w.arch,w.zone,w.device].filter(Boolean).join(' · '))}</small></label>`).join('')||'<p>No workers available. See <a href="#fleet">Workers &amp; scaling</a>.</p>';
    const count=c.workers.filter(eligible).length;
    node('controller-state').textContent=includeControllers()?'On':'Off';
    node('pair').hidden=node('all-workers').hidden=goal==='local';
    node('pair').disabled=count<2;node('all-workers').disabled=!count;
    if(!editing)node('image').value=c.image;
    syncImageRequirement();
    if(!c.live) message('Demo mode: import a CSV to explore results. Launching requires a live cluster.');
    updateSelection();
  }
  function form(){
    const n=selected.length;
    if(!n)throw Error('Select at least one eligible worker.');
    const goal=val('goal'), raw=val('sizes').trim();
    if(!goal||!val('pool'))throw Error('Choose a test and a worker pool.');
    const sizes=raw?raw.split(/[ ,]+/).map(Number):goal==='transport'?[n]:[...new Set([1,...[2,4,8].filter(x=>x<n),n])];
    if(goal==='transport'&&n<2)throw Error('Select two or more workers to compare network paths.');
    if(goal==='local'&&n!==1)throw Error('Select one worker for a local baseline.');
    if(goal!=='local'&&goal!=='transport'&&n<2)throw Error('Select at least two workers to compare scaling.');
    if(goal!=='local'&&goal!=='transport'&&sizes.length<2)throw Error('Scaling requires at least two worker counts. Enter 1, '+n+' or leave Worker counts blank.');
    if(sizes.at(-1)!==n||sizes.some((x,i)=>!Number.isInteger(x)||x<1||x>n||(i&&x<=sizes[i-1])))
      throw Error('Worker counts must be increasing whole numbers ending at '+n+'. Enter the counts in order or leave the field blank.');
    return {...(val('shared-pvc').trim()?{shared_pvc:val('shared-pvc').trim()}:{}),nodes:selected.slice(),sizes,mode:goal==='weak'?'weak':'strong',apps:val('app')==='both'?['copper','cavity']:[val('app')],
      ranks:+val('ranks'),steps:+val('steps'),repeats:+val('repeats'),port:+val('port'),tcp_interface:val('interface'),
      paths:val('paths')||'auto',binding:val('binding'),partition:val('partition'),include_batch_controllers:includeControllers()};
  }
  function controllerNote(config){
    if(!config?.include_batch_controllers)return '';
    const rows=(config.workers||[]).flatMap(w=>(w.controllers||[]).map(c=>
      '<li>'+esc(w.name)+': '+esc(c.namespace+'/'+c.deployment)+' (pod '+esc(c.pod)+')</li>'));
    return '<div class="bench-controller-note"><strong>Batch controller sharing enabled</strong>'+
      (rows.length?'<ul>'+rows.join('')+'</ul><p>These controllers share worker CPUs and can affect timings.</p>':'<p>No batch controllers were present on the selected workers at review.</p>')+'</div>';
  }
  function chart(groups){
    if(!groups.length)return '';
    const keys=[...new Set(groups.map(x=>x.nodes))].sort((a,b)=>a-b),max=Math.max(...groups.map(g=>g.maximum));
    const x=n=>64+414*(n-keys[0])/Math.max(1,keys.at(-1)-keys[0]),y=s=>128-100*s/max;
    return '<svg class="bench-chart" viewBox="0 0 530 158" role="img" aria-label="Median solver seconds by worker count; exact values and ranges follow in the table">'+
      '<text x="7" y="16">Seconds</text><text x="8" y="33">'+esc(num(max))+'</text><text x="40" y="132">0</text><path d="M58 26 V128 H486" fill="none" stroke="#7c8b91"/>'+
      keys.map(n=>`<text x="${x(n)}" y="149" text-anchor="middle">${n}</text>`).join('')+
      ['local','tcp','rdma'].map((p,i)=>{
        const pts=groups.filter(g=>g.transport===p||(p!=='local'&&g.transport==='local')).sort((a,b)=>a.nodes-b.nodes);
        const color=['#363f47','#80521c','#11666d'][i];
        return `<polyline fill="none" stroke="${color}" stroke-width="2" stroke-dasharray="${p==='tcp'?'6 4':'none'}" points="${pts.map(g=>x(g.nodes)+','+y(g.median)).join(' ')}"/>`+
          pts.map(g=>`<circle cx="${x(g.nodes)}" cy="${y(g.median)}" r="3.5" fill="${color}"><title>${g.nodes} workers, ${caseSize(g.app,g.mode,g.nodes)}, ${g.transport}: ${num(g.median)} seconds</title></circle>`).join('');
      }).join('')+'</svg><p class="muted">Workers on horizontal axis · TCP dashed · RDMA solid · One-worker baseline uses local shared memory.</p>';
  }
  function caseSize(app,mode,workers){
    const scale=mode==='weak'?Number(workers):1;
    const unit=app==='cavity'?'mesh':app==='copper'?'atom count':'case size';
    return scale===1?'1× original '+unit:scale+'× original '+unit;
  }
  window.scienceCaseSize=caseSize;
  function measures(data){
    const sections=[...new Set(data.groups.map(g=>g.app+' '+g.mode))];
    return sections.map(key=>{
      const [app,mode]=key.split(' '), gs=data.groups.filter(g=>g.app===app&&g.mode===mode);
      const best=gs.filter(g=>g.transport==='rdma').at(-1);
      const enough=g=>g&&(data.imported||g.samples===data.form?.repeats);
      const matched=best&&enough(best)&&enough(gs.find(g=>g.nodes===best.nodes&&g.transport==='tcp'));
      const scaled=best&&enough(best)&&enough(gs.find(g=>g.nodes===best.previous_nodes&&g.transport===(g.nodes===1?'local':'rdma')));
      return `<h3>${esc(names[app])} · ${mode==='strong'?'Fixed problem size':'Fixed work per worker'}</h3>`+
        (matched&&best.tcp_ratio?`<p><strong>RDMA vs TCP at ${best.nodes} workers:</strong> ${ratio(best.tcp_ratio)} (TCP seconds ÷ RDMA seconds).</p>`:'')+
        (scaled&&best.scaling_ratio?`<p><strong>${mode==='strong'?'Scaling on RDMA':'Time ratio as the problem grows'} from ${best.previous_nodes} to ${best.nodes} workers:</strong> ${ratio(best.scaling_ratio)}. ${mode==='weak'?'1.00× means the larger problem took the same time.':''}</p>`:'')+
        chart(gs)+'<div class="bench-scroll"><table><caption>Solver timing by path</caption><thead><tr><th>Workers</th><th>Total case size</th><th>Path</th><th>Passing trials</th><th>Median (s)</th><th>Range (s)</th><th>Worker-seconds</th></tr></thead><tbody>'+
        gs.map(g=>`<tr><td>${g.nodes}</td><td>${caseSize(app,mode,g.nodes)}</td><td>${esc(g.transport.toUpperCase())}</td><td>${g.samples}</td><td>${num(g.median)}</td><td>${num(g.minimum)} – ${num(g.maximum)}</td><td>${num(g.worker_seconds)}</td></tr>`).join('')+'</tbody></table></div>';
    }).join('');
  }
  function result(data){
    const signature=JSON.stringify(data);if(signature===fingerprint)return;fingerprint=signature;
    const box=node('result'), id=data.id, path=base+'/runs/'+id;
    const opened=[...box.querySelectorAll('details[open]')].map(d=>d.dataset.section);
    const live=['Running','Queued','Stopping after trial'].includes(data.state);
    const controls=data.imported?'':live?(data.state==='Stopping after trial'?'':'<button class="secondary" id="bench-stop">Stop after current trial</button>'):
        ['Interrupted','Cancelled','Failed'].includes(data.state)?'<label>Confirm environment to continue<input id="bench-again-name"></label><button class="secondary" id="bench-again">Check workers and continue missing trials</button>':'';
    box.hidden=false;
    if(data.kind==='science-pools'){
      const typed=box.querySelector('#bench-again-name')?.value;
      box.innerHTML=window.sciencePools.results(data,live?controls:'');
      if(typed && box.querySelector('#bench-again-name'))box.querySelector('#bench-again-name').value=typed;
      for(const d of box.querySelectorAll('details'))d.open=opened.includes(d.dataset.section);
      return;
    }
    if(data.kind==='runtime-experiment'){box.innerHTML=window.vendorExperimentResults(data,live?controls:'');return;}
    if(data.kind==='pool-comparison'){
      const previous=box.dataset.comparison===id;
      const recovery=['Partial','Failed','Interrupted','Cancelled'].includes(data.state)
        ? '<label>Confirm environment<input id="bench-again-name"></label><button class="secondary" id="bench-again">Retry failed or unfinished pools</button>':'';
      const typed=box.querySelector('#bench-again-name')?.value;
      box.innerHTML=window.poolCompareResults(data,live?controls:recovery);
      if(previous) for(const d of box.querySelectorAll('details[data-section]'))d.open=opened.includes(d.dataset.section);
      if(typed && box.querySelector('#bench-again-name'))box.querySelector('#bench-again-name').value=typed;
      box.dataset.comparison=id;return;
    }
    delete box.dataset.comparison;
    if(data.kind==='inference'){box.innerHTML=window.inferenceResults(data,controls);for(const d of box.querySelectorAll('details'))d.open=opened.includes(d.dataset.section);return;}
    box.innerHTML=`<div class="card-heading"><h2>Experiment results</h2>${badge(data.state,live?'warn':'')}</div>
      <p>${esc(data.apps.map(x=>names[x]).join(' + '))} · ${esc(time(data.created))}</p>
      <p>${data.rows.length}${data.total?' of '+data.total:''} trials recorded · ${data.rows.filter(r=>r.status==='passed').length} passed · ${data.rows.filter(r=>r.status==='failed').length} failed</p>`+
      (data.source?.type==='operator'?'<p>Operator folder: <strong>'+esc(data.source.directory||'Shared results root')+'</strong> / runs.csv</p>':'')+
      (data.imported?'<p>Imported measurements: comparisons use the passing samples in this CSV. Check the original run directory for settings and transport logs.</p>':'')+
      (data.total&&data.rows.filter(r=>r.status==='passed').length<data.total?'<p>Partial results. Comparisons appear once both groups have their requested repeats.</p>':'')+
      (live?`<progress max="${data.total}" value="${data.rows.filter(r=>r.status==='passed').length}" aria-label="Finished trials"></progress><p role="status">${esc(data.progress?.stage||'Waiting for the operator worker')}</p>`:'')+
      (data.error?`<p class="error">${esc(data.error)}</p>`:'')+controls+controllerNote(data.config)+measures(data)+
      (data.groups.length?'<p class="muted">Worker-seconds are workers × median solver time. They exclude setup and are not a billing estimate.</p>':'')+
      (data.rows.length?`<div class="report-actions"><button class="secondary download" data-url="${path}/export/csv" data-name="runs.csv">Download CSV</button><button class="secondary download" data-url="${path}/export/html" data-name="report.html">Download HTML</button></div>`:'')+
      (data.config?`<details data-section="settings"><summary>Run settings and worker identities</summary><pre>${esc(JSON.stringify(data.config,null,2))}</pre></details>`:'')+
      '<details data-section="trials"><summary>Individual trials and diagnostics</summary><div class="bench-scroll"><table><thead><tr><th>Trial</th><th>Status</th><th>Seconds</th><th>Pair / Comm (s)</th><th>Details</th></tr></thead><tbody>'+
      data.rows.map(r=>{const m=data.measurements[r.diagnostics]||{};return `<tr><td>${esc(r.diagnostics)}</td><td>${esc(r.status)}</td><td>${num(r.seconds)}</td><td>${num(m.pair_seconds)} / ${num(m.comm_seconds)}</td><td>${data.imported?'—':'<button class="secondary" data-bench-trial="'+esc(r.diagnostics)+'">Inspect</button>'}</td></tr>`;}).join('')+
      '</tbody></table></div></details><pre id="bench-log" hidden></pre>';
    for(const d of box.querySelectorAll('details')) d.open=opened.includes(d.dataset.section);
  }
  async function load(members=false){
    clearTimeout(timer); if(!active())return;
    const epoch=++serial, id=current();
    if(node('result').dataset.run&&node('result').dataset.run!==id)clearResult();
    try {
      const [hist,detail]=await Promise.all([api(base+'/runs'),id?api(base+'/runs/'+encodeURIComponent(id)):null]);
      if(epoch!==serial||!active())return;
      const runLabel=h=>h.kind==='science-pools'?'Compare pools · '+h.apps.map(a=>names[a]).join(' + '):h.comparison_mode?({'ggml':'Compare pools · GGML only','vendor':'Compare pools · vendor improvement','vendor-q8':'Compare pools · vendor improvement (Q8_0)'}[h.comparison_mode] || 'Compare pools'):h.vendor?window.inferencePairLabel(h.vendor):h.apps.map(a=>names[a]||a).join(' + ');
      const candidates=hist.items.filter(h=>h.state==='Completed'&&h.shape);
      for(const [i,key] of ['compare-a','compare-b'].entries()){
        const el=node(key),before=el.value;el.replaceChildren(...candidates.map(h=>new Option(h.shape+' · '+runLabel(h)+' · '+time(h.created),h.id)));
        if(candidates.some(h=>h.id===before))el.value=before;else if(candidates[i])el.value=candidates[i].id;
      }
      node('compare-go').disabled=candidates.length<2;
      node('history-count').textContent=hist.items.length===1?'1 run':hist.items.length+' runs';
      node('history').innerHTML=hist.items.map(h=>link(h.id,runLabel(h)+' · '+h.state+' · '+time(h.created))).join('')||'<p>No experiments yet.</p>';
      if(detail){const changed=node('result').dataset.run!==detail.id;result(detail);node('result').dataset.run=detail.id;if(changed)node('result').focus();}
      if(members||!catalog){
        const c=await api(base+'/catalog');
        if(epoch!==serial||!active())return;
        drawCatalog(c);
      }
    }catch(e){if(epoch===serial)message(e.message);}
    finally{if(active()&&epoch===serial)timer=setTimeout(()=>load(false),5000);}
  }
  function listen(id,action){
    node(id).addEventListener('click',e=>{e.preventDefault();const b=e.currentTarget;void withFeedback(b,'Working…',action).catch(err=>message(err.message));});
  }
  node('history').addEventListener('click',e=>{
    const link=e.target.closest('a');
    if(link&&link.hash===location.hash&&!node('result').hidden){
      e.preventDefault();e.stopPropagation();node('result').focus();
    }
  });
  node('compare-go').onclick=async()=>{
    const out=node('comparison');out.textContent='Comparing measurements…';
    try{
      const r=await api(base+'/compare?baseline='+encodeURIComponent(val('compare-a'))+'&candidate='+encodeURIComponent(val('compare-b')));
      out.innerHTML='<p>'+esc(r.baseline.shape)+' → '+esc(r.candidate.shape)+'</p><div class="bench-scroll"><table><thead><tr><th>Case / workers</th><th>Paths</th><th>Measure</th><th>Baseline</th><th>Candidate</th><th>Ratio</th><th>Comparison</th></tr></thead><tbody>'+
        r.rows.map(x=>'<tr>'+[x.case+' / '+x.nodes,x.baseline_path+' → '+x.candidate_path,x.metric,num(x.baseline),num(x.candidate),ratio(x.ratio),x.scope].map(t=>'<td>'+esc(t)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
    }catch(e){out.textContent=e.message;}
  };
  let placementEpoch=0;
  node('placement-check').onclick=async()=>{
    const epoch=++placementEpoch, out=node('placement-result'), button=node('placement-check');
    button.disabled=true;out.textContent='Checking the cluster…';
    try {
      const r=await api(base+'/controller-placement');
      if(epoch!==placementEpoch||!active())return;
      if(!r.live){out.textContent='Connect a live cluster to check controller placement.';return;}
      const vms=r.operations_nodes, available=vms.filter(n=>!n.problems.length).length;
      const vmText=vms.length ? (available+' of '+vms.length+' labeled operations VMs Ready and schedulable.') : 'No nodes have the operations label.';
      const issues=vms.filter(n=>n.problems.length).map(n=>'<li>'+esc(n.name)+': '+esc(n.problems.join('; '))+'</li>').join('');
      out.innerHTML='<p>'+esc(vmText)+'</p>'+(issues?'<ul>'+issues+'</ul>':'')+'<ul>'+
        r.controllers.map(c=>'<li><strong>'+esc(c.deployment)+'</strong>: '+esc(c.state)+
        (c.pods.length?' · '+c.pods.map(p=>esc((p.node||'unassigned')+' ('+p.pool+', '+(p.ready?'Ready':'not Ready')+')')).join(', '):'')+'</li>').join('')+'</ul>';
    }catch(err){if(epoch===placementEpoch)out.textContent='Could not check placement: '+err.message;}
    finally{if(epoch===placementEpoch)button.disabled=false;}
  };
  const infer=id=>document.getElementById('infer-'+id);
  infer('pool').onchange=drawInference;
  window.refreshInferencePools=drawInference;
  for(const key of ['goal','paths','scope'])node(key).addEventListener('change',()=>drawScience());
  node('pool').onchange=()=>{selected=[];drawScience();};
  node('include-controllers').onchange=()=>{drawScience();};
  node('pair').onclick=()=>{if(!catalog)return;const usable=catalog.workers.filter(eligible);
    selected=usable.filter(w=>w.eligible).concat(usable.filter(w=>!w.eligible)).slice(0,2).map(w=>w.name);drawScience();};
  node('all-workers').onclick=()=>{if(catalog){selected=catalog.workers.filter(eligible).map(w=>w.name);drawScience();}};
  node('form').addEventListener('input',settingsChanged);
  // Native constraint validation happens before a submit event, including for collapsed settings.
  node('form').addEventListener('invalid',e=>{
    if(e.target!==node('form').querySelector(':invalid'))return;
    const details=e.target.closest('details');if(details)details.open=true;
    invalidate();showReviewStatus((e.target.labels?.[0]?.textContent.trim()||'Setting')+': '+e.target.validationMessage,'error');
  },true);
  node('nodes').addEventListener('change',e=>{const n=e.target.value;selected=val('goal')==='local'?[]:selected.filter(x=>x!==n);if(e.target.checked)selected.push(n);updateSelection();});
  node('preset').onchange=()=>{const quick=val('preset')==='quick';node('steps').value=quick?100:500;node('repeats').value=quick?1:5;settingsChanged();};
  node('go-image').onclick=()=>{
    returnToReview=true;
    node('image-panel').open=true;
    focusAndReveal(imageRequirement()==='unsaved'&&val('image').trim()?node('image-save'):node('image'));
  };
  node('form').onsubmit=e=>{e.preventDefault();
    if(!catalog?.live||!val('goal')||!catalog.workers.length)return;
    if(imageRequirement()){syncImageRequirement();if(!imageSaving)focusAndReveal(node('go-image'));return;}
    let attempt;
    void withFeedback(node('preview'),'Checking workers…',async()=>{
    invalidate();attempt=reviewEpoch;
    const f=form();
    showReviewStatus('Checking the selected workers…','checking');
    const p=await checkWorkers(f);
    if(attempt!==reviewEpoch||!active())return;
    if(JSON.stringify(form())!==JSON.stringify(f)){settingsChanged();return;}
    node('review').innerHTML=`<h3 id="bench-review-title">Review experiment</h3><p>${p.total} trials · ${esc(p.config.pool||catalog.workers[0]?.pool||'RDMA')} · ${esc(f.apps.map(a=>names[a]).join(' + '))} · ${f.steps} steps · ${f.repeats} repeat(s)</p>`+
      f.sizes.map(n=>`<p><strong>${n} worker(s)</strong> · ${caseSize(f.apps.length===1?f.apps[0]:'both',f.mode,n)} · ${esc(f.nodes.slice(0,n).join(', '))} · ${n===1?'local':p.config.standard_only?'TCP':'RDMA and TCP'}</p>`).join('')+
      controllerNote(p.config)+(f.shared_pvc?'<p>Shared case PVC: '+esc(f.shared_pvc)+'</p>':'')+
      `<p>Up to ${Math.max(...f.sizes)*f.ranks} requested Kubernetes CPUs across the selected workers.</p><p class="bench-path">Science image: <code>${esc(p.config.image)}</code></p><label>Type ${esc(env.environment_name)} to start<input id="bench-confirm"></label><button type="button" id="bench-start">Start experiment</button><div id="bench-start-error" class="bench-feedback" data-state="error" role="alert" tabindex="-1"></div>`;
    reviewed={form:f,review:p.review};
    showReviewStatus();node('review').hidden=false;node('preview').setAttribute('aria-expanded','true');focusAndReveal(node('review'));
  }).catch(err=>{if(attempt===reviewEpoch&&active()){showReviewStatus(err.message,'error');focusAndReveal(node('review-status'));}}).finally(syncImageRequirement);};
  node('review').onclick=e=>{if(e.target.id==='bench-start'&&reviewed){
    const plan=reviewed,request={...plan,confirmation:val('confirm')};node('start-error').textContent='';
    void withFeedback(e.target,'Starting…',async()=>{const b=await post('/runs',request);node('include-controllers').checked=false;drawScience();invalidate();message('Experiment queued. You can leave this page.');location.hash='benchmarks/'+b.id;}).catch(err=>{
      if(plan===reviewed&&active()){const el=node('start-error');el.textContent=err.message;focusAndReveal(el);}
    });
  }};
  node('image').oninput=()=>{editing=true;node('image-status').textContent='';settingsChanged();syncImageRequirement();};
  node('image-form').onsubmit=e=>{e.preventDefault();void withFeedback(node('image-save'),'Saving…',async()=>{
    const status=node('image-status');status.dataset.state='';status.textContent='Saving the science image…';
    imageSaving=true;syncImageRequirement();
    try{
      const saved=await api(base+'/image',{method:'PUT',body:JSON.stringify({image:val('image').trim()})});
      editing=val('image').trim()!==saved.image;
      if(catalog)catalog={...catalog,image:saved.image};
      await load(true);
    }finally{imageSaving=false;syncImageRequirement();}
    status.textContent=editing?'Previous image saved. Save your latest edit to use it.':'Science image saved.';message(status.textContent);
    if(returnToReview&&!node('preview').disabled&&active()){
      returnToReview=false;node('image-panel').open=false;showReviewStatus('Science image saved. Your experiment is ready to review.');focusAndReveal(node('preview'));
    }
  }).catch(err=>{const status=node('image-status');status.dataset.state='error';status.textContent=err.message;focusAndReveal(status);});};
  let directory='', snapshot=null, folderEpoch=0;
  function resetPreview(){
    snapshot=null;
    node('folder-review').textContent='';
    node('folder-import').hidden=true;
  }
  async function browse(path){
    const epoch=++folderEpoch;
    resetPreview();
    node('folder-panel').hidden=true;
    node('folder-error').textContent='';
    const d=await api(base+'/imports/operator?directory='+encodeURIComponent(path));
    if(epoch!==folderEpoch||!active())return;
    directory=d.directory;
    node('folder-panel').hidden=false;
    node('folder-path').textContent=d.root+(directory?'/'+directory:'');
    node('folder-up').hidden=!directory;
    node('folder-children').innerHTML=d.folders.map(f=>'<button type="button" class="secondary" data-folder="'+esc(f)+'">'+esc(f)+'/</button>').join('');
    node('folder-file').textContent=[d.file?'runs.csv · '+num(d.file.bytes/1024)+' KiB · '+time(d.file.modified):
      d.folders.length?'Choose a run folder.':'No runs.csv here. Place a benchmark CSV here or choose another folder.',d.note].filter(Boolean).join(' ');
    node('folder-preview').hidden=!d.file;
  }
  function folderAction(b,action){
    const err=node('folder-error');err.textContent='';
    void withFeedback(b,'Reading…',action).catch(e=>{err.textContent=e.message;});
  }
  node('browse').onclick=e=>folderAction(e.currentTarget,()=>browse(''));
  node('folder-up').onclick=e=>folderAction(e.currentTarget,()=>browse(directory.split('/').slice(0,-1).join('/')));
  node('folder-children').onclick=e=>{const b=e.target.closest('[data-folder]');if(b)folderAction(b,()=>browse([directory,b.dataset.folder].filter(Boolean).join('/')));};
  node('folder-preview').onclick=e=>folderAction(e.currentTarget,async()=>{
    const epoch=folderEpoch;
    resetPreview();
    const p=await post('/imports/operator/preview',{directory});
    if(epoch!==folderEpoch||!active())return;
    snapshot={directory,sha256:p.sha256};
    node('folder-review').textContent=p.apps.map(a=>names[a]).join(' + ')+': '+p.trials+' trials · '+p.passed+' passed · '+p.failed+' failed.';
    node('folder-import').hidden=false;
  });
  node('folder-import').onclick=e=>folderAction(e.currentTarget,async()=>{
    if(!snapshot) return;
    const epoch=folderEpoch, request=snapshot; resetPreview();
    const run=await post('/imports/operator',request);
    if(epoch!==folderEpoch||!active())return;
    message('Snapshot imported.');location.hash='benchmarks/'+run.id;
  });
  listen('refresh',()=>load(true));
  listen('import',async()=>{const f=node('file').files[0];if(!f||f.size>1000000)throw Error('Select a runs.csv file up to 1 MB.');
    const b=await post('/imports',{csv_text:await f.text()});message('Results imported.');location.hash='benchmarks/'+b.id;});
  node('result').onclick=e=>{const b=e.target.closest('button');if(!b||b.classList.contains('download'))return;
    void withFeedback(b,'Working…',async()=>{
      const path='/runs/'+current();
      if(b.id==='bench-stop')await post(path+'/stop',{});
      if(b.id==='bench-again')await post(path+'/continue',{confirmation:val('again-name')});
      if(b.dataset.benchTrial){const logs=await api(base+path+'/trial/'+b.dataset.benchTrial);node('log').hidden=false;node('log').textContent=Object.entries(logs).map(([name,body])=>name+'\n'+body).join('\n\n')||'No logs available.';return;}
      await load();
    }).catch(e=>message(e.message));
  };
  window.benchReset=()=>{
    for(const disclosure of document.querySelectorAll('#benchmarks .bench-disclosure')) disclosure.open=false;
    node('history-count').textContent='';clearResult();
    showWorkload(null);window.sciencePools?.reset();node('scope').value='one';node('scope-field').hidden=true;scienceDrafts.clear();scienceWorkload='cavity';node('goal').value='';node('pool').replaceChildren();infer('pool').replaceChildren();node('pool-step').hidden=true;node('science-fields').hidden=true;node('image-panel').hidden=true;window.poolCompareReset?.();window.vendorExperimentReset?.();allCatalog=null;node('comparison').textContent='';window.inferenceReset?.();node('shared-pvc').value='';++placementEpoch;node('placement-panel').open=false;node('placement-result').textContent='';node('placement-check').disabled=false;++folderEpoch;directory='';resetPreview();node('folder-panel').hidden=true;node('folder-error').textContent='';clearTimeout(timer);++serial;catalog=null;selected=[];node('include-controllers').checked=false;invalidate();editing=false;returnToReview=false;node('image-status').textContent='';syncImageRequirement();fingerprint='';};
  window.benchEnter=()=>load(true);
  window.addEventListener('hashchange',()=>{returnToReview=false;invalidate();message('');void load(!catalog);});
})();
