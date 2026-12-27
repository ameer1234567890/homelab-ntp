// homelab-ntp dashboard script. index.html loads it at the end of <body>, so the markup it uses already exists when it runs.
const $=id=>document.getElementById(id);
const root=document.documentElement;
function setTheme(t){root.dataset.theme=t;localStorage.setItem('theme',t);$('theme').textContent=t==='dark'?'☀️':'🌙';draw()}
$('theme').onclick=()=>setTheme(root.dataset.theme==='dark'?'light':'dark');
$('theme').textContent=root.dataset.theme==='dark'?'☀️':'🌙';

const css=n=>getComputedStyle(root).getPropertyValue(n).trim();
// seconds -> human string with adaptive unit
// ---- sync status: green / amber / red from chrony's leap status and the offset; the limits come from SYNC_WARN_MS / SYNC_BAD_MS ----
const SYNC_DEFAULT={warn_ms:1,bad_ms:100};
function msText(ms){return ms>=1000?+(ms/1000).toPrecision(3)+' s':ms>=1?+ms.toPrecision(3)+' ms':+(ms*1000).toPrecision(3)+' µs'}
function syncState(t,th){
  th=th&&th.warn_ms>0&&th.bad_ms>th.warn_ms?th:SYNC_DEFAULT;const ms=Math.abs(t.offset)*1000;
  if(/not\s*sync/i.test(t.leap||''))return{level:'bad',label:'Not synchronised',why:'chrony reports no synchronisation, whatever the offset'};   // (a pending leap second is still synchronised)
  if(ms>=th.bad_ms)return{level:'bad',label:'Out of sync',why:`Offset ${msText(ms)} is over the ${msText(th.bad_ms)} limit`};
  if(ms>=th.warn_ms)return{level:'warn',label:'Slightly off',why:`Offset ${msText(ms)} is over the ${msText(th.warn_ms)} tolerance`};
  return{level:'ok',label:'Synchronised',why:''}}
function syncHelp(th){th=th&&th.warn_ms>0&&th.bad_ms>th.warn_ms?th:SYNC_DEFAULT;
  return `Synchronised: chrony is synchronised and the offset is under ${msText(th.warn_ms)}.\nSlightly off: the offset is ${msText(th.warn_ms)} or more.\nOut of sync: the offset is ${msText(th.bad_ms)} or more.\nNot synchronised: chrony reports no synchronisation, whatever the offset.\n(Limits: SYNC_WARN_MS and SYNC_BAD_MS.)`}
function dur(s){const a=Math.abs(s);if(a<1e-6)return[(s*1e9).toFixed(0),'ns'];if(a<1e-3)return[(s*1e6).toFixed(2),'µs'];if(a<1)return[(s*1e3).toFixed(3),'ms'];return[s.toFixed(3),'s']}
const dstr=s=>dur(s).join(' ');
const num=n=>Number(n||0).toLocaleString();
let editing=null,status=null,connErr=null,stale=false,srvSkew=null;   // srvSkew: server clock minus browser clock, seconds, measured on every status fetch
// The server's time. Timestamps in the status (updated, error_since) are the server's, so ages must be measured against the server's
// clock: a browser clock that is off would otherwise make fresh data look stale (or stale data look fresh). Before the first response
// there is no measurement yet and the browser's clock is all there is.
function srvNow(){return Date.now()/1000+(srvSkew||0)}
const GN={0:['GPS','#3b82f6'],1:['SBAS','#a855f7'],2:['Galileo','#10b981'],3:['BeiDou','#f59e0b'],4:['IMES','#64748b'],5:['QZSS','#ec4899'],6:['GLONASS','#ef4444'],7:['NavIC','#14b8a6']};
const gcol=g=>(GN[g]||[0,'#94a3b8'])[1];
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function row(k,v){return `<span>${k}</span><span>${v}</span>`}
const span=s=>s<90?Math.round(s)+'s':s<5400?Math.round(s/60)+'m':Math.round(s/3600)+'h';
function ago(s){return span(s)+' ago'}
const SRC_TAG={'*':['selected','sel'],'+':['combined','cmb'],'-':['excluded',''],'?':['unreachable','bad'],'x':['falseticker','bad'],'~':['too variable','bad']};

function render(d){
  const c=d.chrony||{},t=c.tracking,g=d.gps||{};
  $('demo').hidden=!d.demo;
  renderAlerts(d.alerts);
  status=d;applyStatus();syncEvents(d);renderVersion(d.version);
  {const h=d.history||{},n=$('histNote');   // where history is kept, only mentioned when it will not survive
   if(h.persist===false&&!d.demo){n.hidden=false;n.className='cmsg';n.textContent='History is kept in memory only (HISTORY_PERSIST=0): it is lost when the app restarts.'}
   else if(h.persist&&h.durable===false){n.hidden=false;n.className='cmsg bad';n.textContent='⚠ History and request counts are saved inside the container and will be lost if the container is recreated. Mount a volume at '+(h.dir||'/var/lib/chrony')+' (see README).'}
   else n.hidden=true}
  const w=(c.warnings||[]);$('warn').hidden=!w.length;$('warn').textContent=w.length?'⚠ '+w.slice(0,3).join(' · ')+(w.length>3?` (+${w.length-3} more)`:''):'';
  if(!t){$('health').textContent=d.error?'No data':'Waiting…';$('healthSub').textContent=d.error?'See the error above':'Waiting for the first sample';return}
  const upd=Math.round(srvNow()-d.updated);
  const st=syncState(t,d.sync_thresholds);
  $('health').innerHTML=stale?`<span style="color:var(--mute)">Stale data</span>`:`<span style="color:var(--${st.level})">${st.label}</span>`;
  $('health').title=syncHelp(d.sync_thresholds);
  $('healthSub').textContent=stale?`Last good update ${ago(upd)} · not current`:st.why?`${st.why} · RMS ${dstr(t.rms)}`:`Updated every ${t.interval.toFixed(0)}s · RMS ${dstr(t.rms)}`;
  $('leap').textContent=t.leap||'';
  $('trk').innerHTML=row('Reference',esc(t.ref_display||t.refid))+row('Last offset',dstr(t.last_offset))+row('Root delay',dstr(t.root_delay))+row('Root dispersion',dstr(t.root_disp));
  const [ov,ou]=dur(t.offset);$('offset').innerHTML=`${t.offset>=0?'+':''}${ov}<small>${ou}</small>`;
  $('freq').innerHTML=`${t.freq_ppm.toFixed(3)}<small>ppm</small>`;$('skew').textContent=`skew ${t.skew.toFixed(3)} ppm`;
  $('stratum').textContent=t.stratum;$('ref').textContent='ref: '+(t.ref_display||t.refid);
  renderServed(d,c.server||{});

  // GPS (GPS_ENABLED=0: the panels are hidden and nothing below touches them)
  const gpsOff=d.gps_enabled===false||!!g.disabled;
  $('gpsCard').hidden=$('skyCard').hidden=gpsOff;
  if(!gpsOff){
  const modes=['no data','no fix','2D fix','3D fix'];
  const gstale=!!g.connected&&(g.age>15||!!g.error);
  renderSky(g,gstale);
  if(!g.connected){$('fix').textContent='offline';$('gps').innerHTML=`<div class="empty">${esc(g.error||'no gpsd data')}</div>`+receiverRow(g.receiver);$('sats').innerHTML='';$('gnsshint').textContent=''}
  else{
    $('fix').innerHTML=gstale?`<span class="tag bad">stale</span>`:`<span class="tag ${g.mode>=2?'sel':'bad'}">${modes[g.mode]||'?'}</span>`;
    const p=(v,d=1,u='')=>v==null?'–':v.toFixed(d)+u;
    $('gps').innerHTML=(gstale?row('gpsd',`<span style="color:var(--warn)">${esc(g.error||'no updates for '+span(g.age))}</span>`):'')+row('Satellites',`${g.used} used / ${g.seen} seen`)+row('Position',g.lat==null?'–':`${g.lat.toFixed(5)}, ${g.lon.toFixed(5)}`)+
      row('Altitude',p(g.alt,1,' m'))+row('HDOP / PDOP',`${p(g.hdop,2)} / ${p(g.pdop,2)}`)+row('Est. time error',g.ept==null?'–':dstr(g.ept))+row('GPS time',g.time?g.time.replace('T',' ').replace(/\..*|Z/,'')+' UTC':'–')+receiverRow(g.receiver);
    $('gnsshint').textContent=gstale?'':gnssHint(g);
    const by={};g.sats.forEach(x=>{const k=x.gnss==null?-1:x.gnss;(by[k]=by[k]||{n:x.gnss_name||'Unknown',u:0,t:0}).t++;by[k].u+=x.used?1:0});
    $('cons').innerHTML=Object.entries(by).sort((a,b)=>b[1].t-a[1].t).map(([k,v])=>`<span><i style="background:${gcol(+k)}"></i>${v.n} <b>${v.u}/${v.t}</b></span>`).join('');
    $('sats').innerHTML=[...g.sats].sort((a,b)=>(a.gnss??99)-(b.gnss??99)||b.snr-a.snr).slice(0,28).map(x=>`<div style="height:${Math.max(4,Math.min(100,x.snr*2))}%;background:${gcol(x.gnss)};opacity:${x.used?1:.35}" title="${x.gnss_name} ${x.prn} · ${x.snr} dB-Hz · ${x.used?'used in fix':'not used'}"><i>${x.prn}</i></div>`).join('');
  }
  }
  // sources
  const srcHtml=(c.sources||[]).map(x=>{const never=/^0+$/.test(x.reach);let [n,k]=SRC_TAG[x.state]||[x.state,''],tip='';
    if(x.state==='?'){const none=/^0+$/.test(x.reach);
      if(none){n='no response';k='bad';tip='No replies received (reach 0): check DNS, firewall and outbound UDP 123'}
      else{n='pending';k='';tip='Replies are arriving, but chrony needs at least 3 good samples, or recent ones failed its quality tests'}}
    return `<tr><td><span class="tag ${k}" title="${tip}">${n}</span></td><td><span class="srcname"${srcTip(x)?` title="${esc(srcTip(x))}"`:''}>${esc(x.display||x.name)}</span>${x.mode==='#'?' <span class="tag">local</span>':''} <button class="edit" data-k="${esc(x.key||x.name)}" data-c="${x.kind==='custom'?esc(x.display):''}" data-n="${esc(x.ip||x.host||x.name)}" title="Rename this source" aria-label="Rename ${esc(x.display||x.name)}">✏️</button></td><td>${x.stratum}</td><td>${x.reach}</td><td>${x.lastrx==null?'–':x.lastrx+'s'}</td><td>${never?'–':dstr(x.offset)}</td><td>${never||x.error==null?'–':dstr(x.error)}</td>${statCells(x.stats)}</tr>`}).join('')||'<tr><td colspan=10 class="empty">No sources</td></tr>';
  if(editing===null)$('src').innerHTML=srcHtml;
  const a=c.activity||{};
  $('act').innerHTML=a.online==null?'':`${a.online} online · ${a.offline} offline`+(a.burst_online+a.burst_offline>0?` · ${a.burst_online+a.burst_offline} bursting`:'')
    +` · <span class="${a.unresolved?'unres':''}" title="Sources whose hostname DNS has not resolved yet. Chrony keeps retrying; if this stays above 0, check DNS from the container.">${a.unresolved} unresolved</span>`;
}

// What gpsd says it is talking to; hover for the full chip/firmware strings
function receiverRow(r){
  if(!r||!(r.driver||r.subtype||r.gpsd))return'';
  const full=[r.driver&&'Driver: '+r.driver,r.subtype&&'Chip/firmware: '+r.subtype,r.subtype1&&r.subtype1,r.path&&'Device: '+r.path+(r.bps?' @ '+r.bps+' bps':''),r.gpsd&&'gpsd '+r.gpsd].filter(Boolean).join('\n');
  const hw=(r.subtype||'').match(/HW\s*([0-9A-Za-z]+)/);          // the hardware code is what identifies the chip generation
  let t=[r.driver,hw?'HW '+hw[1]:r.subtype].filter(Boolean).join(' · ');if(t.length>34)t=t.slice(0,33)+'…';
  return row('Receiver',`<span title="${esc(full)}" style="border-bottom:1px dotted var(--mute);cursor:help">${esc(t||'gpsd '+r.gpsd)}</span>`);
}
// If only GPS-family satellites show up, say so: the receiver may be GPS-only, or have GLONASS/BeiDou/Galileo switched off
function gnssHint(g){
  const seen=g.sats||[];if(seen.length<4)return'';
  const fam=[0,1,5];if(!seen.every(x=>fam.includes(x.gnss)))return'';
  const names=[...new Set(seen.map(x=>x.gnss_name))].join(' and ');
  return `Only ${names} satellites are being reported. GLONASS, BeiDou and Galileo are in orbit too, but your receiver may be set to GPS only or may not support them. See “I only see GPS satellites” in the README.`;
}
function renderSky(g,dim){
  const sats=(g&&g.connected&&g.sats)||[],pos=sats.filter(x=>x.el!=null&&x.az!=null);
  $('skyn').textContent=sats.length?`${pos.length} plotted · ${sats.filter(x=>x.used).length} used in fix`:'';
  $('plot').classList.toggle('dim',!!dim);
  if(!sats.length){$('plot').innerHTML='<div class="empty" style="text-align:center;padding:60px 0">No satellite data</div>';$('skycap').textContent='';
    $('sat').innerHTML='<tr><td colspan=6 class="empty">No satellite data</td></tr>';return}
  const R=170,cx=200,cy=200,rr=el=>R*(90-Math.max(0,Math.min(90,el)))/90;
  let v=`<svg viewBox="0 0 400 400" role="img" aria-label="Sky plot of ${pos.length} satellites by azimuth and elevation, north at top">`;
  [0,30,60].forEach(el=>{const r=rr(el);v+=`<circle cx="${cx}" cy="${cy}" r="${r}" fill="${el?'none':'var(--chip)'}" stroke="var(--line)" stroke-width="1.3"/>`;
    if(el)v+=`<text x="${cx+4}" y="${cy-r+11}" font-size="10" fill="var(--mute)">${el}°</text>`});
  const d=R*.7071;
  v+=`<path d="M${cx-R} ${cy}H${cx+R}M${cx} ${cy-R}V${cy+R}M${cx-d} ${cy-d}L${cx+d} ${cy+d}M${cx-d} ${cy+d}L${cx+d} ${cy-d}" stroke="var(--line)" stroke-width="1" stroke-dasharray="3 4" fill="none"/>`;
  v+=`<circle cx="${cx}" cy="${cy}" r="2" fill="var(--mute)"/>`;
  [['N',0,-1],['E',1,0],['S',0,1],['W',-1,0]].forEach(([t,dx,dy])=>v+=`<text x="${cx+dx*(R+18)}" y="${cy+dy*(R+18)+4}" text-anchor="middle" font-size="13" font-weight="600" fill="var(--mute)">${t}</text>`);
  [...pos].sort((a,b)=>a.used-b.used).forEach(x=>{       // unused first so used ones draw on top
    const r=rr(x.el),a=x.az*Math.PI/180,X=cx+r*Math.sin(a),Y=cy-r*Math.cos(a),c=gcol(x.gnss),m=4+Math.min(x.snr||0,50)/12.5;
    v+=`<g><title>${esc(x.gnss_name||'Unknown')} ${x.prn} · elev ${Math.round(x.el)}° · azim ${Math.round(x.az)}° · ${x.snr||0} dB-Hz · ${x.used?'used in fix':'not used'}</title>
      <circle cx="${X.toFixed(1)}" cy="${Y.toFixed(1)}" r="${m.toFixed(1)}" fill="${c}" fill-opacity="${x.used?.9:.2}" stroke="${c}" stroke-width="1.6"/>
      <text x="${(X+m+3).toFixed(1)}" y="${(Y+3.5).toFixed(1)}" font-size="10" fill="var(--ink)" opacity="${x.used?1:.65}">${x.prn}</text></g>`});
  $('plot').innerHTML=v+'</svg>';
  $('skycap').textContent='Filled = used in fix · outline = seen only · size = signal strength'+(sats.length>pos.length?` · ${sats.length-pos.length} without position`:'');
  $('sat').innerHTML=[...sats].sort((a,b)=>(a.gnss??99)-(b.gnss??99)||a.prn-b.prn).map(x=>`<tr><td><span class="cdot" style="background:${gcol(x.gnss)}"></span>${esc(x.gnss_name||'Unknown')}</td><td>${x.prn}</td><td>${x.el==null?'–':Math.round(x.el)+'°'}</td><td>${x.az==null?'–':Math.round(x.az)+'°'}</td><td>${x.snr||'–'}</td><td>${x.used?'✓':''}</td></tr>`).join('');
}
// Tooltip for a source name: the IP address, and the hostname it was configured with
function srcTip(x){
  const l=[];
  if(x.ip&&x.kind!=='raw')l.push('IP address: '+x.ip);
  if(x.host&&x.ip&&x.host!==x.ip&&x.host!==x.display)l.push('Configured as: '+x.host);
  if(x.kind==='custom')l.push('Custom name');
  if(!x.ip&&x.mode==='#')l.push('Local reference clock');
  return l.join('\n');
}
// ---- changes may need a password (EDIT_PASSWORD): ask once per tab, remember it for the session ----
let editPw='';try{editPw=sessionStorage.getItem('editPw')||''}catch(e){}
function askPassword(bad){return new Promise(res=>{
  const dlg=$('pwDlg'),inp=$('pwIn'),msg=$('pwMsg');
  msg.textContent=bad||'Enter the password to make changes.';msg.className=bad?'bad':'';inp.value='';
  let out=null;const fin=v=>{out=v;if(dlg.open)dlg.close()};
  $('pwForm').onsubmit=e=>{e.preventDefault();fin(inp.value)};$('pwNo').onclick=()=>fin(null);
  dlg.oncancel=()=>{out=null};dlg.onclose=()=>res(out);
  dlg.showModal();inp.focus()})}
// POST JSON; returns {r,d} (response and parsed body), or null if the person cancelled the password prompt. Network errors throw.
async function post(url,body){
  let bad='',typed=false;                       // typed: the password in use was just entered by the person and has not been accepted yet
  for(;;){
    if(!editPw&&(status&&status.edit_locked||bad)){const pw=await askPassword(bad);if(pw===null)return null;editPw=pw;typed=true}
    const h={'Content-Type':'application/json'};if(editPw)h['X-Edit-Password']=encodeURIComponent(editPw);
    const r=await fetch(url,{method:'POST',headers:h,body:JSON.stringify(body)});
    const d=await r.json().catch(()=>({}));
    if(r.status===401){editPw='';try{sessionStorage.removeItem('editPw')}catch(e){}
      bad=d.error==='wrong password'?'Wrong password, try again.':'Password required.';continue}
    if(r.status===429&&typed)editPw='';             // locked out: don't keep (and later re-send) a password that was never accepted
    if(r.ok&&editPw){try{sessionStorage.setItem('editPw',editPw)}catch(e){}}
    return {r,d}}}
// ---- events: problems and recoveries (GET /api/events), reloaded only when the server's counter moves ----
let evRev=-1,evData=null,evBusy=false,evAll=false,evKey='';const evOpen=new Set();
function rel(s){s=Math.max(0,Math.round(s));return s<60?s+'s ago':s<3600?Math.floor(s/60)+'m ago':s<86400?Math.floor(s/3600)+'h '+Math.floor(s%3600/60)+'m ago':Math.floor(s/86400)+'d ago'}
function when(t){return new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'})}
// Times written inside event text are shown in the viewer's local time, like every other time on the page. The server writes them as ISO UTC
// (2026-12-12T09:12:08Z); events saved by older versions say "Since 09:12:08 UTC", which is placed on the event's own date (`ref`, in seconds).
const ISO_T=/\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\b/g,OLD_T=/\b(\d{2}):(\d{2}):(\d{2}) UTC\b/g;
function localTimes(text,ref){
  return String(text==null?'':text).replace(ISO_T,m=>{const t=Date.parse(m);return isNaN(t)?m:when(t/1000)})
    .replace(OLD_T,(m,h,mi,s)=>{if(!ref)return m;const r=new Date(ref*1000);let t=Date.UTC(r.getUTCFullYear(),r.getUTCMonth(),r.getUTCDate(),+h,+mi,+s);if(t>ref*1000+3600e3)t-=864e5;return when(t/1000)})}
async function loadEvents(){
  if(evBusy)return;evBusy=true;
  try{const r=await fetch('/api/events?limit=500',{cache:'no-store'});if(r.ok){const d=await r.json();evData=d;evRev=d.rev;evKey='';renderEvents();draw()}}catch(e){}finally{evBusy=false}}
function syncEvents(d){
  if(d.events_rev!==undefined&&d.events_rev!==evRev)loadEvents();else renderEvents();
  const n=d.problems||0;$('evn').innerHTML=n?`<span class="evbad">· ${n} active</span>`:'';}
function isProblem(e){return e.level==='error'||e.level==='warn'||!!e.flap}   // a row that flapped is a problem even while the source is up again
function renderEvents(){
  if(!evData)return;
  if($('evConf').hidden)$('evClr').hidden=!(evData.events||[]).length;
  const prob=$('evProb').checked,now=Date.now()/1000;
  const key=[evRev,prob,evAll,Math.floor(now/30),(evData.active||[]).length].join('|');if(key===evKey)return;evKey=key;   // don't rebuild (and collapse/deselect) on every poll
  const act=evData.active||[];
  $('evAct').innerHTML=act.length?`<div class="evact">${act.map(a=>`<div class="evh"><span class="dot" style="background:var(--bad)"></span><span class="tt">${esc(a.title)}</span><span class="tm">since ${esc(when(a.since))} · ${esc(rel(now-a.since))}</span><div class="evd">${esc(localTimes(a.detail,a.since))}</div></div>`).join('')}</div>`:'';
  const all=(evData.events||[]).filter(e=>!prob||isProblem(e)),shown=evAll?all:all.slice(0,30);
  $('evl').innerHTML=shown.map(e=>{const det=localTimes(e.detail,e.t),first=det.split('\n')[0];
    return `<li class="ev ${esc(e.level)}"><details data-id="${e.id}"${evOpen.has(e.id)?' open':''}><summary><span class="dot"></span><span class="tt">${esc(e.title)}</span><span class="tm" title="${esc(e.first&&e.first<e.t?when(e.first)+' → '+when(e.t):when(e.t))}">${esc(rel(now-e.t))}</span>${first?`<span class="sub">${esc(first)}</span>`:''}</summary>${det?`<pre>${esc(when(e.t)+'\n'+det)}</pre>`:''}</details></li>`}).join('');
  $('evEmpty').hidden=all.length>0;$('evEmpty').textContent=prob&&(evData.events||[]).length?'No problems recorded.':'Nothing has gone wrong yet.';
  $('evMore').hidden=all.length<=30;$('evInfo').textContent=`Showing ${shown.length} of ${all.length}`;$('evAll').textContent=evAll?'Show fewer':'Show all';}
let evMsgTimer;function evMsg(t,bad){const m=$('evMsg');m.textContent=t;m.className='cmsg'+(bad?' bad':'');clearTimeout(evMsgTimer);evMsgTimer=setTimeout(()=>{m.textContent=''},12000)}
$('evClr').onclick=()=>{                       // inline confirmation (no browser dialogs); the password, if one is set, is asked for by post()
  const n=((evData&&evData.events)||[]).length;$('evClr').hidden=true;$('evProbLbl').hidden=true;$('evConf').hidden=false;
  $('evConf').innerHTML=`<span>Delete ${n==1?'the 1 event':'all '+n+' events'}? <span class="cip">Active problems stay listed.</span></span><button class="danger">Clear log</button><button>Cancel</button>`;
  const [ok,cx]=$('evConf').querySelectorAll('button');cx.focus();
  const done=()=>{$('evConf').hidden=true;$('evConf').innerHTML='';$('evProbLbl').hidden=false;evKey='';renderEvents()};
  ok.onclick=async()=>{ok.disabled=true;
    try{const x=await post('/api/events/clear',{});
      if(x){if(x.r.ok){evOpen.clear();evMsg(`Cleared ${x.d.cleared} event${x.d.cleared==1?'':'s'}.`);await loadEvents()}else evMsg('Could not clear the log: '+(x.d.error||('HTTP '+x.r.status)),true)}}
    catch(e){evMsg('Could not clear the log: '+e,true)}
    done()};
  cx.onclick=done;$('evConf').onkeydown=e=>{if(e.key==='Escape')done()};
};
$('evProb').onchange=()=>{evKey='';renderEvents()};$('evAll').onclick=()=>{evAll=!evAll;evKey='';renderEvents()};
$('evl').addEventListener('toggle',e=>{const id=+e.target.dataset.id;if(!id)return;e.target.open?evOpen.add(id):evOpen.delete(id)},true);
// ---- NTP requests served: 1h / 24h / 7d / 30d / Forever, counted by the server and kept across restarts ----
const SV_SPAN={'1h':3600,'24h':86400,'7d':7*86400,'30d':30*86400},SV_NAME={'1h':'last hour','24h':'last 24 hours','7d':'last 7 days','30d':'last 30 days',forever:'all time'};
let svRange=(()=>{try{const r=localStorage.getItem('servedRange');return r in SV_NAME?r:'24h'}catch(e){return'24h'}})();
function renderServed(d,s){
  document.querySelectorAll('#svSel button').forEach(b=>b.setAttribute('aria-pressed',b.dataset.r===svRange));
  const sv=d.served,w=sv&&sv[svRange];
  if(!w){$('hits').textContent=num(s.ntp_hits);$('drops').textContent=`${num(s.ntp_drops)} dropped · ${num(s.nke_hits)} NTS-KE`;$('svNote').textContent='since the NTP service started';return}   // older server: chrony's own counters
  $('hits').textContent=num(w[0]);$('drops').textContent=`${num(w[1])} dropped · ${num(w[2])} NTS-KE`;
  const since=sv.since,now=Date.now()/1000,date=since?new Date(since*1000).toLocaleDateString([],{day:'numeric',month:'short',year:'numeric'}):'';
  $('svNote').textContent=svRange==='forever'?(since?'counted since '+date:''):(since&&since>now-SV_SPAN[svRange]+3600?'counted since '+date+' (not yet a full interval)':SV_NAME[svRange]);}
$('svSel').addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;svRange=b.dataset.r;try{localStorage.setItem('servedRange',svRange)}catch(e){}if(status)render(status)});
// ---- footer: version from the build (git tag), linked to its release / commit on GitHub when the build says where it came from ----
function renderVersion(v){
  const f=$('foot'),el=$('ver');if(!v||!v.version){f.hidden=true;return}
  const dev=v.version==='dev'||v.version.startsWith('dev-'),base=v.repo?`https://github.com/${v.repo}`:'';
  const href=!base?'':!dev?`${base}/releases/tag/${encodeURIComponent(v.version)}`:v.commit?`${base}/commit/${v.commit}`:'';
  const txt=v.version+(v.commit&&!v.version.includes(v.commit)?` (${v.commit})`:'');
  if(href){let a=el.firstChild;if(!a||a.tagName!=='A'){el.textContent='';a=document.createElement('a');a.target='_blank';a.rel='noopener noreferrer';el.appendChild(a)}
    if(a.textContent!==txt)a.textContent=txt;if(a.href!==href)a.href=href}
  else if(el.textContent!==txt||el.firstChild&&el.firstChild.tagName==='A')el.textContent=txt;
  f.hidden=false}
function startSrcEdit(key,cell,cur,label){
  editing='src:'+key;
  cell.innerHTML=`<div class="ned"><input maxlength="40" placeholder="Name for ${esc(label)}" value="${esc(cur)}" aria-label="Source name"><button>Save</button><button>Cancel</button></div>`;
  const i=cell.querySelector('input'),[sv,cx]=cell.querySelectorAll('button');i.focus();i.select();
  const done=()=>{editing=null;if(status)render(status)};
  const save=async()=>{
    try{const x=await post('/api/sources/name',{key,name:i.value});
      if(x&&!x.r.ok)alert('Could not save name: '+(x.d.error||x.r.status))}catch(e){alert('Could not save name: '+e)}
    editing=null;for(let n=0;busy&&n<40;n++)await new Promise(r=>setTimeout(r,50));await tick();if(status)render(status)};
  sv.onclick=save;cx.onclick=done;i.onkeydown=e=>{if(e.key==='Enter')save();if(e.key==='Escape')done()};
}
$('src').addEventListener('click',e=>{const b=e.target.closest('.edit');if(b)startSrcEdit(b.dataset.k,b.closest('td'),b.dataset.c,b.dataset.n)});

// chrony needs at least 3 samples before its frequency/std-dev estimates mean anything
function statCells(st){
  if(!st)return'<td>–</td><td>–</td><td>–</td>';
  const ok=st.np>=3;
  return `<td title="${ok?`skew ±${st.skew_ppm.toFixed(3)} ppm · over ${span(st.span)}`:'Not enough samples yet'}">${ok?(st.freq_ppm>=0?'+':'')+st.freq_ppm.toFixed(3)+' ppm':'–'}</td><td>${ok?dstr(st.std_dev):'–'}</td><td>${st.np}</td>`;
}
// Telegram alerts: header pill = status, click = send a test message
let alertFlashUntil=0,alertCfg=false;
function renderAlerts(al){
  const b=$('alertPill');if(!al){return}b.hidden=false;alertCfg=!!al.configured;
  if(Date.now()<alertFlashUntil)return;                      // showing the result of a test message
  b.disabled=!al.configured;
  if(!al.configured){b.className='pill';b.innerHTML='🔕<span class="pt"> alerts off</span>';b.title='Telegram alerts are off. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to enable them (see the README).';return}
  const act=al.active||[];b.className='pill'+(act.length?' alarm':'');
  b.innerHTML='🔔<span class="pt"> Telegram</span>'+(act.length?` · <b>${act.length}<span class="pt"> active</span></b>`:'')+(al.last_error?' <span style="color:var(--bad)">⚠<span class="pt"> send failing</span></span>':'');
  const lim=al.limits||{},rule=m=>m==='offset'&&lim.offset_ms?`offset beyond ±${msText(lim.offset_ms)}`:m==='sats'&&lim.min_sats?`satellites used below ${lim.min_sats}`:m==='spike'&&lim.spike_factor?`request rate above ${lim.spike_factor}× usual`:m==='restart'?'service restarts':m;
  b.title=['Telegram alerts on. Watching: '+(al.monitoring||[]).map(rule).join(', ')+'.',
    al.grace_left>0?`Startup grace: no alerts for another ${span(al.grace_left)}.`:'',
    ...act.map(a=>`ACTIVE since ${new Date(a.since*1000).toLocaleTimeString()}: ${a.title}. ${localTimes(a.detail,a.since)}`),
    al.last_error?'Last send error: '+al.last_error:'', al.queued?`${al.queued} message(s) waiting to be delivered.`:'',
    'Click to send a test message.'].filter(Boolean).join('\n');
}
$('alertPill').addEventListener('click',async()=>{
  if(!alertCfg)return;const b=$('alertPill');b.disabled=true;b.className='pill';b.textContent='Sending test…';alertFlashUntil=Date.now()+60000;
  let txt,ok=false;
  try{const x=await post('/api/alerts/test',{});
    if(!x){b.disabled=false;alertFlashUntil=0;tick();return}   // password prompt cancelled: nothing was sent
    const {r,d}=x;ok=r.ok&&d.ok;txt=ok?'✓ Test message sent':'✗ '+String(d.error||('HTTP '+r.status)).slice(0,90)}catch(e){txt='✗ '+e}
  b.textContent=txt;b.style.color=ok?'var(--ok)':'var(--bad)';
  alertFlashUntil=Date.now()+7000;setTimeout(()=>{b.style.color='';alertFlashUntil=0;b.disabled=false;tick()},7000);
});
const RANGES={'1h':10000,'6h':30000,'24h':60000};   // how often each range is re-fetched (ms)
let range=(()=>{try{const r=localStorage.getItem('range');return r in RANGES?r:'1h'}catch(e){return'1h'}})();
let H={points:[],interval:10,bucket:10,span:3600,now:0},hLoaded=false,hoverIdx=null,geom=null,hTimer=null;
const fmtUs=v=>{const a=Math.abs(v);return a>=1000?(v/1000).toFixed(2)+' ms':v.toFixed(a<10?2:1)+' µs'};
// Round axis ticks: multiples of 1, 2 or 5 times a power of ten, about `n` intervals across [lo,hi]; 0 is always one of them when in range.
function niceTicks(lo,hi,n=4){
  const raw=(hi-lo)/n||1,p=Math.pow(10,Math.floor(Math.log10(raw))),f=raw/p,step=(f<=1.5?1:f<=3?2:f<=7?5:10)*p,ticks=[];
  for(let k=Math.ceil(lo/step-1e-9);k<=Math.floor(hi/step+1e-9);k++)ticks.push(k*step);   // k*step, not repeated addition: no floating-point dust
  return{step,ticks}}
const tickUnit=m=>m>=1000?{d:1000,u:' ms'}:{d:1,u:' µs'};      // one unit for the whole axis, chosen by its largest value
function tickLabel(v,step,unit){const dec=Math.max(0,Math.min(6,-Math.floor(Math.log10(step/unit.d)+1e-9)));return(v===0?'0':(v/unit.d).toFixed(dec))+unit.u}   // only as many decimals as the step needs
// Symmetric log scale (per-source chart): linear within ±SYMLOG_C µs, so small offsets keep their resolution and 0 stays in the middle,
// logarithmic beyond, so one source far off the others does not flatten them.
const SYMLOG_C=10;
const symlog=v=>Math.sign(v)*Math.log10(1+Math.abs(v)/SYMLOG_C),symlogInv=y=>Math.sign(y)*SYMLOG_C*(Math.pow(10,Math.abs(y))-1);
function symlogLabel(v){const a=Math.abs(v),[d,u]=a>=1e6?[1e6,' s']:a>=1000?[1000,' ms']:[1,' µs'];return(v===0?'0':String(parseFloat((v/d).toPrecision(6))))+u}
// Ticks for a symlog axis over [lo,hi] µs. `Y` maps a value to a pixel. 0 first, then 1, 10, 100…, then the 5s, then the 2s (both signs); a tick is kept only if it is at least `gap` px from those already kept.
function symlogTicks(lo,hi,Y,gap=24){
  const cand=[0],mx=Math.max(Math.abs(lo),Math.abs(hi)),out=[];
  for(const m of [1,5,2])for(let a=m;a<=mx;a*=10)for(const v of [a,-a])if(v>=lo&&v<=hi)cand.push(v);
  cand.forEach(v=>{if(out.every(t=>Math.abs(Y(v)-Y(t))>=gap))out.push(v)});
  return out.map(v=>({v,label:symlogLabel(v)}))}
const tfmt=(t,o)=>new Date(t*1000).toLocaleString([],o);
function markRange(){document.querySelectorAll('#rangeSel button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.r===range)))}
let hBusy=null;
async function loadHistory(){
  const want=range;
  if(hBusy===want)return;hBusy=want;
  const get=async u=>{const r=await fetch(u+want,{cache:'no-store'});if(!r.ok)throw new Error(r.status);return r.json()};
  await Promise.all([   // the two are independent: one failing leaves the other chart as it was
    get('/api/history?range=').then(d=>{if(want===range){H=d;hLoaded=true}}).catch(()=>{}),
    get('/api/source-history?range=').then(d=>{if(want===range){SH=d;shLoaded=true}}).catch(()=>{})]);
  if(hBusy===want)hBusy=null;
  draw();
}
function scheduleHistory(){clearInterval(hTimer);hTimer=document.hidden?null:setInterval(loadHistory,RANGES[range])}
$('rangeSel').addEventListener('click',e=>{
  const b=e.target.closest('button');if(!b||b.dataset.r===range)return;
  range=b.dataset.r;try{localStorage.setItem('range',range)}catch(e){}
  markRange();hoverIdx=null;hoverEv=null;hLoaded=false;H={...H,points:[]};shLoaded=false;SH={...SH,series:[]};sHover=null;draw();loadHistory();
  scheduleHistory();
});

// ---- event markers on the chart: problems and recoveries that concern the clock (not Telegram or password events) ----
const CHART_KINDS=new Set(['sync','gps','falseticker','offset','sats','chrony','gpsd']),MK_COLOR={error:'--bad',warn:'--warn',ok:'--ok'};
let hoverEv=null,evMarks=(()=>{try{return localStorage.getItem('chartEvents')!=='0'}catch(e){return true}})();
$('evMk').checked=evMarks;
$('evMk').onchange=()=>{evMarks=$('evMk').checked;try{localStorage.setItem('chartEvents',evMarks?'1':'0')}catch(e){}hoverEv=null;cvEl.style.cursor='';drawOffset()};
const MARK_LEVEL={e:'error',w:'warn',o:'ok'};
function chartMarkEvents(list,x0,x1,kinds=CHART_KINDS){   // a flapping row stands for many events: each of its transitions gets its own marker
  const out=[];
  for(const e of list||[]){if(!kinds.has(e.kind))continue;
    if(e.marks&&e.marks.length)for(const m of e.marks)out.push({...e,t:m[0],level:MARK_LEVEL[m[1]]||e.level});
    else out.push(e)}
  return out.filter(e=>e.level in MK_COLOR&&e.t>=x0&&e.t<=x1).sort((a,b)=>a.t-b.t)}
function drawMark(x,px,bottom,level,hot){   // a vertical line with a small flag at the top
  x.globalAlpha=hot?1:.65;x.strokeStyle=x.fillStyle=css(MK_COLOR[level]);x.lineWidth=hot?2.4:1.3;x.setLineDash([]);
  x.beginPath();x.moveTo(px,9);x.lineTo(px,bottom);x.stroke();
  x.beginPath();x.moveTo(px-4.5,1.5);x.lineTo(px+4.5,1.5);x.lineTo(px,9);x.closePath();x.fill();x.globalAlpha=1}
function showMarkTip(tip,hits,px,w){
  const o={month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'};
  tip.innerHTML=hits.slice(0,4).map(e=>`<div class="ev1"><span class="mk ${esc(e.level)}"></span><b>${esc(e.title)}</b><div class="foot">${esc(tfmt(e.t,o))}${localTimes(e.detail,e.t).split('\n')[0]?' · '+esc(localTimes(e.detail,e.t).split('\n')[0].slice(0,110)):''}</div></div>`).join('')
    +(hits.length>4?`<div class="foot">+${hits.length-4} more here</div>`:'')+(hits[0].found?'':'<div class="foot">Click to see it in the Events panel</div>');
  tip.hidden=false;const tw=tip.offsetWidth;let left=px+14;if(left+tw>w-4)left=px-14-tw;
  tip.style.left=Math.max(4,left)+'px';tip.style.top='22px'}
function evAt(mx,g=geom){   // events whose marker is within 6 px of x, nearest first
  if(!g||!g.marks)return[];return g.marks.filter(m=>Math.abs(m.px-mx)<=6).sort((a,b)=>Math.abs(a.px-mx)-Math.abs(b.px-mx)).map(m=>m.e)}
function openEvent(e){   // jump to the event in the Events panel, expanded (clearing whatever hides it)
  if($('evProb').checked&&e.level==='ok')$('evProb').checked=false;
  const vis=((evData&&evData.events)||[]).filter(x=>!$('evProb').checked||isProblem(x));
  if(vis.findIndex(x=>x.id===e.id)>=30)evAll=true;
  evOpen.add(e.id);evKey='';renderEvents();
  const el=document.querySelector(`#evl details[data-id="${e.id}"]`);
  if(el)el.scrollIntoView({block:'center',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'});
}
function draw(){drawOffset();drawSrc();drawRate()}
function drawOffset(){
  const cv=$('chart'),dpr=devicePixelRatio||1,w=cv.clientWidth,h=cv.clientHeight;
  cv.width=w*dpr;cv.height=h*dpr;const x=cv.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,w,h);
  const pts=H.points||[];geom=null;x.font='11px system-ui';x.fillStyle=css('--mute');
  if(pts.length<2){x.textAlign='left';x.fillText(hLoaded?`Collecting samples… one point is stored every ${H.interval||10} s`:'Loading…',12,24);$('tip').hidden=true;return}
  const L=62,R=10,T=10,B=24,gap=2.5*Math.max(H.bucket||0,H.interval||10);
  const x1=H.now||pts[pts.length-1][0],x0=Math.max(x1-H.span,pts[0][0]);
  let lo=Math.min(0,...pts.map(p=>p[2])),hi=Math.max(0,...pts.map(p=>p[3]));const pad=(hi-lo||1)*.15;lo-=pad;hi+=pad;
  const X=t=>L+(w-L-R)*(t-x0)/((x1-x0)||1),Y=v=>T+(h-T-B)*(1-(v-lo)/(hi-lo));geom={L,R,T,B,x0,x1,X,w,h};
  x.strokeStyle=css('--line');x.lineWidth=1;x.textAlign='right';
  {const nt=niceTicks(lo,hi),u=tickUnit(Math.max(Math.abs(lo),Math.abs(hi)));nt.ticks.forEach(v=>{const y=Y(v);x.beginPath();x.moveTo(L,y);x.lineTo(w-R,y);x.stroke();x.fillText(tickLabel(v,nt.step,u),L-6,y+4)})}
  // time axis: ticks on round local-time steps
  const step=[60,120,300,600,900,1800,3600,7200,10800,21600,43200].find(v=>(x1-x0)/v<=6)||43200,tzo=new Date(x0*1000).getTimezoneOffset()*60;
  x.textAlign='center';
  for(let t=Math.ceil((x0-tzo)/step)*step+tzo;t<=x1;t+=step){const px=X(t);if(px<L+18||px>w-R-18)continue;
    x.beginPath();x.moveTo(px,T);x.lineTo(px,h-B);x.stroke();x.fillText(tfmt(t,{hour:'2-digit',minute:'2-digit'}),px,h-6)}
  x.setLineDash([4,4]);x.strokeStyle=css('--mute');x.beginPath();x.moveTo(L,Y(0));x.lineTo(w-R,Y(0));x.stroke();x.setLineDash([]);
  geom.marks=[];
  if(evMarks)chartMarkEvents(evData&&evData.events,x0,x1).forEach(e=>{
    const px=X(e.t),hot=!!hoverEv&&hoverEv.includes(e);geom.marks.push({e,px});
    drawMark(x,px,h-B,e.level,hot)});
  // split at gaps so missing data is shown as missing, not interpolated
  const segs=[];let cur=[];pts.forEach((p,i)=>{if(i&&p[0]-pts[i-1][0]>gap){segs.push(cur);cur=[]}cur.push(p)});segs.push(cur);
  const acc=css('--acc');
  segs.forEach(sg=>{
    if(sg.length<2){x.fillStyle=acc;x.beginPath();x.arc(X(sg[0][0]),Y(sg[0][1]),2.5,0,7);x.fill();return}
    x.beginPath();sg.forEach((p,i)=>i?x.lineTo(X(p[0]),Y(p[3])):x.moveTo(X(p[0]),Y(p[3])));
    for(let i=sg.length-1;i>=0;i--)x.lineTo(X(sg[i][0]),Y(sg[i][2]));x.closePath();x.fillStyle=acc+'33';x.fill();      // min–max band
    x.beginPath();sg.forEach((p,i)=>i?x.lineTo(X(p[0]),Y(p[1])):x.moveTo(X(p[0]),Y(p[1])));
    x.strokeStyle=acc;x.lineWidth=1.8;x.lineJoin='round';x.stroke();
  });
  if(hoverIdx!=null&&hoverIdx<pts.length){const p=pts[hoverIdx],px=X(p[0]);
    x.strokeStyle=css('--mute');x.lineWidth=1;x.setLineDash([3,3]);x.beginPath();x.moveTo(px,T);x.lineTo(px,h-B);x.stroke();x.setLineDash([]);
    x.beginPath();x.arc(px,Y(p[1]),4.5,0,7);x.fillStyle=css('--card');x.fill();x.strokeStyle=acc;x.lineWidth=2;x.stroke()}
  showTip();
}
function showTip(){
  const tip=$('tip'),pts=H.points||[];
  if(hoverEv&&hoverEv.length&&geom){
    showMarkTip(tip,hoverEv,geom.X(hoverEv[0].t),geom.w);return}
  if(hoverIdx==null||!geom||hoverIdx>=pts.length){tip.hidden=true;return}
  const p=pts[hoverIdx],px=geom.X(p[0]),band=p[3]-p[2]>.005,bk=H.bucket||0;
  const o={month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'};if(bk<60)o.second='2-digit';
  tip.innerHTML=`<div class="tt">${tfmt(p[0],o)}</div><div class="tr"><span>Offset</span><b>${fmtUs(p[1])}</b></div>`
    +(band?`<div class="tr"><span>Min / max</span><b>${fmtUs(p[2])} / ${fmtUs(p[3])}</b></div>`:'')
    +`<div class="tr"><span>Frequency</span><b>${p[4].toFixed(3)} ppm</b></div>`
    +(bk>(H.interval||10)?`<div class="foot">average of ${bk>=60?Math.round(bk/60)+' min':bk+' s'}</div>`:'');
  tip.hidden=false;const tw=tip.offsetWidth;let left=px+14;if(left+tw>geom.w-4)left=px-14-tw;
  tip.style.left=Math.max(4,left)+'px';tip.style.top='10px';
}
const cvEl=$('chart');
cvEl.addEventListener('pointermove',e=>{
  const pts=H.points||[];if(!geom||pts.length<2)return;
  const mx=e.clientX-cvEl.getBoundingClientRect().left;let i=null,was=hoverEv;
  const hit=mx>=geom.L-6&&mx<=geom.w-geom.R+6?evAt(mx):[];
  if(hit.length){const same=was&&was.length===hit.length&&was.every((v,k)=>v===hit[k]);hoverEv=hit;cvEl.style.cursor='pointer';if(!same||hoverIdx!=null){hoverIdx=null;drawOffset()}return}
  hoverEv=null;cvEl.style.cursor='';
  if(mx>=geom.L&&mx<=geom.w-geom.R){
    const t=geom.x0+(mx-geom.L)/(geom.w-geom.L-geom.R)*(geom.x1-geom.x0);let a=0,b=pts.length-1;
    while(b-a>1){const m=(a+b)>>1;if(pts[m][0]<t)a=m;else b=m}
    const j=Math.abs(pts[a][0]-t)<=Math.abs(pts[b][0]-t)?a:b;if(Math.abs(geom.X(pts[j][0])-mx)<40)i=j}
  if(i!==hoverIdx||was){hoverIdx=i;drawOffset()}
});
cvEl.addEventListener('pointerleave',()=>{if(hoverIdx!=null||hoverEv){hoverIdx=null;hoverEv=null;cvEl.style.cursor='';drawOffset()}});
cvEl.addEventListener('click',e=>{const hit=evAt(e.clientX-cvEl.getBoundingClientRect().left);if(hit.length)openEvent(hit[0])});   // (a tap has no earlier pointermove, so look again here)
addEventListener('resize',draw);

// ---- offset by time source: one line per source, so the one that disagrees with the others stands out ----
const SPAL=['#2563eb','#f97316','#10b981','#a855f7','#e11d48','#0891b2','#ca8a04','#64748b','#84cc16','#ec4899','#14b8a6','#8b5cf6'];
let SH={series:[],span:3600,now:0},shLoaded=false,sHover=null,sGeom=null,sFocus=null,sSig='',sScale='linear';
try{if(localStorage.getItem('sourceScale')==='symlog')sScale='symlog'}catch(e){}
function syncScale(){document.querySelectorAll('#sScale button').forEach(b=>b.setAttribute('aria-pressed',b.dataset.s===sScale));$('sScaleNote').hidden=sScale!=='symlog'}
$('sScale').addEventListener('click',e=>{const b=e.target.closest('button');if(!b||b.dataset.s===sScale)return;
  sScale=b.dataset.s;try{localStorage.setItem('sourceScale',sScale)}catch(err){}syncScale();drawSrc()});
syncScale();
const sCol=new Map(),sColor=k=>{if(!sCol.has(k))sCol.set(k,SPAL[sCol.size%SPAL.length]);return sCol.get(k)};
const median=a=>{const v=[...a].sort((x,y)=>x-y),m=v.length>>1;return v.length?(v.length%2?v[m]:(v[m-1]+v[m])/2):0};
const fmtSigned=v=>(v>0?'+':'')+fmtUs(v);
const SRC_STATE={x:'falseticker','~':'too variable','?':'unusable'};   // chrony's states that mean "not trusted"
function sourceLines(){   // the series with what the chart and legend need; names made unique when several sources share one (pool members)
  const list=(SH.series||[]).filter(s=>s.points&&s.points.length).map(s=>{
    const sp=s.points.slice(1).map((p,i)=>p[0]-s.points[i][0]);
    return{...s,med:median(s.points.map(p=>p[1])),gap:Math.max(60,3.5*median(sp)),color:sColor(s.key)}});
  const n={};list.forEach(s=>n[s.label]=(n[s.label]||0)+1);
  list.forEach(s=>{s.name=n[s.label]>1&&s.ip?`${s.label} · ${s.ip}`:s.label});
  return list}
// The odd one out: of the sources chrony still uses, the one whose typical offset is furthest from the middle of the pack, if it is
// clearly further (at least 50 µs, and 1.5x the next one). With fewer than three sources there is no "rest" to differ from.
function oddOneOut(list){
  const c=list.filter(s=>s.current);if(c.length<3)return null;
  const m=median(c.map(s=>s.med)),d=c.map(s=>({s,d:Math.abs(s.med-m)})).sort((a,b)=>b.d-a.d);
  return d[0].d>=50&&d[0].d>=1.5*d[1].d?d[0].s:null}
function nearestPt(pts,t){let a=0,b=pts.length-1;while(b-a>1){const m=(a+b)>>1;if(pts[m][0]<t)a=m;else b=m}
  return Math.abs(pts[a][0]-t)<=Math.abs(pts[b][0]-t)?pts[a]:pts[b]}
function renderSrcLegend(list,odd,foc){
  const sig=JSON.stringify([foc,odd&&odd.key,list.map(s=>[s.key,s.name,s.color,Math.round(s.med),s.state,s.current])]);
  if(sig===sSig)return;sSig=sig;
  $('slegend').innerHTML=[...list].sort((a,b)=>Math.abs(b.med)-Math.abs(a.med)).map(s=>
    `<button type="button" class="${s.current?'':'gone'}" data-k="${esc(s.key)}" aria-pressed="${foc===s.key}" style="--c:${s.color}" title="${esc(s.ip?s.ip+' · ':'')}median offset over this range"><i></i><b>${esc(s.name)}</b><span>${fmtSigned(s.med)}</span>`
    +(odd&&odd.key===s.key?'<em title="Furthest from the other sources over this range">odd one out</em>':'')
    +(SRC_STATE[s.state]?`<em class="bad">${SRC_STATE[s.state]}</em>`:'')+(s.current?'':'<em class="mute">not in use</em>')+'</button>').join('');
  const o=odd&&list.filter(s=>s.current&&s.key!==odd.key);
  $('sOdd').textContent=odd?`${odd.name} sits furthest from the others: median ${fmtSigned(odd.med)}, while the other sources' median is ${fmtSigned(median(o.map(s=>s.med)))}.`:''}
$('slegend').addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;sFocus=sFocus===b.dataset.k?null:b.dataset.k;drawSrc()});
function drawSrc(){
  const cv=$('schart'),dpr=devicePixelRatio||1,w=cv.clientWidth,h=cv.clientHeight;
  cv.width=w*dpr;cv.height=h*dpr;const x=cv.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,w,h);
  const list=sourceLines(),odd=oddOneOut(list),foc=list.some(s=>s.key===sFocus)?sFocus:null,all=list.flatMap(s=>s.points);
  sGeom=null;x.font='11px system-ui';x.fillStyle=css('--mute');renderSrcLegend(list,odd,foc);
  if(all.length<2){x.textAlign='left';x.fillText(shLoaded?'Collecting samples… each source is measured every minute or so':'Loading…',12,24);$('stip').hidden=true;return}
  const L=62,R=10,T=10,B=24,x1=SH.now||Math.max(...all.map(p=>p[0])),x0=Math.max(x1-SH.span,Math.min(...all.map(p=>p[0])));
  const sym=sScale==='symlog',tf=sym?symlog:v=>v;   // lo/hi are in scaled units; Y takes a value in µs
  let lo=Math.min(0,...all.map(p=>tf(p[1]))),hi=Math.max(0,...all.map(p=>tf(p[1])));const pad=(hi-lo||1)*.15;lo-=pad;hi+=pad;
  const X=t=>L+(w-L-R)*(t-x0)/((x1-x0)||1),Y=v=>T+(h-T-B)*(1-(tf(v)-lo)/(hi-lo));sGeom={L,R,x0,x1,X,w,h,list};
  x.strokeStyle=css('--line');x.lineWidth=1;x.textAlign='right';
  {const tk=sym?symlogTicks(symlogInv(lo),symlogInv(hi),Y):(()=>{const nt=niceTicks(lo,hi),u=tickUnit(Math.max(Math.abs(lo),Math.abs(hi)));return nt.ticks.map(v=>({v,label:tickLabel(v,nt.step,u)}))})();
   tk.forEach(t=>{const y=Y(t.v);x.beginPath();x.moveTo(L,y);x.lineTo(w-R,y);x.stroke();x.fillText(t.label,L-6,y+4)})}
  const step=[60,120,300,600,900,1800,3600,7200,10800,21600,43200].find(v=>(x1-x0)/v<=6)||43200,tzo=new Date(x0*1000).getTimezoneOffset()*60;
  x.textAlign='center';
  for(let t=Math.ceil((x0-tzo)/step)*step+tzo;t<=x1;t+=step){const px=X(t);if(px<L+18||px>w-R-18)continue;
    x.beginPath();x.moveTo(px,T);x.lineTo(px,h-B);x.stroke();x.fillText(tfmt(t,{hour:'2-digit',minute:'2-digit'}),px,h-6)}
  x.setLineDash([4,4]);x.strokeStyle=css('--mute');x.beginPath();x.moveTo(L,Y(0));x.lineTo(w-R,Y(0));x.stroke();x.setLineDash([]);
  x.save();x.beginPath();x.rect(L,0,w-L-R,h-B+1);x.clip();
  // the highlighted line (isolated, else the odd one out) is drawn last, on top and thicker; the rest fade when one is isolated
  const mark=s=>foc?s.key===foc:!!odd&&s.key===odd.key;
  [...list].sort((a,b)=>mark(a)-mark(b)).forEach(s=>{
    const pts=s.points,vis=pts.filter(p=>p[0]>=x0),px=vis.length>1?(X(vis[vis.length-1][0])-X(vis[0][0]))/(vis.length-1):99;
    x.globalAlpha=(foc&&s.key!==foc)?0.15:1;x.strokeStyle=x.fillStyle=s.color;x.lineWidth=mark(s)?2.6:1.5;x.lineJoin='round';x.setLineDash(s.current?[]:[5,3]);
    let open=false,prev=null;
    pts.forEach(p=>{if(prev&&p[0]-prev[0]>s.gap){if(open)x.stroke();open=false}
      if(!open){x.beginPath();x.moveTo(X(p[0]),Y(p[1]));open=true}else x.lineTo(X(p[0]),Y(p[1]));prev=p});
    if(open)x.stroke();x.setLineDash([]);
    pts.forEach((p,i)=>{const lone=(i===0||p[0]-pts[i-1][0]>s.gap)&&(i===pts.length-1||pts[i+1][0]-p[0]>s.gap);   // a point on its own has no line: draw it
      if(lone||px>=9){x.beginPath();x.arc(X(p[0]),Y(p[1]),mark(s)?3:2.2,0,7);x.fill()}})});
  x.globalAlpha=1;x.restore();
  if(sHover!=null){const t=x0+(sHover-L)/(w-L-R)*(x1-x0);
    x.strokeStyle=css('--mute');x.lineWidth=1;x.setLineDash([3,3]);x.beginPath();x.moveTo(sHover,T);x.lineTo(sHover,h-B);x.stroke();x.setLineDash([]);
    list.forEach(s=>{if(foc&&s.key!==foc)return;const p=nearestPt(s.points,t);if(Math.abs(p[0]-t)>s.gap)return;
      x.beginPath();x.arc(X(p[0]),Y(p[1]),4.5,0,7);x.fillStyle=css('--card');x.fill();x.strokeStyle=s.color;x.lineWidth=2;x.stroke()})}
  showSrcTip(list,odd,foc);
}
function showSrcTip(list,odd,foc){
  const tip=$('stip');if(sHover==null||!sGeom){tip.hidden=true;return}
  const g=sGeom,t=g.x0+(sHover-g.L)/(g.w-g.L-g.R)*(g.x1-g.x0);
  const rows=list.filter(s=>!foc||s.key===foc).map(s=>({s,p:nearestPt(s.points,t)})).filter(r=>Math.abs(r.p[0]-t)<=r.s.gap).sort((a,b)=>Math.abs(b.p[1])-Math.abs(a.p[1]));
  if(!rows.length){tip.hidden=true;return}
  tip.innerHTML=`<div class="tt">${tfmt(t,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})}</div>`
    +rows.map(r=>`<div class="tr"><span><i style="background:${r.s.color}"></i>${esc(r.s.name)}</span><b${odd&&odd.key===r.s.key?' class="odd"':''}>${fmtSigned(r.p[1])}</b></div>`).join('')
    +'<div class="foot">each source\'s measurement nearest this time</div>';
  tip.hidden=false;const tw=tip.offsetWidth;let left=sHover+14;if(left+tw>g.w-4)left=sHover-14-tw;
  tip.style.left=Math.max(4,left)+'px';tip.style.top='10px';
}
const scEl=$('schart');
scEl.addEventListener('pointermove',e=>{
  if(!sGeom)return;const mx=e.clientX-scEl.getBoundingClientRect().left,v=mx>=sGeom.L&&mx<=sGeom.w-sGeom.R?mx:null;
  if(v!==sHover){sHover=v;drawSrc()}});
scEl.addEventListener('pointerleave',()=>{if(sHover!=null){sHover=null;drawSrc()}});

// ---- NTP request rate over time (from the persistent request counter), with the spike alert's limit ----
const RATE_SPAN={'1h':3600,'6h':21600,'24h':86400,'7d':604800,'30d':2592000};
const RATE_KINDS=new Set(['spike']);   // marked where the alert was raised and where it cleared (from the event log)
function rateMarks(){   // from the event log while the spike alert is on, else the spikes the server found in the counts
  const d=RR.detected;if(!d)return evData&&evData.events;
  return d.spikes.flatMap(([start,end,peak,usual])=>[
    {id:'spike'+start,t:start,level:'error',kind:'spike',found:true,title:'Request spike',detail:`Up to ${fmtRate(peak)} req/s over 5 minutes, usual ${fmtRate(usual)} req/s.`},
    ...(end==null?[]:[{id:'end'+end,t:end,level:'ok',kind:'spike',found:true,title:'Request rate back to normal',detail:`Lasted ${Math.max(1,Math.round((end-start)/60))} min.`}])])}
let rHoverEv=null,RR={points:[],span:86400,now:0,alert:null,recent:null,recent_s:300},rrLoaded=false,rHover=null,rGeom=null,rBusy=null,rTimer=null,
    rRange=(()=>{try{const r=localStorage.getItem('rateRange');return r in RATE_SPAN?r:'24h'}catch(e){return'24h'}})();
function fmtRate(v){return v>=100?Math.round(v).toLocaleString():v>=10?v.toFixed(1):v>=0.01?v.toFixed(2):v>0?'<0.01':'0'}   // requests per second, short
function rateTickLabel(v,step){   // round ticks: only the decimals the step needs, and k for thousands
  if(v===0)return'0';if(step>=1000)return(v/1000)+'k';   // by the axis, so its labels agree: 5k, 10k, 15k (not 5000, 10k)
  const dec=Math.max(0,Math.min(6,-Math.floor(Math.log10(step)+1e-9)));return v.toFixed(dec)}
function markRate(){document.querySelectorAll('#rSel button').forEach(b=>b.setAttribute('aria-pressed',b.dataset.r===rRange))}
async function loadRate(){
  const want=rRange;if(rBusy===want)return;rBusy=want;
  try{const r=await fetch('/api/request-rate?range='+want,{cache:'no-store'});if(!r.ok)throw new Error(r.status);const d=await r.json();if(want===rRange){RR=d;rrLoaded=true}}
  catch(e){}finally{if(rBusy===want)rBusy=null}
  drawRate();
}
function drawRate(){
  const cv=$('rchart'),dpr=devicePixelRatio||1,w=cv.clientWidth,h=cv.clientHeight;
  cv.width=w*dpr;cv.height=h*dpr;const x=cv.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,w,h);
  const pts=RR.points||[],al=RR.alert,tip=$('rtip');rGeom=null;x.font='11px system-ui';x.fillStyle=css('--mute');
  $('rLimitKey').hidden=!(al&&al.threshold!=null);$('rSpikeKey').hidden=true;
  $('rNote').textContent=al?(al.usual==null?`Spike alert on (fires at ${al.factor}× the usual rate and at least ${fmtRate(al.min_rps)} req/s), but it is still learning what is usual: it needs about an hour of data.`
      :`Spike alert on: fires when the last ${Math.round((RR.recent_s||300)/60)} minutes average at least ${al.factor}× the usual ${fmtRate(al.usual)} req/s (median minute of the previous day), and at least ${fmtRate(al.min_rps)} req/s. Now: ${fmtRate(RR.recent||0)} req/s.`)
    :'Spike alert is off'+(RR.detected?`; marks show where it would have fired (${RR.detected.factor}× the usual rate and at least ${fmtRate(RR.detected.min_rps)} req/s)`:'')+'. Set ALERT_SPIKE_FACTOR (for example 3) to be told when it happens.';
  if(pts.length<2){x.textAlign='left';x.fillText(rrLoaded?'Collecting samples…':'Loading…',12,24);tip.hidden=true;return}
  const L=62,R=10,T=10,B=24,x1=RR.now||pts[pts.length-1][0],x0=Math.max(x1-RR.span,pts[0][0]);
  let hi=Math.max(...pts.map(p=>p[1]),...pts.map(p=>p[2]));const limit=al&&al.threshold!=null&&al.threshold<=Math.max(hi,0.01)*4?al.threshold:null;   // far above the data: not drawn, it would flatten it
  if(limit!=null)hi=Math.max(hi,limit);hi=(hi||1)*1.12;
  const X=t=>L+(w-L-R)*(t-x0)/((x1-x0)||1),Y=v=>T+(h-T-B)*(1-v/hi);rGeom={L,R,x0,x1,X,w,h};
  x.strokeStyle=css('--line');x.lineWidth=1;x.textAlign='right';
  {const nt=niceTicks(0,hi);nt.ticks.forEach(v=>{const y=Y(v);x.beginPath();x.moveTo(L,y);x.lineTo(w-R,y);x.stroke();x.fillText(rateTickLabel(v,nt.step),L-6,y+4)})}
  const span=x1-x0,step=[60,120,300,600,900,1800,3600,7200,10800,21600,43200,86400,172800,432000].find(v=>span/v<=6)||432000,tzo=new Date(x0*1000).getTimezoneOffset()*60;
  x.textAlign='center';
  for(let t=Math.ceil((x0-tzo)/step)*step+tzo;t<=x1;t+=step){const px=X(t);if(px<L+18||px>w-R-18)continue;
    x.beginPath();x.moveTo(px,T);x.lineTo(px,h-B);x.stroke();x.fillText(tfmt(t,step>=86400?{month:'short',day:'numeric'}:{hour:'2-digit',minute:'2-digit'}),px,h-6)}
  x.save();x.beginPath();x.rect(L,0,w-L-R,h-B+1);x.clip();
  const gap=(RR.bucket||60)*2.5,line=(i,col,wd)=>{let open=false,prev=null;x.strokeStyle=col;x.lineWidth=wd;x.lineJoin='round';
    pts.forEach(p=>{if(prev&&p[0]-prev[0]>gap){if(open)x.stroke();open=false}if(!open){x.beginPath();x.moveTo(X(p[0]),Y(p[i]));open=true}else x.lineTo(X(p[0]),Y(p[i]));prev=p});if(open)x.stroke()};
  x.beginPath();x.moveTo(X(pts[0][0]),Y(0));pts.forEach(p=>x.lineTo(X(p[0]),Y(p[1])));x.lineTo(X(pts[pts.length-1][0]),Y(0));x.closePath();x.globalAlpha=.12;x.fillStyle='#2563eb';x.fill();x.globalAlpha=1;
  line(1,'#2563eb',1.6);line(2,'#e11d48',1.2);
  if(limit!=null){x.setLineDash([5,4]);x.strokeStyle=css('--mute');x.lineWidth=1.2;x.beginPath();x.moveTo(L,Y(limit));x.lineTo(w-R,Y(limit));x.stroke();x.setLineDash([])}
  x.restore();
  rGeom.marks=chartMarkEvents(rateMarks(),x0,x1,RATE_KINDS).map(e=>({e,px:X(e.t)}));
  rGeom.marks.forEach(m=>drawMark(x,m.px,h-B,m.e.level,!!rHoverEv&&rHoverEv.some(e=>e.id===m.e.id&&e.t===m.e.t)));
  $('rSpikeKey').hidden=!rGeom.marks.length;
  if(rHoverEv)showMarkTip(tip,rHoverEv,X(rHoverEv[0].t),w);
  else if(rHover!=null){const t=x0+(rHover-L)/(w-L-R)*(x1-x0);let b=pts[0];pts.forEach(p=>{if(Math.abs(p[0]-t)<Math.abs(b[0]-t))b=p});
    x.strokeStyle=css('--mute');x.lineWidth=1;x.setLineDash([3,3]);x.beginPath();x.moveTo(X(b[0]),T);x.lineTo(X(b[0]),h-B);x.stroke();x.setLineDash([]);
    x.beginPath();x.arc(X(b[0]),Y(b[1]),4,0,7);x.fillStyle=css('--card');x.fill();x.strokeStyle='#2563eb';x.lineWidth=2;x.stroke();
    tip.innerHTML=`<div class="tt">${tfmt(b[0],RR.span>172800?{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}:{hour:'2-digit',minute:'2-digit',second:(RR.bucket||60)<60?'2-digit':undefined})}</div>`
      +`<div class="tr"><span><i style="background:#2563eb"></i>Requests</span><b>${fmtRate(b[1])}/s</b></div><div class="tr"><span><i style="background:#e11d48"></i>Dropped</span><b>${fmtRate(b[2])}/s</b></div>`
      +((RR.bucket||60)>60?`<div class="foot">average over ${Math.round((RR.bucket||60)/60)} min</div>`:'');
    tip.hidden=false;const tw=tip.offsetWidth,px=X(b[0]);let left=px+14;if(left+tw>w-4)left=px-14-tw;tip.style.left=Math.max(4,left)+'px';tip.style.top='10px';
  }else tip.hidden=true;
}
const rcEl=$('rchart');
rcEl.addEventListener('pointermove',e=>{if(!rGeom)return;const mx=e.clientX-rcEl.getBoundingClientRect().left,hit=evAt(mx,rGeom),v=!hit.length&&mx>=rGeom.L&&mx<=rGeom.w-rGeom.R?mx:null;
  rcEl.style.cursor=hit.length&&!hit[0].found?'pointer':'';if(v!==rHover||hit.length||rHoverEv){rHover=v;rHoverEv=hit.length?hit:null;drawRate()}});
rcEl.addEventListener('click',e=>{const hit=evAt(e.clientX-rcEl.getBoundingClientRect().left,rGeom);if(hit.length&&!hit[0].found)openEvent(hit[0])});
rcEl.addEventListener('pointerleave',()=>{if(rHover!=null||rHoverEv){rHover=rHoverEv=null;rcEl.style.cursor='';drawRate()}});
$('rSel').addEventListener('click',e=>{const b=e.target.closest('button');if(!b||b.dataset.r===rRange)return;
  rRange=b.dataset.r;try{localStorage.setItem('rateRange',rRange)}catch(err){}markRate();rrLoaded=false;RR={...RR,points:[]};rHover=rHoverEv=null;drawRate();loadRate()});
markRate();

function applyStatus(){
  const d=status,now=srvNow();let msg='',pill=['ok','live'];stale=false;
  if(connErr){msg=`Can't reach the dashboard backend (${connErr}). Retrying…`;pill=['bad','offline'];stale=true}
  else if(d){
    const age=d.updated?now-d.updated:null;
    if(d.error){msg=d.error+(d.error_since?` (failing for ${span(now-d.error_since)})`:'');pill=['bad','backend error'];stale=!!d.updated;
      if(d.updated)msg+=` · showing data from ${ago(age)}`}
    else if(age!==null&&age>10){msg=`No fresh data from the backend for ${span(age)}`;pill=['warn','stale'];stale=true}
  }
  $('err').hidden=!msg;$('err').textContent=msg?'⚠ '+msg:'';
  if(d){const n=d.instance||'';$('inst').hidden=!n;$('inst').textContent=$('inst').title=n;document.title=n?`${n} · homelab-ntp`:'homelab-ntp'}   // which installation this is (INSTANCE_NAME)
  $('live').className='dot '+pill[0];$('liveTxt').textContent=pill[1];
  document.querySelector('.grid').classList.toggle('stale',stale);
}
let busy=false,tTimer=null;
async function tick(){
  if(busy)return;busy=true;
  try{
    const t0=Date.now(),r=await fetch('/api/status',{cache:'no-store'});
    let d=null;try{d=await r.json()}catch(e){}
    const t1=Date.now();
    if(!r.ok)throw new Error((d&&d.error)||'HTTP '+r.status);
    if(!d||typeof d!=='object')throw new Error('invalid response');
    connErr=null;if(typeof d.now==='number')srvSkew=d.now-(t0+t1)/2000;render(d);renderClock();   // server time minus browser time, measured at the middle of the request
  }catch(e){connErr=e.message||String(e);applyStatus();if(status)render(status)}
  finally{busy=false}
}

// Poll only while the tab is visible: stop everything when hidden, refresh immediately when shown again.
// (The backend keeps recording history regardless, so nothing is lost while the tab is in the background.)
// ---- the server's current time (works without GPS): its clock is what this NTP server hands out, so show that, not the browser's ----
let cTimer=null;
function renderClock(){
  const el=$('srvTime');if(!el)return;
  if(srvSkew==null||stale){el.textContent='–';el.title='No current data from the server';return}
  const t=srvNow();
  el.textContent=tfmt(t,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',timeZoneName:'short'});
  el.title='UTC '+new Date(t*1000).toISOString().replace(/\.\d+Z$/,'Z')+'\nThe clock of the machine running homelab-ntp (the time it serves), not this browser\'s clock'}
function stopPolling(){clearInterval(tTimer);clearInterval(hTimer);clearInterval(cTimer);clearInterval(rTimer);tTimer=hTimer=cTimer=rTimer=null}
function startPolling(){stopPolling();tick();loadHistory();tTimer=setInterval(tick,2000);scheduleHistory();cTimer=setInterval(renderClock,1000);loadRate();rTimer=setInterval(loadRate,30000)}
document.addEventListener('visibilitychange',()=>document.hidden?stopPolling():startPolling());
markRange();
if(!document.hidden)startPolling();   // opened in a background tab: wait until it is actually shown
