'use strict';
(() => {
  const el=id=>document.getElementById('sp-'+id);
  const base='/api/v1/benchmarks';
  const imagePattern=/^[a-z0-9.-]+(?::\d+)?\/[a-z0-9._/-]+@sha256:[a-f0-9]{64}$/;
  const images=new Map(), selected=new Set();
  let catalog=null, app='', goal='', choices=[], reviewed=null, epoch=0;

  function invalidate(){
    ++epoch;
    reviewed=null;
    el('review').hidden=true;
    el('review').replaceChildren();
    el('message').textContent='';
  }
  const count=()=>goal==='local'?1:Number(el('count').value);
  function cohorts(workers, key){
    const groups=new Map();
    for(const worker of workers){
      const value=key(worker);
      if(!groups.has(value))groups.set(value,[]);
      groups.get(value).push(worker);
    }
    return Array.from(groups.values());
  }
  function chooseGroup(workers){
    const n=count(), wantRDMA=workers[0].network==='rdma' && goal!=='local' && (goal==='transport'||el('rdma').checked);
    const cohort=w=>[w.shape,w.arch,w.zone,w.network].join('|');
    const sorted=workers.slice().sort((a,b)=>a.name.localeCompare(b.name));
    const cpu=cohorts(sorted.filter(w=>w.cpu_eligible),cohort);
    const fabric=cohorts(sorted.filter(w=>w.eligible && w.device),w=>cohort(w)+'|'+w.device);
    const rdma=wantRDMA && fabric.find(g=>g.length>=n);
    const group=rdma || (goal!=='transport' && cpu.find(g=>g.length>=n));
    const w=group?group[0]:workers[0];
    const eligible=Boolean(group && catalog.live && Number.isInteger(n) && n>=1 && n<=16);
    let reason='';
    if(!eligible){
      const available=goal==='transport'?fabric:cpu;
      const max=Math.max(0,...available.map(g=>g.length));
      reason=goal==='transport'&&w.network!=='rdma'?'Requires an RDMA pool.':
        'Needs '+n+' compatible idle worker(s); '+max+' available together.';
    }
    return {pool:w.pool,arch:w.arch,shape:w.shape,eligible,reason,nodes:eligible?group.slice(0,n).map(x=>x.name):[],
      paths:rdma?'auto':'tcp',label:goal==='local'?'Local':goal==='transport'?'TCP + RDMA':rdma?'Local, TCP + RDMA':'Local + TCP'};
  }
  function activeChoices(){return choices.filter(c=>c.eligible&&selected.has(c.pool));}
  function render(){
    invalidate();
    if(!catalog)return;
    el('count-field').hidden=goal==='local';
    el('count').disabled=goal==='local';
    el('rdma-field').hidden=['local','transport'].includes(goal);
    el('partition-field').hidden=app!=='cavity';
    choices=cohorts(catalog.workers,w=>w.pool).map(chooseGroup);
    for(const name of selected)if(!choices.some(c=>c.eligible && c.pool===name))selected.delete(name);
    el('pools').innerHTML=choices.map((c,i)=>`<label class="bench-worker"><input type="checkbox" data-index="${i}" ${c.eligible?'':'disabled'} ${selected.has(c.pool)?'checked':''}><span>${esc(c.pool)} · ${esc(c.shape)}</span><small>${esc(c.eligible?c.label+' · '+c.nodes.join(', '):c.reason)}</small></label>`).join('') || '<p>No workload pools have registered.</p>';
    const arches=[...new Set(activeChoices().map(c=>c.arch))];
    el('images').innerHTML=arches.map(arch=>`<div><label>Science image · ${esc(arch)}<input data-arch="${esc(arch)}" value="${esc(images.get(arch)||'')}" placeholder="registry/repository@sha256:…" required></label>${catalog.image?`<button type="button" class="secondary" data-saved="${esc(arch)}">Use saved science image</button>`:''}</div>`).join('');
    el('preview').disabled=activeChoices().length<2 || !catalog.live;
  }
  function form(){
    const pools=activeChoices().map(c=>{
      const image=images.get(c.arch)||'';
      if(!imagePattern.test(image))throw Error('Enter the full science image digest for '+c.arch+'.');
      return {nodes:c.nodes,image,paths:c.paths};
    });
    if(pools.length<2)throw Error('Select at least two eligible pools.');
    return {app,goal,workers_per_pool:count(),pools,ranks:+el('ranks').value,steps:+el('steps').value,
      repeats:+el('repeats').value,partition:app==='cavity'?el('partition').value:'stripes',
      binding:el('binding').value,port:+el('port').value,tcp_interface:el('interface').value,
      shared_pvc:el('pvc').value.trim()||null};
  }
  const post=(url,body)=>api(base+url,{method:'POST',body:JSON.stringify(body)});
  el('pools').onchange=e=>{
    const row=choices[Number(e.target.dataset.index)];
    if(!row || !row.eligible)return;
    if(e.target.checked)selected.add(row.pool);else selected.delete(row.pool);
    render();
  };
  el('all').onclick=()=>{for(const c of choices)if(c.eligible)selected.add(c.pool);render();};
  el('images').oninput=e=>{if(e.target.dataset.arch)images.set(e.target.dataset.arch,e.target.value.trim());};
  el('images').onclick=e=>{const arch=e.target.dataset.saved;if(arch){images.set(arch,catalog.image);render();}};
  el('count').oninput=render;
  el('rdma').onchange=render;
  el('form').addEventListener('input',e=>{if(!el('review').contains(e.target))invalidate();});
  el('form').addEventListener('change',e=>{if(!el('review').contains(e.target))invalidate();});
  el('form').onsubmit=e=>{
    e.preventDefault();
    invalidate();
    const pending=epoch;
    void withFeedback(el('preview'),'Checking pools…',async()=>{
      const request=form(), plan=await post('/science-pools/preview',request);
      if(epoch!==pending)return;
      const lines=plan.config.pools.map(p=>{
        const c=p.config;
        const paths=c.sizes.map(n=>n+' worker'+(n===1?'':'s')+' · '+window.scienceCaseSize(request.app,request.goal,n)+' · '+(n===1?'local':c.standard_only?'TCP':'TCP + RDMA')).join(' / ');
        return `<tr><td>${esc(c.pool)}</td><td>${esc(c.nodes.join(', '))}</td><td>${esc(paths)}</td><td>${p.total}</td></tr>`;
      }).join('');
      reviewed={form:request,review:plan.review};
      el('review').innerHTML=`<h3>Review comparison</h3><p>${plan.total} trials · ${request.ranks} MPI ranks per worker · ${request.steps} steps · ${request.repeats} repeat(s)</p><table><thead><tr><th>Pool</th><th>Workers</th><th>Case size and path</th><th>Trials</th></tr></thead><tbody>${lines}</tbody></table><label>Type ${esc(env.environment_name)} to start<input id="sp-confirm"></label><button type="button" id="sp-start">Start pool comparison</button>`;
      el('review').hidden=false;
    }).catch(err=>{if(epoch===pending)el('message').textContent=err.message;});
  };
  el('review').onclick=e=>{
    if(e.target.id!=='sp-start'||!reviewed)return;
    const request={...reviewed,confirmation:el('confirm').value};
    void withFeedback(e.target,'Starting…',async()=>{
      const run=await post('/science-pools/runs',request);
      invalidate();
      location.hash='benchmarks/'+run.id;
    }).catch(err=>{el('message').textContent=err.message;});
  };
  function results(data,controls){
    const path=base+'/runs/'+data.id;
    const med=g=>Number(g.median).toFixed(3);
    const rows=data.groups.map(g=>`<tr><td>${esc(g.pool)}</td><td>${g.nodes}</td><td>${window.scienceCaseSize(g.app,g.mode,g.nodes)}</td><td>${esc(g.transport)}</td><td>${med(g)}</td><td>${g.samples}/${g.expected}</td></tr>`).join('');
    const trials=data.rows.map(r=>`<tr><td>${esc(r.pool)}</td><td>${esc(r.diagnostics.split(':')[1])}</td><td>${window.scienceCaseSize(r.app,r.mode,r.nodes)}</td><td>${esc(r.status)}</td><td>${r.status==='passed'?Number(r.seconds).toFixed(3):'—'}</td><td><button class="secondary" data-bench-trial="${esc(r.diagnostics)}">Inspect</button></td></tr>`).join('');
    const trialDetails=trials?`<details data-section="science-pool-trials"><summary>Individual trials and diagnostics</summary><div class="bench-scroll"><table><thead><tr><th>Pool</th><th>Trial</th><th>Total case size</th><th>Status</th><th>Seconds</th><th>Details</th></tr></thead><tbody>${trials}</tbody></table></div></details><pre id="bench-log" hidden></pre>`:'';
    const progress=data.progress?.stage||'';
    const errors=data.pools.filter(p=>p.error).map(p=>`<p class="error">${esc(p.pool)} · ${esc(p.error)}</p>`).join('');
    const retry=['Partial','Failed','Cancelled','Interrupted'].includes(data.state)?'<label>Confirm environment<input id="bench-again-name"></label><button id="bench-again" class="secondary">Retry unfinished pools</button>':'';
    const actions=data.rows.length?`<button class="secondary download" data-url="${path}/export/csv" data-name="science-pools.csv">Download combined CSV</button>`:'';
    return `<h2>${data.apps[0]==='cavity'?'OpenFOAM':'LAMMPS'} · pool comparison${data.config.goal==='weak'?' · weak scaling': ''}</h2><p>${esc(data.state)} · ${data.pools.reduce((n,p)=>n+p.passed,0)} of ${data.total} trials passed</p>${controls}${retry}${data.error?'<p class="error">'+esc(data.error)+'</p>':''}${['Running','Queued','Stopping after trial'].includes(data.state)?'<p>'+esc(progress)+'</p>':''}${errors}${rows?'<table><thead><tr><th>Pool</th><th>Workers</th><th>Total case size</th><th>Path</th><th>Median solver time (s)</th><th>Passing repeats</th></tr></thead><tbody>'+rows+'</tbody></table>':''}${actions}${trialDetails}<details data-section="science-pool-settings"><summary>Settings and worker identities</summary><pre>${esc(JSON.stringify(data.config,null,2))}</pre></details>`;
  }
  window.sciencePools={
    setup(data,workload,test){
      if(app!==workload || goal!==test)selected.clear();
      app=workload;goal=test;catalog=data;
      el('form').hidden=!data;
      if(data)render();else invalidate();
    },
    reset(){selected.clear();images.clear();catalog=null;el('form').reset();el('form').hidden=true;invalidate();},
    invalidate, results
  };
})();
