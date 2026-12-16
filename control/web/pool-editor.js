'use strict';
(() => {
  const $=id=>document.getElementById(id), rows=$('rows');
  const clear=()=>{$('review').hidden=true;$('output').value='';$('notice').textContent='';};
  const cpuShape=/^(?:BM\.[A-Za-z0-9.]+|VM\.(?:Standard|Optimized)[A-Za-z0-9.]+)$/;
  const flex=(type,shape)=>type==='Non-RDMA' && shape.startsWith('VM.') && shape.endsWith('.Flex');
  function add(name='',pool={}){
    const f=document.createElement('fieldset');f.className='card';
    const title=document.createElement('legend');title.textContent='Additional workload pool';f.append(title);
    const grid=document.createElement('div');grid.className='form-grid';f.append(grid);
    function field(key,label,value,kind='text'){
      const l=document.createElement('label'), e=document.createElement(kind==='select'?'select':'input');
      if(kind==='select'){for(const n of ['Non-RDMA','RDMA'])e.add(new Option(n,n));}else e.type=kind;
      e.name=key;e.value=value;e.required=true;l.append(label,e);grid.append(l);return e;
    }
    const id=field('key','Pool name (stable identifier)',name);id.pattern='[a-z]([a-z0-9\\-]{0,30}[a-z0-9])?';id.placeholder='inference-a';
    const type=field('type','Network',pool.type||'Non-RDMA','select'),shape=field('shape','OCI shape',pool.shape||'');shape.placeholder='Copy the CPU shape from the OCI shape list';
    const ocpus=field('ocpus','OCPUs per Flex VM',pool.ocpus??'','number');
    const ram=field('memory_in_gbs','Memory per Flex VM (GB)',pool.memory_in_gbs??'','number');
    for(const input of [ocpus,ram]){input.min='1';input.step='1';}
    const count=field('workers','Workers',pool.workers??1,'number');count.min='0';count.max='64';count.step='1';
    const ad=field('ad','Availability domain (blank uses stack AD)',pool.ad||'');ad.required=false;
    const img=field('image_ocid','Pinned HPC worker image OCID',pool.image_ocid||'');img.pattern='ocid1\\.image\\.[A-Za-z0-9.\\-]+';
    const imageHelp=document.createElement('p');f.append(imageHelp);
    const choose=()=>{const rdma=type.value==='RDMA';img.disabled=!rdma;img.required=rdma;img.parentElement.hidden=!rdma;
      shape.pattern=rdma?'BM\\.[A-Za-z0-9.]+':cpuShape.source;
      const sized=flex(type.value,shape.value.trim());
      for(const input of [ocpus,ram]){input.required=sized;input.disabled=!sized;input.parentElement.hidden=!sized;}
      imageHelp.textContent=rdma?'Uses a dedicated Compute Cluster and your HPC image.':'Resource Manager will select and pin a compatible x86-64 or Arm64 OKE worker image.';};
    type.onchange=choose;shape.oninput=choose;choose();
    const remove=document.createElement('button');remove.type='button';remove.className='secondary';remove.textContent='Remove from draft';remove.onclick=()=>{f.remove();clear();};f.append(remove);rows.append(f);clear();
  }
  $('add').onclick=()=>{if(rows.children.length>=15){$('notice').textContent='A stack accepts up to 15 additional pools.';return;}add();rows.lastElementChild.querySelector('input').focus();};
  $('editor').oninput=clear;
  const reserved=new Set(['primary','rdma','standard','operations']);
  function valid(k,p){return /^[a-z](?:[a-z0-9-]{0,30}[a-z0-9])?$/.test(k)&&!reserved.has(k)&&p&&typeof p==='object'&&!Array.isArray(p)&&
    Object.keys(p).every(x=>['type','shape','workers','ad','image_ocid','ocpus','memory_in_gbs'].includes(x))&&['RDMA','Non-RDMA'].includes(p.type)&&
    typeof p.shape==='string'&&cpuShape.test(p.shape)&&!p.shape.toUpperCase().includes('GPU')&&!p.shape.endsWith('.Micro')&&(p.type!=='RDMA'||p.shape.startsWith('BM.'))&&
    (flex(p.type,p.shape)?[p.ocpus,p.memory_in_gbs].every(x=>Number.isSafeInteger(x)&&x>=1):!('ocpus' in p)&&!('memory_in_gbs' in p))&&
    Number.isInteger(p.workers)&&p.workers>=0&&p.workers<=64&&(!('ad' in p)||typeof p.ad==='string'&&/^[A-Za-z0-9:-]*$/.test(p.ad))&&
    (p.type==='RDMA'?/^ocid1\.image\.[A-Za-z0-9.-]+$/.test(p.image_ocid):!('image_ocid' in p));}
  $('load').onclick=()=>{try{const d=JSON.parse($('existing').value);if(!d||typeof d!=='object'||Array.isArray(d)||Object.keys(d).length>15||Object.entries(d).some(([k,p])=>!valid(k,p)))throw Error('Check the saved pool JSON. No draft changes were made.');
      rows.replaceChildren();clear();for(const [k,p] of Object.entries(d))add(k,p);$('notice').textContent='Loaded '+Object.keys(d).length+' pools.';
    }catch(e){$('notice').textContent=e.message;}};
  $('editor').onsubmit=e=>{e.preventDefault();clear();const out=Object.create(null), review=[];
    for(const f of rows.children){
      const val=k=>f.querySelector('[name="'+k+'"]').value.trim(),k=val('key');
      const p={type:val('type'),shape:val('shape'),workers:Number(val('workers'))};if(val('ad'))p.ad=val('ad');if(p.type==='RDMA')p.image_ocid=val('image_ocid');
      if(flex(p.type,p.shape)){p.ocpus=Number(val('ocpus'));p.memory_in_gbs=Number(val('memory_in_gbs'));}
      if(Object.hasOwn(out,k)||!valid(k,p)){$('notice').textContent='Check the pool name and settings. Names must be unique; primary, standard, rdma and operations are reserved.';return;}
      out[k]=p;review.push(k+' · '+p.type+' · '+p.shape+(p.ocpus?' · '+p.ocpus+' OCPUs / '+p.memory_in_gbs+' GB per worker':'')+' · '+p.workers+' workers');
    }
    $('summary').replaceChildren(...review.map(x=>{const p=document.createElement('p');p.textContent=x;return p;}));$('output').value=JSON.stringify(out,null,2);$('review').hidden=false;
    $('notice').textContent=review.length?'Ready for a Resource Manager plan.':'No additional pools. Applying this to a stack with existing additional pools will remove them.';
  };
  $('copy').onclick=async()=>{try{await navigator.clipboard.writeText($('output').value);$('notice').textContent='Copied.';}catch{$('output').focus();$('output').select();$('notice').textContent='Press Ctrl+C or Command+C to copy.';}};
  $('download').onclick=()=>{const url=URL.createObjectURL(new Blob([$('output').value+'\n'],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='additional-pools.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
  add();
})();
