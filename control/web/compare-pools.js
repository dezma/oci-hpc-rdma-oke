'use strict';
(() => {
  const el = id => document.getElementById('pc-' + id);
  const path = '/api/v1/benchmarks/pool-comparisons/';
  let plan = null, generation = 0, stamp = '', catalogData = null;
  const drafts = new Map();
  const vendors = {zendnn:'AMD ZenDNN', ampere:'Ampere llama.cpp', mkl:'Intel oneMKL', openvino:'Intel OpenVINO'};
  const supported = w => Object.hasOwn(vendors, w.paired_backend);
  function imageLabel(backend, mode) {
    if (mode === 'ggml') return 'GGML inference image digest';
    const quant = backend === 'zendnn' || mode === 'vendor-q8' ? 'Q8_0' : 'Q4_K_M';
    return (backend === 'ampere' ? 'Arm GGML' : backend === 'openvino' ? 'x86 GGML' : vendors[backend])+' image digest ('+quant+')';
  }
  function imageGuide(backend, arch, quant, storage){
    if(storage==='fss'){
      const kind=backend==='zendnn'?'zendnn':backend==='mkl'?'intel':'portable';
      return 'On a native '+arch+' builder, run bash workloads/inference/build-fss-runtime.sh '+kind+' '+quant+' REGISTRY/NAMESPACE/REPOSITORY from the project source. Seed the matching model on the shared claim.';
    }
    if(backend==='zendnn')return 'On the x86 operator run bash /opt/oke-hpc-control/inference/publish-zendnn.sh REGISTRY/NAMESPACE/REPOSITORY. Use the printed dual-engine Q8_0 digest.';
    const base=arch==='arm64'?'Build the portable GGML image on a native Arm64 builder using provisioning/build-native-image.sh inference REGISTRY/NAMESPACE/REPOSITORY.':
      'On the x86 operator, run oke-hpc build inference, then oke-hpc publish inference REGISTRY/NAMESPACE/REPOSITORY.';
    return base+(quant==='Q8_0'?' To add the Q8_0 weights to that image, follow “Prepare Q8_0 images on the operator” in docs/UI.md.':' Use the published digest for the Q4_K_M profile.');
  }
  function reset() {
    plan = null; generation++; el('review').hidden = true; el('confirm').value = ''; el('message').textContent = '';
  }
  window.poolCompareReset = () => { reset(); stamp=''; catalogData=null; drafts.clear(); el('choices').replaceChildren(); el('panel').open=false; el('intel').value='openvino';el('intel-choice').hidden=true; };
  function showIntelChoice(){
    const selectedIntel=el('choices').querySelector('[data-intel] input[type=checkbox]:checked');
    el('intel-choice').hidden=el('mode').value==='ggml'||!selectedIntel;
    el('intel').disabled=el('intel-choice').hidden;
  }
  window.poolCompareCatalog = catalog => {
    if (!catalogData) {
      const eligible = new Set(catalog.workers.filter(w=>w.cpu_eligible && supported(w)).map(w=>w.pool||'rdma'));
      const goal=document.getElementById('infer-goal').value;
      el('mode').value = goal==='ggml-pools'?'ggml':goal==='paired'||eligible.size?'vendor-q8':'ggml';
    }
    catalogData = catalog;
    const mode = el('mode').value;
    el('title').textContent=mode==='ggml'?'GGML comparison (two or more pools)':'Baseline and optimized (one or more pools)';
    el('pool-legend').textContent=mode==='ggml'?'Select at least two pools for a GGML comparison':'Select one or more pools for baseline vs optimized';
    const intel=el('intel').value;
    el('quant-choice').hidden=mode!=='ggml';
    const storage=el('storage').value, quant=el('quant').value;
    el('pvc-choice').hidden=storage!=='fss'; el('pvc').required=storage==='fss';
    const sig=JSON.stringify([mode,intel,storage,quant,catalog.comparison_images,catalog.live,catalog.release_images?.inference,catalog.workers.map(w=>[w.pool,w.name,w.uid,w.boot_id,w.cpu_eligible,w.shape,w.arch,w.paired_backend,w.cpu_reasons])]);
    if(stamp===sig)return;
    const previous=new Map([...el('choices').querySelectorAll('fieldset')].map(row=>[row.dataset.pool,
      {checked:row.querySelector('input').checked,node:row.querySelector('select').value,key:row.dataset.imageKey,image:row.querySelector('[data-image]').value}]));
    for (const [pool, fields] of previous) drafts.set(fields.key, fields.image);
    stamp=sig; reset(); el('choices').replaceChildren();
    el('method').textContent = mode==='ggml' ? 'Measure simultaneous GGML requests across pools.' :
      (mode==='vendor-q8' ? 'Use Qwen2.5-7B Q8_0 images on every pool for comparable absolute rates.' :
       'Use the model profile indicated for each pool to measure its runtime gain.')+
      ' Each round measures GGML and the vendor build on the same physical cores.';
    const pools=new Map();
    for(const w of catalog.workers){const p=w.pool||'rdma';if(!pools.has(p))pools.set(p,[]);pools.get(p).push(w);}
    let available=0;
    for(const [pool,workers] of pools){
      const row=document.createElement('fieldset'), title=document.createElement('legend'), label=document.createElement('label');
      row.dataset.pool=pool; const choose=document.createElement('input');choose.type='checkbox';
      const usable=workers.filter(w=>w.cpu_eligible && (mode==='ggml'||supported(w))); choose.disabled=!usable.length; if(usable.length)available++;
      choose.checked=!!previous.get(pool)?.checked&&usable.length>0;
      label.append(choose,document.createTextNode(' '+pool+' · '+[workers[0].shape,workers[0].arch].filter(Boolean).join(' · ')));title.append(label);row.append(title);
      const grid=document.createElement('div');grid.className='form-grid';
      const runtime=document.createElement('p');
      const nl=document.createElement('label'), sl=document.createElement('select');nl.append('Worker', sl);
      for(const w of workers){const o=new Option(w.name+(usable.includes(w)?'':w.cpu_eligible?' · no supported vendor engine':' · '+(w.cpu_reasons||[]).join(' ')),w.name);o.disabled=!usable.includes(w);sl.add(o);}
      sl.value=usable.some(w=>w.name===previous.get(pool)?.node)?previous.get(pool).node:(usable[0]?.name||'');
      const il=document.createElement('label'), caption=document.createElement('span'), img=document.createElement('input');
      const hint=document.createElement('small');
      caption.id='pc-image-label-'+el('choices').childElementCount;
      hint.id='pc-image-help-'+el('choices').childElementCount;
      il.append(caption,img,hint); img.dataset.image=''; img.placeholder='registry/namespace/image@sha256:…';
      img.setAttribute('aria-labelledby',caption.id);
      function refreshLabel(){
        const worker=workers.find(w=>w.name===sl.value);
        const capability=worker?.paired_backend;
        const vendor=capability==='mkl'?intel:capability;
        row.toggleAttribute('data-intel',capability==='mkl');
        runtime.textContent=!usable.length?'Unavailable: '+(workers.some(w=>w.cpu_eligible)?'no vendor runtime is configured for this CPU.':'no eligible worker in this pool.'):
          mode==='ggml'?'Runtime: GGML':'Runtimes: GGML + '+vendors[vendor];
        caption.textContent=mode==='ggml'||vendor ? imageLabel(vendor,mode) : 'Vendor image unavailable';
        row.dataset.vendor=vendor||'';
        hint.hidden=storage!=='fss'&&(mode==='ggml'||!vendor);
        if(hint.hidden){
          hint.textContent='';
          img.removeAttribute('aria-describedby');
        }else{
          hint.textContent=storage==='fss'
            ? 'Use the runtime-only image. The operator stages verified model shards from the claim.'
            : vendor==='openvino'
            ? 'Enter the x86 GGML image containing the model. The operator selects the pinned OpenVINO server automatically.'
            : vendor==='ampere'
            ? 'Enter one digest for Arm GGML. The operator selects the Ampere image automatically.'
            : 'Enter one digest for the image containing both GGML and '+vendors[vendor]+'.';
          img.setAttribute('aria-describedby',hint.id);
        }
        const backend=mode==='ggml'?'ggml':vendor;
        const weights=mode==='ggml'?quant:(backend==='zendnn'||mode==='vendor-q8'?'Q8_0':'Q4_K_M');
        guide.hidden=!worker;
        guideText.textContent=worker?imageGuide(backend,worker.arch,weights,storage):'';
        const key=[worker?.arch,backend,weights,storage].join('/');
        if(key!==row.dataset.imageKey){
          const prior=row.dataset.imageKey?null:previous.get(pool);
          if(row.dataset.imageKey)drafts.set(row.dataset.imageKey,img.value);
          row.dataset.imageKey=key;
          img.value=prior?.key===key?prior.image:(drafts.get(key)||catalog.comparison_images?.[key]||'');
          advanced.open=!img.value;
        }
      }
      const advanced=document.createElement('details'), titleImage=document.createElement('summary');
      const guide=document.createElement('details'), guideTitle=document.createElement('summary'), guideText=document.createElement('p');
      guideTitle.textContent='Prepare this image';guide.append(guideTitle,guideText);
      titleImage.textContent='Runtime image'; advanced.append(titleImage,il,guide);
      refreshLabel(); sl.addEventListener('change',()=>{refreshLabel();showIntelChoice();});
      img.addEventListener('change',()=>{
        if(mode==='ggml'||!img.value.trim()||row.dataset.vendor!=='zendnn')return;
        for(const other of el('choices').querySelectorAll('[data-vendor="zendnn"] [data-image]')){
          if(!other.value)other.value=img.value.trim();
        }
      });
      function enable(){
        grid.hidden=sl.disabled=img.disabled=!choose.checked;
        runtime.hidden=!choose.checked&&usable.length>0;img.required=choose.checked;
      }
      choose.onchange=()=>{enable();showIntelChoice();};enable();grid.append(nl,advanced);row.append(runtime,grid);el('choices').append(row);
    }
    showIntelChoice();
    const minimum=mode==='ggml'?2:1;
    el('preview').disabled=!catalog.live||available<minimum;
    if(available<minimum)el('message').textContent=mode==='ggml'?'Two different pools need an eligible GGML worker.':'No pool has an eligible worker with a configured vendor runtime.';
  };
  window.openVendorComparison=({pool,node,ggml=false}={})=>{
    el('panel').hidden=false;el('panel').open=true;el('setup').open=true;
    el('mode').closest('label').hidden=ggml;
    el('mode').querySelector('[value="ggml"]').hidden=!ggml;
    const profile=ggml?'ggml':el('mode').value==='vendor'?'vendor':'vendor-q8';
    el('mode').value=profile;
    if(!catalogData){el('message').textContent='Refresh Benchmarks to load the worker pools.';return;}
    window.poolCompareCatalog(catalogData);
    const unavailable=el('mode').value==='ggml'?'Two different pools need an eligible GGML worker.':'No pool has an eligible worker with a configured vendor runtime.';
    reset();showIntelChoice();
    if(el('preview').disabled&&catalogData.live){el('message').textContent=unavailable;return;}
    if(!pool)return;
    for(const row of el('choices').querySelectorAll('fieldset')){
      const check=row.querySelector('input[type=checkbox]');
      const wanted=!check.disabled&&row.dataset.pool===pool;
      if(check.checked!==wanted)check.click();
      const worker=row.querySelector('select');
      if(wanted&&node&&Array.from(worker.options).some(o=>o.value===node&&!o.disabled)){
        worker.value=node;worker.dispatchEvent(new Event('change',{bubbles:true}));
      }
    }
    reset();showIntelChoice();
    if(!el('choices').querySelector('input[type=checkbox]:checked'))
      el('message').textContent=pool?'This pool has no eligible vendor worker. Choose another pool below.':'No eligible vendor workers are available.';
  };
  el('mode').onchange=()=>{ if(catalogData) window.poolCompareCatalog(catalogData); };
  for(const id of ['intel','storage','quant']) el(id).onchange=el('mode').onchange;
  el('select-all').onclick=()=>{
    for(const box of el('choices').querySelectorAll('input[type=checkbox]:enabled')){
      if(!box.checked)box.click();
    }
  };
  const post=(route,body)=>api(path+route,{method:'POST',body:JSON.stringify(body)});
  el('form').oninput=reset;
  el('form').onsubmit=e=>{
    e.preventDefault();reset();const rev=generation;
    const selections=[...el('choices').querySelectorAll('fieldset')].filter(row=>row.querySelector('input').checked)
      .map(row=>({node:row.querySelector('select').value,image:row.querySelector('[data-image]').value.trim()}));
    if(!selections.length||(el('mode').value==='ggml'&&selections.length<2)){
      el('message').textContent=el('mode').value==='ggml'?'Choose at least two different pools.':'Choose at least one eligible CPU pool.';
      return;
    }
    const form={selections,check_storage:true,mode:el('mode').value,threads:Number(el('threads').value),tokens:Number(el('tokens').value),repeats:Number(el('repeats').value)};
    if(el('storage').value==='fss') form.shared_pvc=el('pvc').value.trim();
    if(el('budget').value) form.image_budget_gib=Number(el('budget').value);
    if(form.mode==='ggml') form.baseline_quant=el('quant').value;
    if(form.mode!=='ggml' && !el('intel-choice').hidden)form.intel_runtime=el('intel').value;
    void withFeedback(el('preview'),'Checking workers…',async()=>{
      const p=await post('preview',form);if(rev!==generation)return;plan={form,review:p.review};
      const paired=form.mode!=='ggml';
      el('summary').replaceChildren();
      for(const c of p.config.pools){
        const item=document.createElement('p'), heading=document.createElement('strong');
        heading.textContent=c.pool+' ('+c.nodes[0]+') · '+(paired?'GGML and '+vendors[c.vendor]+' · '+c.profile.quantization:'GGML');
        item.append(heading);
        const disk=p.storage?.find(v=>v.node===c.nodes[0]);
        item.append(document.createElement('br'),[c.profile?.model||'',c.profile?.quantization||'',form.threads+' cores',form.tokens+' output tokens',c.shared_pvc?'FSS claim '+c.shared_pvc:'Image-backed weights'].join(' · '));
        if(disk) item.append(document.createElement('br'),'Free node/image disk '+disk.node_free_gib+' / '+disk.image_free_gib+' GiB · estimated requirement '+disk.required_gib+' GiB');
        const images=[['Pool image',c.image],[(c.vendor==='openvino'?'OpenVINO':'Ampere')+' image (selected automatically)',c.optimized_image]];
        for(const [label,ref] of images){
          if(!ref)continue;
          const code=document.createElement('code');code.textContent=ref;
          item.append(document.createElement('br'),label+' ',code);
        }
        el('summary').append(item);
      }
      if(new Set(p.config.pools.map(c=>c.profile?.quantization)).size>1)el('summary').append('Different precisions selected. Only within-pool gains will be compared. ');
      el('summary').append(p.total+' timed requests · '+form.repeats+' rounds'+(paired?' · two engines per worker.':'.'));
      el('confirm-label').textContent='Type '+env.environment_name+' to start';el('review').hidden=false;el('confirm').focus();
    }).catch(err=>{if(rev===generation)el('message').textContent=err.message;});
  };
  el('run').onclick=()=>{
    if(!plan)return;const body={...plan,confirmation:el('confirm').value};
    void withFeedback(el('run'),'Starting…',async()=>{const r=await post('runs',body);reset();location.hash='benchmarks/'+r.id;})
      .catch(err=>el('message').textContent=err.message);
  };
  el('status').onclick=()=>{
    const id=el('pool-id').value.trim();
    if(!/^ocid1[.]nodepool[.][A-Za-z0-9._-]+$/.test(id)){el('pool-status').textContent='Enter an OKE node pool OCID.';return;}
    void withFeedback(el('status'),'Reading OKE…',async()=>{
      const p=await api('/api/v1/benchmarks/pool-status?pool_id='+encodeURIComponent(id));
      const size=p.shape.endsWith('.Flex')&&p.ocpus!=null&&p.memory_in_gbs!=null?' · configured '+p.ocpus+' OCPUs / '+p.memory_in_gbs+' GB per worker':'';
      el('pool-status').textContent=p.name+' ('+p.shape+size+'): '+p.requested+' requested · '+p.provisioned+' ACTIVE in OKE · '+p.registered+' registered · '+p.ready+' Kubernetes Ready.';
    }).catch(e=>el('pool-status').textContent='Counts unavailable: '+e.message);
  };
  window.poolCompareResults=(d,controls)=>{
    const number=x=>Number.isFinite(x)?x.toLocaleString(undefined,{maximumFractionDigits:2}):'—';
    const count=d.config.pools?.length||new Set(d.groups.map(g=>g.pool).filter(Boolean)).size;
    const scope=count?' · '+count+(count===1?' pool':' pools'):'';
    const progress = d.progress && ['running','queued'].includes(String(d.state).toLowerCase()) ? '<p>'+esc(d.progress.stage)+'</p>' : '';
    const stages=(d.pool_stages||[]).map(s=>'<li>'+esc(s.pool)+' · '+esc(s.stage)+(d.state==='Running'?' · '+(s.elapsed_s??0)+' s':'')+'</li>').join('');
    const messages='<details data-section="progress" '+(d.state==='Running'||d.state==='Queued'?'open':'')+'><summary>Run progress</summary>'+progress+'<ul>'+stages+'</ul>'+(d.error?'<p class="error">'+esc(d.error)+'</p>':'')+controls+'</details><details data-section="results" open><summary>Results</summary>';
    const exports=d.rows.length?'<div class="report-actions">'+['csv','html','config'].map(k=>'<button class="secondary download" data-url="/api/v1/benchmarks/runs/'+esc(d.id)+'/export/'+k+'" data-name="pool-comparison.'+(k==='config'?'json':k)+'">'+({csv:'Download CSV',html:'Download HTML',config:'Download settings'}[k])+'</button>').join('')+'</div>':'';
    if(d.config.mode && d.config.mode!=='ggml'){
      const metrics={prefill_tps:'Prefill (tok/s)',decode_tps:'Decode (tok/s)',ttft_ms:'First token (ms)',output_tps:'End-to-end output (tok/s)'};
      const overview='<div class="bench-scroll"><table><thead><tr><th>Pool / shape</th><th>Vendor runtime</th><th>Weights</th><th>Passing repeats</th><th>End-to-end gain</th><th>Range (tok/s)</th>'+
        Object.values(metrics).map(label=>'<th>'+label+'</th>').join('')+'</tr></thead><tbody>'+
        d.groups.map(g=>'<tr><td>'+esc(g.pool)+'<br>'+esc(g.shape)+'</td><td>'+esc(vendors[g.vendor])+'</td><td>'+esc(g.quantization||'—')+'</td><td>'+
          g.optimized_samples+'/'+d.config.repeats+'</td><td>'+number(g.change_pct.output_tps)+(Number.isFinite(g.change_pct.output_tps)?'%':'')+'</td><td>'+(g.optimized_range?.output_tps||[]).map(number).join('–')+'</td>'+Object.keys(metrics).map(k=>'<td>'+number(g.optimized[k])+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
      const mixed=new Set(d.groups.map(g=>g.quantization)).size>1;
      const ranked=d.groups.filter(g=>g.rankable).sort((a,b)=>b.baseline.output_tps-a.baseline.output_tps);
      const ranking=ranked.length?'<h3>GGML baseline ranking</h3><div class="bench-scroll"><table><thead><tr><th>Pool</th><th>End-to-end (tok/s)</th><th>Range (tok/s)</th><th>Prefill (tok/s)</th><th>Decode (tok/s)</th><th>First token (ms)</th><th>Repeats</th></tr></thead><tbody>'+ranked.map(g=>'<tr><td>'+esc(g.pool)+'</td><td>'+number(g.baseline.output_tps)+'</td><td>'+g.baseline_range.output_tps.map(number).join('–')+'</td><td>'+number(g.baseline.prefill_tps)+'</td><td>'+number(g.baseline.decode_tps)+'</td><td>'+number(g.baseline.ttft_ms)+'</td><td>'+g.baseline_samples+'</td></tr>').join('')+'</tbody></table></div>':'<p>Ranking requires matching model, precision, prompt, threads, output length, and complete baseline repeats.</p>';
      const notes=(mixed?'<p>These pools use different quantizations. Compare absolute rates within a quantization, or run Q8_0 on every pool.</p>':'')+
        (d.groups.some(g=>g.vendor==='openvino')?'<p>The Intel result measures the OpenVINO image. oneDNN dense execution is unconfirmed.</p>':'');
      return '<div class="card-heading"><h2>Baseline and optimized'+scope+'</h2>'+badge(d.state)+'</div><p>'+
        esc(d.config.threads)+' physical cores · '+esc(d.config.tokens)+' output tokens · '+esc(d.config.repeats)+' repeats per engine. Positive improvement means higher throughput or lower first-token latency.</p>'+
        messages+(d.groups.length>1?ranking:'')+'<h3>Vendor runtime and gain over GGML</h3>'+overview+notes+d.groups.map((g,i)=>{
          const lines=Object.entries(metrics).map(([key,label])=>{
            const change=g.change_pct[key];
            return '<tr><th scope="row">'+label+'</th><td>'+number(g.baseline[key])+'</td><td>'+number(g.optimized[key])+'</td><td>'+
              (Number.isFinite(change)?(change>0?'+':'')+number(change)+'%':'—')+'</td></tr>';
          }).join('');
          return '<h3>'+esc(g.pool)+' · '+esc(g.shape)+'</h3><p>'+esc(g.node)+' · '+esc(g.quantization)+' · passing repeats: GGML '+g.baseline_samples+'/'+d.config.repeats+', '+esc(vendors[g.vendor])+' '+g.optimized_samples+'/'+d.config.repeats+'</p>'+
            (g.error?'<p class="error">'+esc(g.error)+'</p>':'')+'<div class="bench-scroll"><table><thead><tr><th>Metric</th><th>GGML median</th><th>'+esc(vendors[g.vendor])+' median</th><th>Improvement</th></tr></thead><tbody>'+lines+'</tbody></table></div>'+
            '<button class="secondary download" data-url="/api/v1/benchmarks/runs/'+esc(d.id)+'/pools/'+i+'" data-name="pool-'+i+'.json">Worker details</button>';
        }).join('')+exports+'</details>';
    }
    const header='<tr><th>Pool / shape</th><th>Worker</th><th>Samples</th><th>End-to-end (tok/s)</th><th>Range (tok/s)</th><th>Prefill (tok/s)</th><th>Decode (tok/s)</th><th>First token (ms)</th><th>Outcome</th></tr>';
    return '<div class="card-heading"><h2>GGML comparison'+scope+'</h2>'+badge(d.state)+'</div><p>'+esc(d.config.threads)+' physical cores · '+esc(d.config.tokens)+' output tokens · '+esc(d.config.repeats)+' rounds. Times and rates are medians of passing requests.</p>'+
      messages+
      '<div class="bench-scroll"><table><thead>'+header+'</thead><tbody>'+d.groups.map((g,i)=>({g,i})).sort((a,b)=>(b.g.samples===d.config.repeats)-(a.g.samples===d.config.repeats)||b.g.output_tps-a.g.output_tps).map(({g,i})=>'<tr><td>'+esc(g.pool)+'<br>'+esc(g.shape)+' · '+esc(g.arch)+'<br><button class="secondary download" data-url="/api/v1/benchmarks/runs/'+esc(d.id)+'/pools/'+i+'" data-name="pool-'+i+'.json">Worker details</button></td><td>'+esc(g.node)+'</td><td>'+g.samples+'/'+d.config.repeats+'</td><td>'+number(g.output_tps)+'</td><td>'+(g.output_range||[]).map(number).join('–')+'</td><td>'+number(g.prefill_tps)+'</td><td>'+number(g.decode_tps)+'</td><td>'+number(g.ttft_ms)+'</td><td>'+esc(g.error||(g.samples===d.config.repeats?'Complete':'Incomplete'))+'</td></tr>').join('')+'</tbody></table></div>'+
      '<p>Timed rounds with confirmed overlap across every selected pool: '+d.overlap.filter(x=>x>0).length+' / '+d.config.repeats+'. The CSV includes request times and clock bounds.</p>'+
      exports+'</details>';
  };
})();
