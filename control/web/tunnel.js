'use strict';
(() => {
  const el=id=>document.getElementById('tunnel-'+id);
  const hour=3600_000, day=24*hour;
  let key='', timing=null, tick=null, offset=0, target=null, notice='', pending=null;
  function takeLink(){
    if(!location.hash.startsWith('#tunnel?')) return;
    const fragment=location.hash.slice(8);
    pending=fragment.length<=4096?Object.fromEntries(new URLSearchParams(fragment)):{};
    // A session link is a one-time handoff. Keep the timing out of subsequent navigation.
    history.replaceState(null,'',location.pathname+location.search+'#overview');
  }
  function now(){return Date.now()+offset;}
  function parse(data){
    if(!data||data.type!=='PORT_FORWARDING'||Number(data.port)!==8000)
      throw Error('Use a port-forwarding session for the UI on target port 8000.');
    if(data.state!=='ACTIVE')throw Error('The selected OCI session must be Active.');
    if(target&&data.target&&data.target!==target)throw Error('This session targets a different operator IP.');
    if(typeof data.created!=='string'||!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(data.created))
      throw Error('The OCI creation time must include a time zone.');
    const start=Date.parse(data.created.replace(/(\.\d{3})\d+/,'$1')), seconds=Number(data.ttl);
    if(!Number.isFinite(start)||start>now()+60_000||!Number.isInteger(seconds)||seconds<=0||seconds>86400)
      throw Error('Check the session creation time and duration in OCI.');
    return {end:start+seconds*1000,source:'oci'};
  }
  function persist(record){
    timing=record;
    try{if(record)sessionStorage.setItem(key,JSON.stringify(record));else sessionStorage.removeItem(key);}catch{}
    paint();
  }
  function restore(){
    try{
      const r=JSON.parse(sessionStorage.getItem(key));
      return r&&['oci','manual'].includes(r.source)&&Number.isFinite(r.end)&&r.end>0&&r.end<=now()+day+60_000?r:null;
    }catch{return null;}
  }
  function duration(sec){
    return [Math.floor(sec/3600),Math.floor(sec/60)%60,sec%60].map(v=>String(v).padStart(2,'0')).join(':');
  }
  function paint(){
    const active=Boolean(timing), sec=active?Math.max(0,Math.ceil((timing.end-now())/1000)):null;
    const level=!active?'unknown':sec===0?'elapsed':sec<=600?'soon':'tracking';
    el('clock').textContent=active?duration(sec):'Set timer';
    el('open').dataset.level=level;
    el('forget').hidden=!active;
    el('open').setAttribute('aria-label',active?'UI tunnel estimated time remaining: '+duration(sec):'Set UI tunnel timer');
    const summary=active?(timing.source==='oci'?'OCI creation time + session TTL':'Manually entered expiry')+' · '+new Date(timing.end).toLocaleString():'No forwarding session is tracked in this tab.';
    el('summary').textContent=summary;
    el('open').title=summary;
    const msg=level==='elapsed'?'The expected UI tunnel lifetime has elapsed. If access stops, start a new forwarding session. Operator jobs continue.':
      level==='soon'?'The UI tunnel is expected to expire within 10 minutes. Operator jobs continue if you disconnect.':'';
    if(msg!==notice){el('warning').textContent=msg;el('warning').hidden=!msg;notice=msg;}
  }
  function enter(session,env,received){
    clearInterval(tick);
    offset=Number.isFinite(session.server_time)?session.server_time*1000-received:0;
    target=session.ui_target||null;
    key='oke-hpc:tunnel:'+JSON.stringify([env.region,env.cluster_id||env.environment_name,target]);
    timing=restore();
    if(pending!==null){
      const supplied=pending;pending=null;
      try{persist(parse(supplied));el('error').textContent='';}
      catch(e){persist(null);el('error').textContent=e.message;el('dialog').showModal();}
    }
    paint();tick=setInterval(paint,1000);
  }
  function exit(){
    clearInterval(tick);key='';timing=null;notice='';el('warning').textContent='';el('warning').hidden=true;
    el('data').value='';el('end').value='';el('error').textContent='';
    if(el('dialog').open)el('dialog').close();
  }
  el('open').onclick=()=>{el('error').textContent='';paint();el('dialog').showModal();};
  el('close').onclick=()=>el('dialog').close();
  el('forget').onclick=()=>{persist(null);el('error').textContent='';el('dialog').close();};
  el('copy').onclick=async()=>{try{await navigator.clipboard.writeText(el('command').textContent);el('error').textContent='Command copied.';}
    catch{el('error').textContent='Select the command above and copy it.';}};
  function setFrom(id,read){
    el(id).onsubmit=e=>{e.preventDefault();try{
      const record=read();persist(record);el('data').value='';el('end').value='';el('error').textContent='';el('dialog').close();
    }catch(err){el('error').textContent=err instanceof SyntaxError?'Paste the JSON returned by the OCI timing command.':err.message;}};
  }
  setFrom('oci-form',()=>parse(JSON.parse(el('data').value)));
  setFrom('manual-form',()=>{
    const end=new Date(el('end').value).getTime();
    if(!Number.isFinite(end)||end<=now()||end>now()+day)throw Error('Enter a future local expiry within the next 24 hours.');
    return {end,source:'manual'};
  });
  window.tunnelEnter=enter;window.tunnelExit=exit;
  takeLink();
  window.addEventListener('hashchange',()=>{takeLink();if(key&&pending!==null){
    const supplied=pending;pending=null;
    try{persist(parse(supplied));el('error').textContent='';}
    catch(e){persist(null);el('error').textContent=e.message;if(!el('dialog').open)el('dialog').showModal();}
  }});
  document.addEventListener('visibilitychange',()=>{if(key&&!document.hidden)paint();});
})();
