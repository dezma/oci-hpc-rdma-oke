'use strict';
(() => {
  const el=id=>document.getElementById('xp-'+id);
  let workers=[],plan=null,revision=0;
  const experiments={'direct-onednn':'Intel direct oneDNN · Q8_0','ampere-pytorch':'Ampere PyTorch AIO off/on · FP32'};
  function supports(w,kind){
    if(w.network!=='standard'||!w.cpu_eligible)return false;
    return kind==='ampere-pytorch'?w.paired_backend==='ampere':w.paired_backend==='mkl'&&w.shape==='BM.Standard4.Ax.120';
  }
  function reset(){
    revision++;plan=null;el('review').hidden=true;el('confirm').value='';el('message').textContent='';
  }
  function choices(){
    const aio=el('kind').value==='ampere-pytorch', before=el('worker').value;
    const candidates=workers.filter(w=>supports(w,el('kind').value));
    el('worker').replaceChildren(...candidates.map(w=>new Option(w.pool+' · '+w.name,w.name)));
    if(candidates.some(w=>w.name===before))el('worker').value=before;
    el('intel').hidden=aio;el('runtime').required=!aio;el('memory-wrap').hidden=!aio;
    el('preview').disabled=!candidates.length;
  }
  let inventory='';
  window.clearVendorExperimentReview=reset;
  window.vendorExperimentReset=()=>{const option=document.querySelector('#infer-goal [value=extras]');option.hidden=option.disabled=true;inventory='';workers=[];el('form').reset();el('kind').replaceChildren();document.getElementById('pc-experiments').hidden=true;reset();choices();};
  window.vendorExperimentCatalog=c=>{
    const next=JSON.stringify(c.workers.map(w=>[w.name,w.uid,w.boot_id,w.pool,w.shape,w.network,w.cpu_eligible,w.paired_backend]));
    if(next===inventory)return;
    inventory=next;workers=c.workers;
    const kinds=Object.keys(experiments).filter(k=>workers.some(w=>supports(w,k)));
    const previous=el('kind').value;
    el('kind').replaceChildren(...kinds.map(k=>new Option(experiments[k],k)));
    if(kinds.includes(previous))el('kind').value=previous;
    const goal=document.getElementById('infer-goal'),option=goal.querySelector('[value="extras"]');
    option.hidden=option.disabled=!kinds.length;
    if(!kinds.length&&goal.value==='extras')goal.value='';
    document.getElementById('pc-experiments').hidden=goal.value!=='extras'||!kinds.length;
    el('kind-field').hidden=kinds.length<2;el('kind-name').hidden=kinds.length!==1;
    el('kind-name').textContent=kinds.length===1?experiments[kinds[0]]:'';
    reset();choices();
  };
  el('form').oninput=reset;
  el('kind').onchange=()=>{reset();choices();};
  el('form').onsubmit=async event=>{
    event.preventDefault();reset();
    const form={experiment:el('kind').value,node:el('worker').value}, attempt=revision;
    if(form.experiment==='ampere-pytorch')form.memory_gib=Number(el('memory').value);
    else{
      form.runtime_image=el('runtime').value.trim();
      if(el('pvc').value.trim())form.shared_pvc=el('pvc').value.trim();
      else form.model_image=el('model').value.trim();
    }
    try{
      const result=await api('/api/v1/benchmarks/runtime-experiments/preview',{method:'POST',body:JSON.stringify(form)});
      if(revision!==attempt)return;
      plan={form,review:result.review};
      el('settings').textContent=[result.config.shape,form.node,'16 cores, 415 prompt / 128 output tokens, 3 paired repeats',result.config.image,
        form.shared_pvc?'Claim '+form.shared_pvc:form.model_image||'Native PyTorch checkpoint','Type '+env.environment_name+' to start'].join(' · ');
      el('review').hidden=false;
    }catch(e){el('message').textContent=e.message;}
  };
  el('start').onclick=async()=>{
    if(!plan)return;
    el('start').disabled=true;
    try{
      const r=await api('/api/v1/benchmarks/runtime-experiments/runs',{method:'POST',body:JSON.stringify({...plan,confirmation:el('confirm').value})});
      reset();location.hash='benchmarks/'+r.id;
    }catch(e){el('message').textContent=e.message;}
    finally{el('start').disabled=false;}
  };
  window.vendorExperimentResults=(d,controls)=>{
    const aio=d.config.experiment==='ampere-pytorch';
    const title=aio?'Ampere PyTorch · FP32 · AIO off/on':'Intel direct oneDNN · Q8_0 · matched prefill control';
    const rows=Object.entries(d.groups).map(([k,g])=>'<tr><td>'+esc(k)+'</td>'+['prefill_tps','decode_tps','ttft_ms','output_tps'].map(m=>'<td>'+Number(g[m]).toFixed(2)+'</td>').join('')+'</tr>');
    const proof=d.qualification?.gate?.[0];
    const evidence=proof?(aio?'AIO events · prefill '+(proof.prefill_events||[]).join(', ')+' · decode '+(proof.decode_events||[]).join(', '):'Measured oneDNN prefill · '+(proof.implementation||'dispatch confirmed')):'Awaiting dispatch evidence';
    return '<h2>'+title+'</h2><p>'+esc(d.state)+' · '+esc(d.config.pool)+' · '+d.rows.length+'/6 timed samples</p><p>'+esc(d.error||d.progress?.stage||'')+'</p>'+controls+'<p>'+esc(evidence)+'</p>'+
      (rows.length?'<table><thead><tr><th>Runtime</th><th>Prefill (tok/s)</th><th>Decode (tok/s)</th><th>First token (ms)</th><th>End-to-end (tok/s)</th></tr></thead><tbody>'+rows.join('')+'</tbody></table><button class="secondary download" data-name="runtime-experiment.csv" data-url="/api/v1/benchmarks/runs/'+esc(d.id)+'/export/csv">Download CSV</button>':'');
  };
})();
