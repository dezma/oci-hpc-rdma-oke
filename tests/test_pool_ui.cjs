const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),{JSDOM}=require('jsdom');
const dir=path.join(__dirname,'../control/web');
function page(n){return new JSDOM(fs.readFileSync(path.join(dir,n),'utf8'),{runScripts:'outside-only',url:'http://localhost/'});}
const js=(w,f)=>w.eval(fs.readFileSync(path.join(dir,f),'utf8'));
test('a standard-only fleet keeps its pool list and owning stack link visible',()=>{
  const dom=page('index.html'),w=dom.window,d=w.document;
  const css=d.createElement('style');css.textContent=fs.readFileSync(path.join(dir,'styles.css'),'utf8');d.head.append(css);
  d.getElementById('app').hidden=false;d.getElementById('app').dataset.standardOnly='true';
  d.getElementById('fleet').hidden=false;d.getElementById('standard-fleet').hidden=false;
  js(w,'node-pools.js');
  w.renderNodePools({region:'eu-frankfurt-1',owning_stack_ocid:'ocid1.ormstack.oc1.eu-frankfurt-1.cpu',
    standard_workers:[{pool:'inference-arm',shape:'BM.Arm',ready:true}]},null);
  assert.notEqual(w.getComputedStyle(d.getElementById('workload-pools-card')).display,'none');
  assert.notEqual(w.getComputedStyle(d.getElementById('standard-fleet')).display,'none');
  assert.equal(w.getComputedStyle(d.getElementById('capacity')).display,'none');
  assert.match(d.getElementById('fleet-pool-stack').href,/\/ocid1\.ormstack\.oc1\.eu-frankfurt-1\.cpu\?/);
  assert.match(d.getElementById('fleet-pool-summary').textContent,/inference-arm/);
  w.close();
});
test('fleet shows separate shapes and worker counts for three pools on the same cluster',()=>{
  const dom=page('index.html'),w=dom.window,d=w.document;
  js(w,'node-pools.js');
  const env={region:'eu-frankfurt-1',capacity_stack_ocid:'ocid1.ormstack.oc1.eu-frankfurt-1.example',
    nodes:[{pool:'rdma',mode:'dranet',shape:'BM.Fabric',ready:true}],
    standard_workers:[{pool:'inference-x86',shape:'BM.X86',ready:true},{pool:'inference-x86',shape:'BM.X86',ready:false},
      {pool:'inference-arm',shape:'BM.Arm',ready:true}]};
  w.renderNodePools(env,null);
  const rows=[...d.querySelectorAll('#fleet-pool-summary tbody tr')].map(r=>[...r.cells].map(c=>c.textContent));
  assert.deepEqual(rows,[['inference-arm','BM.Arm','Non-RDMA','1 / 1'],['inference-x86','BM.X86','Non-RDMA','1 / 2'],['rdma','BM.Fabric','RDMA','1 / 1']]);
  assert.match(d.getElementById('fleet-pool-stack').href,/resourcemanager\/stacks\/ocid1\.ormstack.*\?region=eu-frankfurt-1$/);
  w.renderNodePools({region:'eu-frankfurt-1',nodes:[],standard_workers:[]},null);
  assert.match(d.getElementById('fleet-pool-summary').textContent,/No workload workers/);
  assert.equal(d.getElementById('fleet-pool-stack').href,'https://cloud.oracle.com/resourcemanager/stacks?region=eu-frankfurt-1');
  dom.window.close();
});
test('pool editor round-trips saved entries and keeps standard images automatic',()=>{
  const dom=page('pools.html'),w=dom.window,d=w.document;js(w,'pool-editor.js');
  d.querySelector('#existing').value=JSON.stringify({first:{type:'Non-RDMA',shape:'BM.Standard.Example',workers:1},fabric:{type:'RDMA',shape:'BM.Optimized3.36',workers:2,image_ocid:'ocid1.image.oc1.example'}});
  d.querySelector('#load').click();assert.equal(d.querySelectorAll('#rows fieldset').length,2);
  assert.equal(d.querySelector('#rows [name=image_ocid]').disabled,true);
  d.querySelector('#editor').dispatchEvent(new w.Event('submit',{cancelable:true}));const result=JSON.parse(d.querySelector('#output').value);
  assert.deepEqual(result.first,{type:'Non-RDMA',shape:'BM.Standard.Example',workers:1});
  assert.equal(result.fabric.image_ocid,'ocid1.image.oc1.example');
  d.querySelector('#rows input[name=key]').value='fabric';
  d.querySelector('#editor').dispatchEvent(new w.Event('submit',{cancelable:true}));assert.equal(d.querySelector('#review').hidden,true);
  dom.window.close();
});
test('Flex sizes survive a draft round trip and are omitted when switching to fixed bare metal',()=>{
  const dom=page('pools.html'),w=dom.window,d=w.document;js(w,'pool-editor.js');
  const vm={type:'Non-RDMA',shape:'VM.Standard.E6.Ax.Flex',workers:1,ocpus:10,memory_in_gbs:32};
  d.querySelector('#existing').value=JSON.stringify({amd:vm});d.querySelector('#load').click();
  const field=k=>d.querySelector('#rows [name="'+k+'"]');
  assert.equal(field('memory_in_gbs').required,true);assert.equal(field('ocpus').value,'10');
  d.querySelector('#editor').dispatchEvent(new w.Event('submit',{cancelable:true}));
  assert.deepEqual(JSON.parse(d.querySelector('#output').value).amd,vm);
  field('shape').value='BM.Standard.E6.Ax.192';field('shape').dispatchEvent(new w.Event('input',{bubbles:true}));
  assert.equal(field('memory_in_gbs').disabled,true);
  d.querySelector('#editor').dispatchEvent(new w.Event('submit',{cancelable:true}));
  assert.deepEqual(JSON.parse(d.querySelector('#output').value).amd,{type:'Non-RDMA',shape:'BM.Standard.E6.Ax.192',workers:1});
  dom.window.close();
});
test('one review / launch includes both pools and separate image digests',async()=>{
  const dom=page('index.html'),w=dom.window,d=w.document, calls=[];
  w.env={environment_name:'test'};w.withFeedback=async(_,__,fn)=>fn();
  w.api=async(url,opt)=>{const body=JSON.parse(opt.body);calls.push([url,body]);
    if(url.endsWith('/preview'))return {config:{pools:body.selections.map((s,i)=>({nodes:[s.node],pool:'pool'+i}))},total:10,review:'a'.repeat(64)};
    return {id:'b'.repeat(32)};};
  js(w,'compare-pools.js');
  w.poolCompareCatalog({live:true,workers:[{pool:'p-one',name:'a',arch:'amd64',shape:'BM.Ex1',cpu_eligible:true},{pool:'p-two',name:'b',arch:'arm64',shape:'BM.Ex2',cpu_eligible:true}]});
  assert.equal(d.querySelector('#pc-preview').disabled,false);
  for(const [i,row] of [...d.querySelectorAll('#pc-choices fieldset')].entries()){row.querySelector('input').click();row.querySelector('[data-image]').value='r.example/ns/cpu@sha256:'+String(i).repeat(64);}
  d.querySelector('#pc-form').dispatchEvent(new w.Event('submit',{cancelable:true}));await new Promise(r=>setImmediate(r));
  assert.equal(d.querySelector('#pc-review').hidden,false);d.querySelector('#pc-confirm').value='test';d.querySelector('#pc-run').click();
  await new Promise(r=>setImmediate(r));assert.equal(calls.length,2);assert.deepEqual(calls[1][1].form,calls[0][1]);assert.equal(calls[1][1].form.selections.length,2);
  assert.notEqual(calls[1][1].form.selections[0].image,calls[1][1].form.selections[1].image);
  assert.equal(w.location.hash,'#benchmarks/'+'b'.repeat(32));dom.window.close();
});
test('vendor comparison reviews both engines and exports complete paired gains',async()=>{
  const dom=page('index.html'),w=dom.window,d=w.document;
  w.env={environment_name:'test'};w.withFeedback=async(_,__,fn)=>fn();
  w.esc=String;w.badge=String;
  const cfg={threads:16,tokens:128,repeats:5,mode:'vendor',pools:[
    {pool:'amd',nodes:['a'],vendor:'zendnn',profile:{quantization:'Q8_0'}},
    {pool:'arm',nodes:['b'],vendor:'ampere',profile:{quantization:'Q4_K_M'},optimized_image:'r.test/ns/ampere@sha256:'+'a'.repeat(64)}]};
  let sent;
  w.api=async(url,opt)=>{sent=JSON.parse(opt.body);return {total:20,config:cfg,review:'a'.repeat(64)};};
  js(w,'compare-pools.js');
  w.poolCompareCatalog({live:true,workers:[{pool:'amd',name:'a',paired_backend:'zendnn',cpu_eligible:true},{pool:'arm',name:'b',paired_backend:'ampere',cpu_eligible:true}]});
  assert.equal(d.querySelector('#pc-mode').value,'vendor-q8');
  assert.equal(d.querySelector('#pc-repeats').value,'3');
  d.querySelector('#pc-mode').value='vendor';d.querySelector('#pc-mode').dispatchEvent(new w.Event('change'));
  const imageField=pool=>d.querySelector('[data-pool="'+pool+'"] [data-image]');
  const fieldText=(pool,attribute)=>d.getElementById(imageField(pool).getAttribute(attribute)).textContent;
  assert.equal(fieldText('amd','aria-labelledby'),'AMD ZenDNN image digest (Q8_0)');
  assert.match(fieldText('amd','aria-describedby'),/one digest.*both GGML and AMD ZenDNN/);
  assert.match(fieldText('arm','aria-describedby'),/selects the Ampere image automatically/);
  const image='r.test/ns/cpu@sha256:'+'4'.repeat(64);
  for(const row of d.querySelectorAll('#pc-choices fieldset')){row.querySelector('input').click();row.querySelector('[data-image]').value=image;}
  d.querySelector('#pc-form').dispatchEvent(new w.Event('submit',{cancelable:true}));await new Promise(r=>setImmediate(r));
  assert.equal(sent.mode,'vendor');assert.match(d.querySelector('#pc-summary').textContent,/AMD ZenDNN · Q8_0/);
  assert.match(d.querySelector('#pc-summary').textContent,/Ampere image \(selected automatically\)/);
  const mode=d.querySelector('#pc-mode');mode.value='vendor-q8';mode.dispatchEvent(new w.Event('change'));
  assert.equal(d.querySelector('#pc-review').hidden,true);
  assert.equal(imageField('amd').value,image);
  assert.equal(imageField('arm').value,'');
  assert.equal(fieldText('arm','aria-labelledby'),'Arm GGML image digest (Q8_0)');
  mode.value='vendor';mode.dispatchEvent(new w.Event('change'));
  assert.equal(d.querySelector('#pc-choices [data-image]').value,image);
  const report=w.poolCompareResults({id:'run',config:cfg,state:'Completed',rows:[{}],groups:[
    {pool:'amd',shape:'E6',node:'a',vendor:'zendnn',baseline:{},optimized:{},baseline_samples:5,optimized_samples:5,change_pct:{ttft_ms:25,decode_tps:-12.5}}]},'');
  assert.match(report,/\+25%/);assert.match(report,/-12.5%/);assert.match(report,/Download CSV/);
  dom.window.close();
});

test('Intel runtime joins the cross-pool launch and select-all skips ineligible workers',async()=>{
  const dom=page('index.html'),w=dom.window,d=w.document;
  w.env={environment_name:'test'};w.withFeedback=async(_,__,fn)=>fn();w.esc=String;w.badge=String;
  const workers=['zendnn','ampere','mkl','mkl'].map((backend,i)=>({name:'n'+i,pool:'p'+i,paired_backend:backend,cpu_eligible:i<3}));
  const image='r.test/cpu@sha256:'+'a'.repeat(64);
  let sent;
  w.api=async(_,opt)=>{sent=JSON.parse(opt.body);return {review:'b'.repeat(64),total:30,config:{pools:[
    {pool:'p2',nodes:['n2'],vendor:sent.intel_runtime,image,optimized_image:'server',profile:{quantization:'Q4_K_M'}}]}};};
  js(w,'compare-pools.js');w.poolCompareCatalog({live:true,workers});
  assert.equal(d.querySelector('#pc-intel-choice').hidden,true);
  assert.equal(d.querySelector('#pc-intel').value,'openvino');
  d.querySelector('#pc-select-all').click();
  assert.equal(d.querySelector('#pc-intel-choice').hidden,false);
  assert.equal(d.querySelectorAll('#pc-choices input:checked').length,3);
  for(const input of d.querySelectorAll('#pc-choices [data-image]:enabled'))input.value=image;
  const submit=async()=>{d.querySelector('#pc-form').dispatchEvent(new w.Event('submit',{cancelable:true}));await new Promise(r=>setImmediate(r));};
  await submit();
  assert.equal(sent.intel_runtime,'openvino');assert.equal(sent.selections.length,3);
  assert.match(d.querySelector('#pc-summary').textContent,/OpenVINO image \(selected automatically\)/);
  d.querySelector('#pc-intel').value='mkl';d.querySelector('#pc-intel').dispatchEvent(new w.Event('change'));
  assert.equal(d.querySelector('#pc-review').hidden,true);
  assert.match(d.querySelector('[data-pool=p2]').textContent,/Intel oneMKL image digest/);
  await submit();assert.equal(sent.intel_runtime,'mkl');
  d.querySelector('[data-pool=p2] input[type=checkbox]').click();
  assert.equal(d.querySelector('#pc-intel-choice').hidden,true);
  await submit();assert.equal(sent.intel_runtime,undefined);
  d.querySelector('[data-pool=p2] input[type=checkbox]').click();
  d.querySelector('#pc-mode').value='ggml';d.querySelector('#pc-mode').dispatchEvent(new w.Event('change'));
  assert.equal(d.querySelector('#pc-intel-choice').hidden,true);
  await submit();assert.equal(sent.intel_runtime,undefined);
  dom.window.close();
});
test('Q8 defaults, FSS-specific digests, and separate result sections', async()=>{
  const dom=page('index.html'),w=dom.window,d=w.document;
  w.env={environment_name:'demo'};w.withFeedback=async(_,__,fn)=>fn();w.esc=String;w.badge=String;
  const workers=['amd64','arm64'].map((arch,i)=>({arch,name:'node'+i,pool:'pool'+i,shape:'shape'+i,cpu_eligible:true,paired_backend:i?'ampere':'zendnn'}));
  const digest=n=>'registry.example/demo/image@sha256:'+n.repeat(64);
  const images={'amd64/zendnn/Q8_0/fss':digest('a'),'arm64/ampere/Q8_0/fss':digest('b')};
  let form;
  w.api=async(_,opt)=>{form=JSON.parse(opt.body);return {config:{pools:[]},review:'a'.repeat(64),storage:[],total:12};};
  js(w,'compare-pools.js');w.poolCompareCatalog({live:true,workers,comparison_images:images});
  assert.equal(d.querySelector('#pc-mode').value,'vendor-q8');
  const storage=d.querySelector('#pc-storage');storage.value='fss';storage.dispatchEvent(new w.Event('change'));
  d.querySelector('#pc-select-all').click();d.querySelector('#pc-pvc').value='test-models';
  d.querySelector('#pc-form').dispatchEvent(new w.Event('submit',{cancelable:true}));
  await new Promise(r=>setImmediate(r));
  assert.equal(form.shared_pvc,'test-models');assert.equal(form.repeats,3);assert.equal(form.check_storage,true);
  assert.deepEqual(form.selections.map(s=>s.image),Object.values(images));
  const host=d.createElement('article');
  host.innerHTML=w.poolCompareResults({id:'demo',config:{mode:'vendor-q8',threads:16,repeats:3,tokens:128},groups:[],rows:[],state:'Running',pool_stages:[]},'');
  assert.deepEqual([...host.querySelectorAll('details>summary')].map(x=>x.textContent),['Run progress','Results']);
  assert.ok(d.querySelector('#pc-panel #pc-setup'));dom.window.close();
});
test('optional runtime selection only offers compatible workers and resets reviewed forms',async()=>{
  const dom=page('index.html'),w=dom.window,d=w.document;
  w.env={environment_name:'demo'};w.api=async(_,params)=>{const f=JSON.parse(params.body);return {config:{shape:'A4',image:'runtime'},review:'b'.repeat(64)};};
  js(w,'runtime-experiments.js');
  w.vendorExperimentCatalog({workers:[{name:'a',pool:'arm',shape:'VM.Standard.A4.Ax.Flex',network:'standard',cpu_eligible:true,paired_backend:'ampere'},
    {name:'i',pool:'intel',shape:'BM.Standard4.Ax.120',network:'standard',cpu_eligible:true,paired_backend:'mkl'}]});
  assert.equal(d.querySelector('#xp-worker').value,'i');
  const kind=d.querySelector('#xp-kind');kind.value='ampere-pytorch';kind.dispatchEvent(new w.Event('change'));
  assert.equal(d.querySelector('#xp-worker').value,'a');assert.equal(d.querySelector('#xp-intel').hidden,true);
  d.querySelector('#xp-form').dispatchEvent(new w.Event('submit',{cancelable:true}));
  await new Promise(r=>setImmediate(r));assert.equal(d.querySelector('#xp-review').hidden,false);
  d.querySelector('#xp-memory').dispatchEvent(new w.Event('input',{bubbles:true}));assert.equal(d.querySelector('#xp-review').hidden,true);
  w.vendorExperimentCatalog({workers:[{name:'a',pool:'arm',shape:'VM.Standard.A4.Ax.Flex',network:'standard',cpu_eligible:true,paired_backend:'ampere'}]});
  assert.deepEqual(Array.from(kind.options,o=>o.value),['ampere-pytorch']);
  assert.equal(d.querySelector('#xp-kind-field').hidden,true);
  assert.match(d.querySelector('#xp-kind-name').textContent,/PyTorch AIO/);
  w.vendorExperimentCatalog({workers:[{name:'e',pool:'amd',network:'standard',cpu_eligible:true,paired_backend:'zendnn'}]});
  assert.equal(d.querySelector('#pc-experiments').hidden,true);
  dom.window.close();
});

test('the test controls pool scope, eligible transports and retained selections', async()=>{
  const dom=page('index.html'),w=dom.window,d=w.document;
  try{
    const el=id=>d.getElementById(id);
    const choose=(id,value)=>{el(id).value=value;el(id).dispatchEvent(new w.Event('change',{bubbles:true}));};
    const names=id=>Array.from(el(id).options,o=>o.value&&JSON.parse(o.value)[0]).filter(Boolean);
    const pickPool=(id,name)=>choose(id,Array.from(el(id).options).find(o=>o.value&&JSON.parse(o.value)[0]===name).value);
    const workers=[];
    function add(pool,count,network,backend,rdmaReady){
      for(let i=0;i<count;i++)workers.push({name:pool+i,pool,network,shape:pool,arch:backend==='ampere'?'arm64':'amd64',
        paired_backend:backend,cpu_eligible:true,eligible:rdmaReady,reasons:[],cpu_reasons:[]});
    }
    add('single',1,'standard','ampere',true);add('standard',2,'standard','zendnn',true);
    add('fabric',2,'rdma','mkl',true);add('cpu-only',2,'rdma','mkl',false);
    w.location.hash='benchmarks';w.token='test';w.$=s=>d.querySelector(s);w.esc=String;el('app').hidden=false;
    w.api=async url=>url.endsWith('/runs')?{items:[]}:{live:true,image:'',workers};
    for(const f of ['inference.js','compare-pools.js','runtime-experiments.js','benchmarks.js'])js(w,f);
    await w.benchEnter();
    el('bench-show-inference').click();
    assert.equal(el('infer-pool-step').hidden,true);
    assert.equal(el('pc-panel').hidden,true);
    choose('infer-goal','paired');
    assert.equal(el('pc-panel').hidden,false);
    assert.equal(d.querySelectorAll('#pc-choices input:checked').length,0);
    assert.equal(d.querySelector('#pc-choices .form-grid').hidden,true);
    el('pc-select-all').click();assert.equal(d.querySelectorAll('#pc-choices input:checked').length,4);
    choose('infer-goal','replicas');assert.deepEqual(names('infer-pool'),['single','standard','fabric','cpu-only']);
    assert.equal(el('infer-local').disabled,true);
    pickPool('infer-pool','standard');d.querySelector('#infer-nodes input').click();
    choose('infer-goal','shard');assert.deepEqual(names('infer-pool'),['standard','fabric']);
    assert.equal(d.querySelector('#infer-nodes input:checked').value,'standard0');
    assert.equal(el('pc-panel').hidden,true);
    choose('infer-goal','ggml-pools');assert.equal(el('pc-mode').value,'ggml');assert.equal(el('infer-pool-step').hidden,true);
    choose('infer-goal','shard');pickPool('infer-pool','fabric');
    assert.equal(d.querySelectorAll('#infer-nodes input:checked').length,0);
    el('bench-show-cavity').click();
    choose('bench-goal','transport');assert.deepEqual(names('bench-pool'),['fabric']);
    choose('bench-goal','strong');assert.deepEqual(names('bench-pool'),['standard','fabric']);
    choose('bench-paths','tcp');assert.ok(names('bench-pool').includes('cpu-only'));
    choose('bench-goal','transport');assert.equal(el('bench-paths').value,'auto');
    pickPool('bench-pool','fabric');el('bench-pair').click();
    assert.equal(d.querySelectorAll('#bench-nodes input:checked').length,2);
    choose('bench-goal','local');assert.equal(d.querySelectorAll('#bench-nodes input:checked').length,1);
    choose('bench-goal','transport');
    workers.find(w=>w.name==='fabric0').eligible=false;
    await w.benchEnter();assert.equal(el('bench-pool').value,'');
    assert.equal(el('bench-pool').disabled,true);assert.equal(el('bench-science-fields').hidden,true);
    assert.match(el('bench-pool-help').textContent,/two RDMA-ready workers/);
  }finally{w.close();}
});

test('a selected report stays in Results and a late refresh cannot reopen it over another test',async()=>{
  const dom=page('index.html'),w=dom.window,d=w.document;
  try{
    const el=id=>d.getElementById(id),run='a'.repeat(32),route='#benchmarks/'+run;
    const detail={id:run,kind:'pool-comparison',state:'Completed',rows:[],groups:[],
      config:{mode:'vendor-q8',threads:16,tokens:128,repeats:3,pools:[{pool:'first'},{pool:'second'}]}};
    const history={items:[{id:run,state:'Completed',comparison_mode:'vendor-q8',created:0}]};
    const catalog={live:true,workers:[{name:'node',pool:'example',network:'standard',paired_backend:'ampere',
      shape:'VM.Standard.A4.Ax.Flex',eligible:true,cpu_eligible:true,reasons:[]}]};
    w.history.replaceState(null,'',route);w.token='test';w.$=s=>d.querySelector(s);
    w.esc=String;w.time=String;w.badge=String;el('app').hidden=false;
    let delay=false,release;
    w.api=async url=>{
      if(url.endsWith('/catalog'))return catalog;
      if(url.endsWith('/runs'))return history;
      assert.ok(url.endsWith('/runs/'+run));
      return delay?new Promise(resolve=>{release=resolve;}):detail;
    };
    for(const f of ['inference.js','compare-pools.js','runtime-experiments.js','benchmarks.js'])js(w,f);
    const report=el('bench-result'),goal=el('infer-goal');
    const choose=value=>{goal.value=value;goal.dispatchEvent(new w.Event('change',{bubbles:true}));};
    const tick=()=>new Promise(resolve=>setImmediate(resolve));
    await w.benchEnter();
    assert.ok(el('bench-results-tools').contains(report));assert.equal(report.hidden,false);
    assert.equal(el('bench-panel-inference').hidden,true);assert.equal(d.activeElement,report);
    assert.match(report.querySelector('h2').textContent,/Baseline and optimized · 2 pools/);
    el('bench-show-inference').click();assert.equal(w.location.hash,'#benchmarks');
    assert.equal(report.hidden,true);
    for(const [kind,scope] of [['paired','one or more pools'],['ggml-pools','two or more pools'],['replicas','one pool'],['shard','one pool'],['extras','one worker in one pool']]){
      assert.ok(goal.querySelector('option[value="'+kind+'"]').textContent.includes('('+scope+')'));
      choose(kind);
    }
    assert.equal(el('pc-experiments').hidden,false);assert.equal(el('pc-panel').hidden,true);
    // Navigate through the real history link with the new form open.
    el('bench-history-panel').open=true;
    const navigated=new Promise(resolve=>w.addEventListener('hashchange',resolve,{once:true}));
    el('bench-history').querySelector('a').click();await navigated;await tick();
    assert.equal(w.location.hash,route);assert.equal(report.hidden,false);assert.equal(d.activeElement,report);
    assert.equal(el('bench-panel-inference').contains(report),false);
    // Switch test while a detail refresh is in flight.
    delay=true;const refresh=w.benchEnter();
    choose('paired');choose('extras');goal.focus();
    assert.equal(w.location.hash,'#benchmarks');assert.equal(report.hidden,true);
    release(detail);await refresh;await tick();
    assert.equal(report.hidden,true);assert.equal(report.childElementCount,0);assert.equal(d.activeElement,goal);
    assert.equal(el('pc-experiments').hidden,false);assert.equal(el('pc-panel').hidden,true);
    assert.equal(el('bench-history').querySelector('a').hash,route);
    delay=false;
    const back=new Promise(resolve=>w.addEventListener('hashchange',resolve,{once:true}));
    w.history.back();await back;await tick();
    assert.equal(w.location.hash,route);assert.equal(report.hidden,false);assert.equal(d.activeElement,report);
  }finally{w.close();}
});

test('science pool comparison follows test selection and submits one reviewed run',async()=>{
  const w=page('index.html').window, d=w.document, el=id=>d.getElementById(id);
  const digest='example.invalid/team/science@sha256:'+'a'.repeat(64);
  const workers=['standard','fabric','busy'].flatMap(pool=>[1,2].map(i=>({
    pool, name:pool+'-'+i, arch:pool==='fabric'?'arm64':'amd64', shape:pool, zone:'ad',
    device:pool==='fabric'?'mlx5_0':'', network:pool==='fabric'?'rdma':'standard',
    eligible:pool!=='busy', cpu_eligible:pool!=='busy', reasons:[], cpu_reasons:[]
  })));
  const requests=[];
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  try{
    w.history.replaceState(null,'','#benchmarks');
    w.token='test';w.env={environment_name:'demo'};w.$=s=>d.querySelector(s);w.esc=String;
    el('app').hidden=false;w.withFeedback=async(_,__,task)=>task();
    w.api=async(url,options)=>{
      if(url.endsWith('/catalog'))return {live:true,workers,image:digest};
      if(!options)return {items:[]};
      const body=JSON.parse(options.body);requests.push(body);
      if(url.endsWith('/preview'))return {review:'a'.repeat(64),total:5,config:{pools:body.pools.map(s=>({
        config:{pool:s.nodes[0].split('-')[0],nodes:s.nodes,sizes:[1,2],standard_only:s.paths==='tcp'},total:s.paths==='tcp'?2:3
      }))}};
      return {id:'b'.repeat(32)};
    };
    for(const file of ['science-pools.js','benchmarks.js'])js(w,file);
    const select=(id,v)=>{el(id).value=v;el(id).dispatchEvent(new w.Event('change',{bubbles:true}));};
    await w.benchEnter();
    el('bench-show-copper').click();
    assert.ok(el('bench-panel-copper').contains(el('sp-form')));
    assert.equal(el('bench-scope-field').hidden,true);
    select('bench-goal','weak');
    assert.equal(el('bench-scope-field').hidden,false);
    assert.equal(el('sp-form').hidden,true);
    select('bench-scope','many');
    assert.equal(el('sp-form').hidden,false);
    assert.equal(el('bench-pool-step').hidden,true);
    assert.equal(el('sp-partition-field').hidden,true);
    assert.equal(el('sp-preview').disabled,true);
    el('sp-all').click();
    assert.equal(d.querySelectorAll('#sp-pools input:checked').length,2);
    assert.equal(d.querySelectorAll('#sp-pools input:disabled').length,1);
    for(const arch of ['amd64','arm64'])d.querySelector('[data-saved="'+arch+'"]').click();
    assert.equal(d.querySelector('[data-arch="arm64"]').value,digest);
    el('sp-form').requestSubmit();await tick();
    assert.equal(el('sp-review').hidden,false);
    assert.ok(el('sp-review').textContent.includes('TCP + RDMA'));
    assert.match(el('sp-review').textContent,/1 worker · 1× original atom count · local/);
    assert.match(el('sp-review').textContent,/2 workers · 2× original atom count · TCP/);
    const groups=['local','tcp','rdma'].map(transport=>({app:'cavity',mode:'weak',
      nodes:transport==='local'?1:2,pool:'pool',transport,median:12,samples:3,expected:3}));
    const panel=d.createElement('div');
    panel.innerHTML=w.sciencePools.results({id:'a'.repeat(32),apps:['cavity'],state:'Completed',
      config:{goal:'weak'},pools:[],rows:[],groups,total:9},'');
    assert.deepEqual(Array.from(panel.querySelectorAll('tbody tr'),r=>r.cells[2].textContent),
      ['1× original mesh','2× original mesh','2× original mesh']);
    assert.equal(w.scienceCaseSize('cavity','strong',2),'1× original mesh');
    assert.equal(w.scienceCaseSize('cavity','weak',4),'4× original mesh');
    assert.equal(requests[0].app,'copper');
    assert.equal(requests[0].repeats,3);
    assert.deepEqual(requests[0].pools.map(p=>p.paths),['tcp','auto']);
    el('sp-rdma').click();
    assert.equal(el('sp-review').hidden,true);
    el('sp-form').requestSubmit();await tick();
    assert.deepEqual(requests[1].pools.map(p=>p.paths),['tcp','tcp']);
    el('sp-confirm').value='demo';el('sp-start').click();await tick();
    assert.deepEqual(requests[2].form,requests[1]);
    assert.equal(w.location.hash,'#benchmarks/'+'b'.repeat(32));
    const detail=w.sciencePools.results({id:'f'.repeat(32),apps:['copper'],state:'Partial',total:3,
      rows:[{pool:'east',diagnostics:'0:copper-strong-1-1-local',status:'passed',seconds:4}],
      pools:[{pool:'east',passed:1,error:''},{pool:'west',passed:0,error:'Image check failed'}],groups:[],config:{}},'');
    assert.match(detail,/Download combined CSV/);
    assert.match(detail,/Retry unfinished pools/);
    assert.match(detail,/data-bench-trial="0:copper-strong-1-1-local"/);
    assert.match(detail,/west · Image check failed/);
  }finally{w.close();}
});
