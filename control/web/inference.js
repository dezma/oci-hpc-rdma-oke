'use strict';
(() => {
  const id=s=>document.getElementById('infer-'+s);
  let approved=null,epoch=0;
  const labels={paired:'Baseline and optimized',kernels:'CPU libraries',replicas:'Independent replicas',shard:'Sharded model'};
  const libraries={ggml:'GGML',mkl:'Intel oneMKL',zendnn:'AMD ZenDNN',ampere:'Ampere llama.cpp'};
  window.inferencePairLabel=vendor=>'GGML + '+(libraries[vendor]||vendor);
  // Older catalogs identify the worker shape but omit the paired backend.
  const legacyIntelShapes=new Set(['BM.Optimized3.36','BM.Standard4.Ax.120','BM.Standard3.64','BM.Standard2.52','BM.HPC2.36']);
  window.inferenceLegacyIntel=w=>w.paired_backend===undefined&&legacyIntelShapes.has(w.shape);
  let baseImageKey='';
  const imageDrafts=new Map();
  const message=s=>{id('message').textContent=s;};
  function reset(){++epoch;approved=null;id('review').hidden=true;id('confirm').value='';message('');}
  function showScope(hasPool){
    const goal=id('goal').value,comparison=goal==='paired'||goal==='ggml-pools';
    const local=['replicas','shard','kernels'].includes(goal);
    id('pool-step').hidden=!local;
    id('local').disabled=id('local').hidden=!local||!hasPool;
    document.getElementById('pc-panel').hidden=!comparison;
    const extras=document.getElementById('pc-experiments');
    extras.hidden=goal!=='extras'||!document.getElementById('xp-kind').options.length;
    if(!extras.hidden)extras.open=true;
    return local;
  }
  window.inferenceReset=()=>{
    id('form').reset();baseImageKey='';imageDrafts.clear();lastCatalog=null;
    showScope(false);
    id('compare').hidden=true;id('runtime-field').hidden=true;id('backend-field').hidden=true;id('backend').disabled=true;
    reset();id('nodes').replaceChildren();
  };
  let lastCatalog=null;
  window.inferenceCatalog=c=>{
    lastCatalog=c;
    if(!showScope(c.workers.length)){reset();return;}
    const field=id('image');
    const vendor=c.workers[0]?.paired_backend;
    const supported=['zendnn','ampere','mkl'].includes(vendor) && c.workers.every(w=>w.paired_backend===vendor);
    const available=c.workers.filter(w=>w.cpu_eligible??w.eligible);
    const intel=supported ? vendor==='mkl' : available.length>0 && available.every(window.inferenceLegacyIntel);
    const kernels=id('goal').querySelector('[value="kernels"]');
    kernels.disabled=kernels.hidden=!intel||supported;
    if(c.workers.length&&id('goal').selectedOptions[0]?.disabled)id('goal').value='replicas';
    const replicas=id('goal').value==='replicas', backend=id('backend');
    const selectBackend=replicas&&intel;
    const mkl=backend.querySelector('[value="mkl"]');
    if(selectBackend&&!mkl)backend.add(new Option(libraries.mkl,'mkl'));
    if(!selectBackend&&mkl){backend.value='ggml';mkl.remove();}
    backend.disabled=!selectBackend;id('backend-field').hidden=!selectBackend;
    const one=id('goal').value==='kernels', shards=id('goal').value==='shard';
    id('runtime-field').hidden=!c.workers.length;
    if(!selectBackend)id('backend-field').open=false;
    id('runtime').textContent=one?window.inferencePairLabel('mkl'):libraries[backend.value];
    id('compare').hidden=!(replicas&&supported);
    id('compare').textContent='Compare baseline and optimized on this pool';
    const worker=c.workers[0], tunedIntel=id('goal').value==='kernels'||backend.value==='mkl';
    const baseKey=worker?'base/'+(worker.arch||worker.shape||worker.pool||worker.name)+'/'+(tunedIntel?'mkl':'ggml'):'';
    if(baseImageKey!==baseKey){
      if(baseImageKey)imageDrafts.set(baseImageKey,field.value);
      field.value=imageDrafts.get(baseKey)||'';
      baseImageKey=baseKey;
    }
    if(!field.value && worker && !tunedIntel)field.value=c.release_images?.inference||'';
    id('hint').textContent=one?'Choose one Intel worker. Both libraries run on the same cores.':shards?
       (c.workers[0]?.network==='standard'?'Choose 2 or 4 workers for TCP sharding.':'Choose 2 or 4 workers to measure sharding over both paths.'):'Choose 1–4 workers. '+libraries[backend.value]+' runs one replica on each worker.';

    const prior=new Set([...id('nodes').querySelectorAll(':checked')].map(el=>el.value));
    const box=id('nodes');box.replaceChildren();
    for(const w of c.workers){
      const l=document.createElement('label'); l.className='bench-worker';
      const input=document.createElement('input');input.type=one?'radio':'checkbox';input.name='inference-workers';input.value=w.name;const available=shards&&w.network!=='standard'?w.eligible:(w.cpu_eligible??w.eligible);input.disabled=!available;input.checked=available&&prior.has(w.name)&&(!one||!box.querySelector(':checked'));
      const name=document.createElement('span'); name.textContent=w.name;
      const hint=document.createElement('small');hint.textContent=(shards&&w.network!=='standard'?w.reasons:w.cpu_reasons||w.reasons).join(' ')||w.shape;
      l.append(input,name,hint);box.append(l);
    }
    id('preview').disabled=!c.live||!c.workers.length;
    reset();
  };
  const backendLabel=k=>libraries[k]||k;
  window.inferenceResults=(d,controls)=>{
    const f=d.config, s=d.rows.filter(r=>r.status==='passed').length, report='/api/v1/benchmarks/runs/'+d.id+'/export/';
    const model='Qwen2.5-7B-Instruct · '+(f.profile?.quantization||'Q4_K_M');
    const fmt=x=>Number(x).toLocaleString(undefined,{maximumFractionDigits:2});
    return '<div class="card-heading"><h2>CPU inference results</h2>'+badge(d.state)+'</div><p>'+esc(model)+' · '+esc(labels[f.goal])+
      ' · '+esc(f.threads)+' threads per worker · '+s+' of '+esc(d.total)+' trials passed</p>'+
      (d.progress?'<p role="status">'+esc(d.progress.stage)+'</p>':'')+(d.error?'<p class="error">'+esc(d.error)+'</p>':'')+controls+
      (d.groups.length?'<div class="bench-scroll"><table><thead><tr><th>Workers</th><th>Library / path</th><th>Trials</th><th>Prompt tok/s</th><th>Decode tok/s</th><th>First token (ms)</th><th>Total output tok/s</th></tr></thead><tbody>'+
        d.groups.map(g=>'<tr><td>'+esc(g.nodes)+'</td><td>'+esc(backendLabel(g.backend))+' / '+esc(g.transport)+'</td><td>'+esc(g.samples)+'</td><td>'+fmt(g.prefill_tps)+'</td><td>'+fmt(g.decode_tps)+'</td><td>'+fmt(g.ttft_ms)+'</td><td>'+fmt(g.output_tps)+'</td></tr>').join('')+
        '</tbody></table></div><p class="muted">Medians of passing trials. First token includes prompt processing. Total output tok/s counts generated tokens over the measured batch; replicas answer one request per worker.</p>':'')+
      (d.comparisons||[]).map(x=>'<p>'+esc(x.label)+': <strong>'+fmt(x.ratio)+'×</strong></p>').join('')+
      (d.rows.length?'<div class="report-actions"><button class="secondary download" data-url="'+report+'csv" data-name="inference.csv">Download CSV</button><button class="secondary download" data-url="'+report+'html" data-name="inference.html">Download HTML</button><button class="secondary download" data-url="'+report+'config" data-name="settings.json">Download settings</button></div>':'')+
      '<details data-section="trials"><summary>Trials, CPU placement and transport checks</summary>'+d.rows.map(r=>'<p>'+esc(r.diagnostics)+' · '+esc(r.status)+(r.backend_evidence?' · '+esc(r.backend_evidence):'')+' <button class="secondary" data-bench-trial="'+esc(r.diagnostics)+'">Inspect</button></p>').join('')+'</details><pre id="bench-log" hidden></pre>';
  };
  const form=()=>({...(id('shared-pvc').value.trim()?{shared_pvc:id('shared-pvc').value.trim()}:{}),goal:id('goal').value,backend:id('goal').value==='replicas'?id('backend').value:'ggml',
    nodes:[...id('nodes').querySelectorAll(':checked')].map(i=>i.value),image:id('image').value.trim(),
    threads:Number(id('threads').value),tokens:Number(id('tokens').value),repeats:Number(id('repeats').value)});
  const post=(path,body)=>api('/api/v1/benchmarks/inference/'+path,{method:'POST',body:JSON.stringify(body)});
  id('form').oninput=reset;
  function showLocalForm(){
    if(lastCatalog)window.inferenceCatalog(lastCatalog);else reset();
  }
  id('backend').onchange=showLocalForm;
  function changeTest(scope){
    window.clearVendorExperimentReview?.();reset();showScope(false);
    if(window.refreshInferencePools)window.refreshInferencePools();else showLocalForm();
    if(['paired','ggml-pools'].includes(id('goal').value))window.openVendorComparison({...scope,ggml:id('goal').value==='ggml-pools'});
  }
  id('goal').onchange=()=>changeTest();
  id('compare').onclick=()=>{
    const worker=lastCatalog?.workers[0];
    const selected=id('nodes').querySelector('input:checked')?.value;
    id('goal').value='paired';
    changeTest(worker?{pool:worker.pool||'rdma',node:selected}:{});
  };
  id('form').onsubmit=e=>{e.preventDefault();if(id('local').disabled)return;
    reset();const check=epoch,f=form();
    const count=f.nodes.length;
    if((f.goal==='replicas'&&(count<1||count>4))||(f.goal==='shard'&&![2,4].includes(count))||(f.goal==='kernels'&&count!==1)){message(id('hint').textContent);return;}
    void withFeedback(id('preview'),'Checking…',async()=>{const p=await post('preview',f);
      if(epoch!==check)return;approved={form:f,review:p.review};
      const pool=p.config?.pool||lastCatalog?.workers[0]?.pool||'RDMA';
      id('summary').textContent=p.total+' trials · '+pool+' · '+f.nodes.join(', ')+' · '+(f.goal==='kernels'?window.inferencePairLabel('mkl'):libraries[f.backend])+' · '+f.threads+' threads · '+f.tokens+' output tokens per request · '+(p.config?.shape||'selected workers')+' · '+(f.goal==='shard'?(p.config?.standard_only?'TCP':'RDMA and TCP'):f.nodes.length===1?'local CPU':'independent requests')+(f.shared_pvc?' · Model PVC: '+f.shared_pvc:'')+'.';
      id('confirm-label').textContent='Type '+env.environment_name+' to start';id('review').hidden=false;id('confirm').focus();
    }).catch(err=>{if(check===epoch)message(err.message);});};
  id('start').onclick=()=>{if(!approved)return;const plan=approved;
    void withFeedback(id('start'),'Starting…',async()=>{const r=await post('runs',{...plan,confirmation:id('confirm').value});reset();location.hash='benchmarks/'+r.id;})
      .catch(err=>message(err.message));};
})();
