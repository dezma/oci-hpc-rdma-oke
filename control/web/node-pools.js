'use strict';
(() => {
  window.renderNodePools = (env, capacity) => {
    const region=env.region||'', id=capacity?.stack_id || env.owning_stack_ocid || env.capacity_stack_ocid || '';
    const url=new URL('https://cloud.oracle.com/resourcemanager/stacks');
    if (/^ocid1\.ormstack\.[a-z0-9.-]+$/i.test(id)) url.pathname+='/'+encodeURIComponent(id);
    if (/^[a-z0-9-]+$/.test(region)) url.searchParams.set('region',region);
    const link=document.getElementById('fleet-pool-stack'), container=document.getElementById('fleet-pool-summary');
    link.href=url.href;
    const groups=new Map();
    for (const [network, workers] of [['RDMA',env.nodes||[]],['Non-RDMA',env.standard_workers||[]]]) {
      for (const w of workers) {
        if (network==='RDMA' && w.mode!=='dranet') continue;
        const name=w.pool || (network==='RDMA'?'rdma':'standard');
        const group=groups.get(name)||{network,shapes:new Set(),ready:0,count:0};
        group.shapes.add(w.shape||'Unknown');group.count++;if(w.ready)group.ready++;groups.set(name,group);
      }
    }
    if (!groups.size) {
      container.textContent='No workload workers have registered yet. The stack outputs also list pools at zero workers.';
      return;
    }
    const table=document.createElement('table');
    const header=table.createTHead().insertRow();
    for(const col of ['Pool','Worker shape','Network','Kubernetes Ready / registered']) {
      const th=document.createElement('th');th.scope='col';th.textContent=col;header.append(th);
    }
    const body=table.createTBody();
    for (const [name,g] of [...groups.entries()].sort(([a],[b])=>a.localeCompare(b))) {
      const row=body.insertRow();
      for (const v of [name,[...g.shapes].sort().join(', '),g.network,g.ready+' / '+g.count]) row.insertCell().textContent=v;
    }
    const caption=table.createCaption();
    caption.textContent='Pools with registered workers. For pools at zero workers, see the stack outputs.';
    container.replaceChildren(table);
  };
})();
