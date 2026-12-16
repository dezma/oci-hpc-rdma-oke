// Exercise the benchmark page's navigation and form events without a cluster.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const base=path.join(__dirname,'../control/web');
const html=fs.readFileSync(path.join(base,'index.html'),'utf8');
const map=new Map(), events={}, calls=[];
let focus=null, inView=null, previewDeadline=null, previewResponder, saveResponder, startError='';
function element(id){
  if(!map.has(id))map.set(id,{value:'',hidden:false,dataset:{},addEventListener(k,f){this[k]=f;},
    setAttribute(k,v){this[k]=v;},getAttribute(k){return this[k]??null;},removeAttribute(k){delete this[k];},appendChild(child){child.parentElement=this;},
    replaceChildren(...children){this.children=children;this.value=children[0]?.value||'';},querySelector(){return {};},querySelectorAll(){return [];},focus(){focus=id;},scrollIntoView(){inView=id;},files:[]});
  return map.get(id);
}
for(const m of html.matchAll(/\bid="(bench-[a-z-]+)"/g)){assert.ok(!map.has(m[1]));element(m[1]);}
const n=s=>element('bench-'+s);
const esc=s=>String(s??'').replace(/[<>&"]/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;'}[c]));
const w={addEventListener(k,f){events[k]=f;}};
let rid='a'.repeat(32),detail=null;
const digest='registry.example.org/team/hpc-benchmarks@sha256:'+'a'.repeat(64);
const previewResult=()=>({total:10,review:'f'.repeat(64),config:{image:digest}});
const location={hash:'#benchmarks'},catalog={live:true,image:'',
  workers:[{name:'worker-a',eligible:true,reasons:[]},{name:'worker-b',eligible:false,reasons:['A claim is in use.']},{name:'worker-c',eligible:true,reasons:[]}]};
async function api(url,opt={}){
  const body=opt.body&&JSON.parse(opt.body);calls.push([url,body]);
  if(url.includes('/imports/operator?directory='))return {root:'/srv/results',directory:'',folders:[],file:{bytes:512,modified:1},note:''};
  if(url.endsWith('/imports/operator/preview'))return {trials:2,passed:2,failed:0,apps:['cavity'],sha256:'d'.repeat(64)};
  if(url.endsWith('/imports/operator'))return {id:rid};
  if(url.endsWith('/controller-placement'))return {live:true,operations_nodes:[{name:'ops-1',problems:[]}],
    controllers:[{deployment:'mpi-operator',state:'Verified on operations VMs',pods:[{node:'ops-1',pool:'operations',ready:true}]},
                 {deployment:'kueue-controller-manager',state:'Not installed',pods:[]}]};
  if(url.endsWith('/catalog'))return catalog;
  if(url.endsWith('/image'))return saveResponder(body);
  if(url.endsWith('/runs')&&!body)return {items:[]};
  if(url.endsWith('/preview'))return previewResponder(body,opt.signal);
  if(url.endsWith('/runs')&&body&&startError)throw Error(startError);
  if(url.endsWith('/runs')||url.endsWith('/imports'))return {id:rid};
  if(url.endsWith('/'+rid))return detail;
  throw Error(url);
}
const firstButtons=['inference','cavity','copper'].map(app=>{
  const button=element('first-'+app);button.dataset.firstRun=app;return button;
});
const context={Option:class{constructor(text,value){this.text=text;this.value=value;}},document:{getElementById:id=>element(id),querySelectorAll:selector=>selector==='[data-first-run]'?firstButtons:[]},window:w,token:'test',location,$:()=>element('app'),api,
  esc,time:()=>'',badge:esc,env:{environment_name:'community-test'},AbortController,
  setTimeout(f,ms){if(ms===120_000)previewDeadline=f;return f;},clearTimeout(f){if(f===previewDeadline)previewDeadline=null;},withFeedback:(b,l,f)=>f()};
vm.runInNewContext(fs.readFileSync(path.join(base,'benchmarks.js'),'utf8'),context);
const tick=()=>new Promise(r=>setImmediate(r));
const click=target=>({target,currentTarget:target,preventDefault(){}});

async function testWorkloadSections(){
  const {JSDOM}=require('jsdom');
  const dom=new JSDOM(html,{url:'http://test/#benchmarks',runScripts:'outside-only'});
  const w=dom.window, doc=w.document, el=id=>doc.getElementById(id);
  const buttons=[...doc.querySelectorAll('[data-first-run]')];
  function checkOpen(app){
    for(const button of buttons){
      const panel=el(button.getAttribute('aria-controls'));
      assert.equal(panel.hidden,button.dataset.firstRun!==app);
      assert.equal(button.getAttribute('aria-expanded'),String(!panel.hidden));
      assert.equal(panel.getAttribute('aria-labelledby'),button.id);
    }
    assert.equal(el('bench-history').closest('[aria-labelledby^="bench-show-"]'),null);
  }
  try{
    w.$=s=>doc.querySelector(s);w.token='test';w.esc=esc;
    el('app').hidden=false;el('benchmarks').hidden=false;
    w.api=async url=>{
      if(url.endsWith('/runs')) return {items:[]};
      if(url.endsWith('/catalog')) return {live:true,image:digest,workers:[{
        name:'worker',pool:'example',shape:'example',network:'standard',eligible:true,reasons:[]
      }]};
      throw Error('Unexpected request from workload navigation: '+url);
    };
    for(const script of ['inference','benchmarks'])w.eval(fs.readFileSync(path.join(base,script+'.js'),'utf8'));
    checkOpen(null);
    buttons[0].click();checkOpen('inference'); // Also works before the pool catalog is ready.
    await w.benchEnter();
    const choose=(id,value)=>{el(id).value=value;el(id).dispatchEvent(new w.Event('change',{bubbles:true}));};
    assert.equal(el('infer-goal').value,'');
    assert.equal(el('infer-pool-step').hidden,true);
    choose('infer-goal','replicas');
    assert.equal(el('infer-local').hidden,true);
    choose('infer-pool',el('infer-pool').options[1].value);
    el('infer-nodes').querySelector('input').click();
    assert.equal(el('infer-nodes').querySelector(':checked').value,'worker');
    el('infer-threads').value='12';
    buttons[0].click();checkOpen(null);
    buttons[1].click();checkOpen('cavity');
    assert.equal(el('bench-form').closest('section').id,'bench-panel-cavity');
    assert.equal(el('bench-image-panel').contains(el('bench-image-form')),true);
    assert.equal(el('bench-image-state').textContent,'Saved');
    assert.equal(el('bench-worker-options').contains(el('bench-include-controllers')),true);
    assert.equal(el('bench-advanced').contains(el('bench-app')),true);
    for(const id of ['bench-image-panel','bench-worker-options','bench-advanced','bench-history-panel','bench-compare-panel','bench-import-panel']){
      assert.equal(el(id).open,false,id+' starts collapsed');
    }
    el('bench-history-panel').querySelector('summary').click();
    await w.benchEnter();
    assert.equal(el('bench-history-panel').open,true);
    assert.equal(el('bench-history-count').textContent,'0 runs');
    choose('bench-goal','transport');
    assert.equal(el('bench-pool').disabled,true);
    assert.match(el('bench-pool-help').textContent,/RDMA-ready/);
    choose('bench-goal','local');
    choose('bench-pool',el('bench-pool').options[1].value);
    el('bench-nodes').querySelector('input').click();
    el('bench-steps').value='275';
    buttons[2].click();checkOpen('copper');
    assert.equal(el('bench-form').closest('section').id,'bench-panel-copper');
    assert.equal(el('bench-partition-field').hidden,true);
    assert.equal(el('bench-goal').value,'');
    choose('bench-goal','local');choose('bench-pool',el('bench-pool').options[1].value);
    const sim=el('bench-app');
    sim.value='cavity';sim.dispatchEvent(new w.Event('change'));checkOpen('cavity');
    assert.equal(doc.activeElement,sim);
    assert.equal(el('bench-nodes').querySelector(':checked').value,'worker');
    sim.value='both';sim.dispatchEvent(new w.Event('change'));
    buttons[1].click();checkOpen(null);buttons[1].click();checkOpen('cavity');
    assert.equal(sim.value,'both');assert.equal(el('bench-steps').value,'275');
    buttons[0].click();checkOpen('inference');assert.equal(el('infer-threads').value,'12');
    assert.ok(el('bench-panel-inference').contains(el('pc-panel')));
    w.benchReset();checkOpen(null);
  }finally{dom.window.close();}
}
(async()=>{
  await testWorkloadSections();
  await w.benchEnter();
  n('goal').value='transport';n('goal').change();
  n('pool').value=JSON.stringify(['rdma','','','']);n('pool').onchange();
  assert.ok(!calls.some(([url])=>url.endsWith('/controller-placement')));
  await n('placement-check').onclick();
  assert.match(n('placement-result').innerHTML,/ops-1 \(operations, Ready\)/);
  assert.match(n('placement-result').innerHTML,/Not installed/);
  assert.ok(!n('nodes').innerHTML.includes('ops-1'));
  assert.match(n('nodes').innerHTML,/A claim is in use/);
  assert.equal(n('preview').disabled,true);assert.equal(n('image-requirement').hidden,false);
  assert.match(n('image-requirement-text').textContent,/No science image is saved/);
  n('pair').onclick();
  assert.match(n('selection').textContent,/worker-a → worker-c/);
  assert.equal(n('image-requirement').hidden,false,'image guidance must survive worker selection');
  n('form').onsubmit(click(n('form')));await tick();
  assert.ok(!calls.some(([url])=>url.endsWith('/preview')));
  n('go-image').onclick();assert.equal(n('image-panel').open,true);assert.equal(focus,'bench-image');
  n('image').value=digest;n('image').oninput();
  assert.match(n('image-requirement-text').textContent,/unsaved/);assert.equal(n('preview').disabled,true);
  saveResponder=()=>{throw Error('Could not save the image');};
  n('image-form').onsubmit(click(n('image-form')));await tick();
  assert.equal(n('preview').disabled,true);assert.equal(n('image-status').textContent,'Could not save the image');
  let acknowledge;saveResponder=body=>new Promise(r=>{acknowledge=()=>{catalog.image=body.image;r(body);};});
  n('image-form').onsubmit(click(n('image-form')));await tick();
  assert.equal(n('preview').disabled,true);assert.match(n('image-requirement-text').textContent,/Saving/);
  acknowledge();await tick();
  assert.equal(n('preview').disabled,false);assert.equal(n('image-requirement').hidden,true);
  assert.equal(n('image-panel').open,false);assert.equal(n('image-state').textContent,'Saved');
  assert.equal(focus,'bench-preview');assert.match(n('selection').textContent,/worker-a → worker-c/);
  Object.entries({goal:'strong',app:'cavity',ranks:'2',steps:'100',repeats:'1',port:'1',binding:'none',partition:'stripes',interface:'eth0'}).forEach(([k,v])=>n(k).value=v);
  // Two workers, one count: valid for transport; scaling needs a baseline too.
  const submit=async()=>{n('form').onsubmit(click(n('form')));await tick();};
  n('sizes').value='2';await submit();
  assert.match(n('review-status').textContent,/worker counts.*1, 2/i);
  assert.equal(inView,'bench-review-status');
  assert.ok(!calls.some(([url])=>url.endsWith('/preview')));
  n('goal').value='transport';
  previewResponder=()=>{throw Error('Register a science image by digest first.');};
  await submit();
  assert.equal(n('review-status').textContent,'Register a science image by digest first.');
  assert.deepEqual(calls.at(-1)[1].sizes,[2]);
  assert.equal(n('review').hidden,true);
  previewResponder=(_,signal)=>new Promise((resolve,reject)=>signal.addEventListener('abort',()=>reject(Error('aborted'))));
  n('form').onsubmit(click(n('form')));await tick();
  previewDeadline();await tick();
  assert.match(n('review-status').textContent,/two minutes.*UI tunnel/);
  // Changing the form while the server is checking must not reveal the old plan.
  let finish; previewResponder=()=>new Promise(r=>{finish=r;});
  n('form').onsubmit(click(n('form')));await tick();
  assert.match(n('review-status').textContent,/Checking/);
  n('sizes').value='1, 2';n('form').input();
  finish({total:2,review:'b'.repeat(64)});await tick();
  assert.equal(n('review').hidden,true);
  assert.doesNotMatch(n('review-status').textContent,/Checking/);
  assert.match(n('review-status').textContent,/review again/i);
  previewResponder=previewResult;
  n('goal').value='strong';n('sizes').value='';
  n('form').onsubmit(click(n('form')));await tick();
  assert.equal(focus,'bench-review');assert.equal(inView,focus);
  assert.match(n('review').innerHTML,/Review experiment/);
  assert.ok(n('review').innerHTML.includes(digest));
  assert.deepEqual(calls.at(-1)[1].sizes,[1,2]);
  assert.ok(!calls.some(([url,body])=>url.endsWith('/runs')&&body));
  startError='Type the exact environment name.';
  n('review').onclick({target:{id:'bench-start'}});await tick();
  assert.equal(n('start-error').textContent,startError);
  assert.equal(inView,'bench-start-error');startError='';
  n('confirm').value='community-test';
  n('review').onclick({target:{id:'bench-start'}});await tick();
  assert.equal(calls.at(-1)[1].review,'f'.repeat(64));
  detail={id:rid,apps:['cavity'],created:0,state:'Running',form:{repeats:5},total:10,rows:[],measurements:{},groups:[
    {app:'cavity',mode:'strong',nodes:2,transport:'rdma',samples:1,median:2,minimum:2,maximum:2,tcp_ratio:2,worker_seconds:4},
    {app:'cavity',mode:'strong',nodes:2,transport:'tcp',samples:1,median:4,minimum:4,maximum:4,worker_seconds:8}]};
  location.hash='#benchmarks/'+rid;await w.benchEnter();
  assert.match(n('result').innerHTML,/Partial results/);
  assert.doesNotMatch(n('result').innerHTML,/RDMA vs TCP at 2 workers:<\/strong>/);
  detail={...detail,state:'Imported',imported:true,total:null};await w.benchEnter();
  assert.match(n('result').innerHTML,/2\.00×/);
  assert.doesNotMatch(n('result').innerHTML,/id="bench-stop"|id="bench-again"/);
  n('browse').onclick(click(n('browse')));await tick();assert.equal(n('folder-path').textContent,'/srv/results');
  n('folder-preview').onclick(click(n('folder-preview')));await tick();assert.match(n('folder-review').textContent,/2 trials/);
  n('folder-import').onclick(click(n('folder-import')));await tick();
  assert.deepEqual(calls.at(-1)[1],{directory:'',sha256:'d'.repeat(64)});
  const controller={namespace:'mpi-operator',deployment:'mpi-operator',pod:'mpi-operator-example-pod'};
  catalog.workers.push({name:'worker-d',eligible:false,eligible_with_controllers:true,controllers:[controller],
                        reasons:['Hosts controller mpi-operator/mpi-operator.']});
  location.hash='#benchmarks';await w.benchEnter();
  n('all-workers').onclick();assert.equal(n('selection').textContent,'Selected order: worker-a → worker-c');
  assert.match(n('nodes').innerHTML,/value="worker-d" disabled/);
  n('include-controllers').checked=true;n('include-controllers').onchange();
  n('pair').onclick();assert.equal(n('selection').textContent,'Selected order: worker-a → worker-c');
  n('all-workers').onclick();assert.equal(n('selection').textContent,'Selected order: worker-a → worker-c → worker-d');
  assert.match(n('nodes').innerHTML,/value="worker-b" disabled/);
  previewResponder=()=>({total:10,review:'d'.repeat(64),config:{image:digest,include_batch_controllers:true,workers:[{name:'worker-d',controllers:[controller]}]}});
  await submit();assert.equal(calls.at(-1)[1].include_batch_controllers,true);
  assert.match(n('review').innerHTML,/worker-d: mpi-operator\/mpi-operator/);
  n('include-controllers').checked=false;n('include-controllers').onchange();
  assert.equal(n('review').hidden,true);assert.equal(n('selection').textContent,'Selected order: worker-a → worker-c');
  n('include-controllers').checked=true;n('include-controllers').onchange();n('all-workers').onclick();await submit();
  n('review').onclick({target:{id:'bench-start'}});await tick();
  assert.equal(calls.at(-1)[1].form.include_batch_controllers,true);
  assert.equal(n('include-controllers').checked,false);
  catalog.workers.push({name:'arm-worker',shape:'BM.Standard.A4.Ax.48',arch:'arm64',zone:'AD1',pool:'arm-pool',network:'standard',eligible:true,cpu_eligible:true,cpu_reasons:[],reasons:[]});
  location.hash='#benchmarks';await w.benchEnter();n('goal').value='local';n('goal').change();n('pool').value=JSON.stringify(['arm-pool','BM.Standard.A4.Ax.48','arm64','AD1']);n('pool').onchange();
  assert.match(n('pool-help').textContent,/Standard networking/);assert.doesNotMatch(n('nodes').innerHTML,/worker-a/);
  assert.match(n('nodes').innerHTML,/arm-worker/);assert.equal(n('paths').disabled,true);n('all-workers').onclick();assert.match(n('selection').textContent,/arm-worker$/);
  for(const app of ['cavity','copper']){
    firstButtons.find(b=>b.dataset.firstRun===app).click();
    if(app==='copper'){
      assert.equal(n('goal').value,'');
      n('goal').value='local';n('goal').change();
      n('pool').value=JSON.stringify(['arm-pool','BM.Standard.A4.Ax.48','arm64','AD1']);n('pool').onchange();
      n('nodes').change({target:{value:'arm-worker',checked:true}});
    }
    assert.equal(n('app').value,app);assert.equal(n('goal').value,'local');
    assert.equal(n('selection').textContent,'Selected order: arm-worker');
  }
  n('steps').value='250';
  const copperButton=firstButtons.find(b=>b.dataset.firstRun==='copper');
  copperButton.click();
  assert.ok(firstButtons.every(b=>b.getAttribute('aria-expanded')==='false'));
  assert.equal(n('panel-copper').hidden,true);
  copperButton.click();
  assert.equal(n('steps').value,'250');
  assert.equal(n('panel-copper').hidden,false);
  assert.equal(n('panel-cavity').hidden,true);
  assert.equal(n('science-settings').parentElement,n('panel-copper'));
  console.log('Benchmark page: image prerequisite, strict and shared worker selection, review, queue, and result display passed.');
})().catch(e=>{console.error(e);process.exitCode=1;});
