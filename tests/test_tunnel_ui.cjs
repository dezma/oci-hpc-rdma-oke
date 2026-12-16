// A tab owns its chosen session; refreshing or losing the connection must not restart its clock.
const fs=require('node:fs'), vm=require('node:vm'), assert=require('node:assert/strict');
const js=fs.readFileSync(require('node:path').join(__dirname,'../control/web/tunnel.js'),'utf8');
const start=Date.parse('2026-01-01T12:00:00Z'), time={clock:start}, env={cluster_id:'test-cluster',region:'test'};
const packet={created:'2026-01-01T14:00:00.000000+02:00',ttl:3600,type:'PORT_FORWARDING',port:8000,state:'ACTIVE',target:'192.0.2.1'};
class Clock extends Date {static now(){return time.clock;}}
const store=new Map();
function tab(hash,storage=store,delta=0){
  const ns={}, dom={}, w={addEventListener(type,fn){dom['window-'+type]=fn;}};
  const sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  const location={hash,pathname:'/',search:''};const history={replaceState(a,b,u){location.hash=u.slice(u.indexOf('#'));}};
  function elem(id){return ns[id] ||= {textContent:'',value:'',hidden:true,dataset:{},setAttribute(){},showModal(){this.open=true;},close(){this.open=false;}};}
  const document={getElementById:id=>elem(id.replace('tunnel-','')),addEventListener:(k,fn)=>dom[k]=fn};
  let pulse;
  vm.runInNewContext(js,{Date:Clock,JSON,URLSearchParams,document,location,history,window:w,sessionStorage,setInterval(fn){pulse=fn;return 1;},clearInterval(){pulse=null;}});
  w.tunnelEnter({server_time:(time.clock+delta)/1000,ui_target:'192.0.2.1'},env,time.clock);
  return {e:elem,w,location,pulse:()=>pulse(),submit:(id)=>elem(id).onsubmit({preventDefault(){}})};
}
time.clock=start+30*60_000;
let t=tab('#benchmarks');
assert.equal(t.e('clock').textContent,'Set timer');
t=tab('#tunnel?'+new URLSearchParams(packet));
assert.equal(t.e('clock').textContent,'00:30:00');
assert.equal(t.location.hash,'#overview');
assert.equal(store.size,1);
assert.deepEqual(Object.keys(JSON.parse([...store.values()][0])).sort(),['end','source']);
time.clock+=21*60_000;
t.pulse(); assert.equal(t.e('clock').textContent,'00:09:00');assert.equal(t.e('warning').hidden,false);
t=tab('#benchmarks');assert.equal(t.e('clock').textContent,'00:09:00');
assert.equal(tab('#benchmarks',new Map()).e('clock').textContent,'Set timer');
time.clock+=10*60_000; t.pulse();assert.equal(t.e('clock').textContent,'00:00:00');assert.match(t.e('warning').textContent,/elapsed/);
t.e('forget').onclick();assert.equal(store.size,0);assert.equal(t.e('clock').textContent,'Set timer');
for(const change of [{state:'DELETED'},{port:22},{type:'MANAGED_SSH'},{target:'192.0.2.77'},{created:'2026-01-01 12:00'},{ttl:-10}]){
  t=tab('#tunnel?'+new URLSearchParams({...packet,...change}));assert.equal(t.e('clock').textContent,'Set timer');assert.ok(t.e('error').textContent);assert.equal(store.size,0);
}
time.clock=start+30*60_000;
t=tab('#overview',store,120_000);
t.e('data').value=JSON.stringify(packet);t.submit('oci-form');
assert.equal(t.e('clock').textContent,'00:28:00');
const end=new Date(start+70*60_000);t.e('end').value=end.toISOString();t.submit('manual-form');
assert.match(t.e('summary').textContent,/Manually/);
assert.equal(t.e('clock').textContent,'00:38:00');
console.log('Tunnel timer: OCI handoff, elapsed time, warnings, refresh, tab isolation, invalid sessions and manual expiry passed.');
