(()=>{
'use strict';
if(review)return;
/*phone:common*/const names=['Vitals','Sleep','Training','Stress','Weekly trends'],pane=['overview','sleep','train','stress','week'];
const daily=el('daily'),msg=el('coachMsg');
const fixed=!!portableData;
const text=(x,s='')=>x==null?'—':number(x)+s;
// Reports name the zone their days and times belong to. Until then use this browser's.
let zone='UTC',clock;
const useZone=name=>{
 try{clock=new Intl.DateTimeFormat('en-GB',{timeZone:name,hour:'2-digit',minute:'2-digit'});zone=name}
 catch{if(!clock)useZone('UTC')}
};
useZone(Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC');
const place=()=>zone.split('/').at(-1).replaceAll('_',' ');
const local=t=>clock.format(t*1000);
const colors=['#c2cac4','#6bb8ad','#26836a','#d3ac50','#df773b','#a84a4f'];
/*/phone*/const activities=`Walking|Running|Trail running|Treadmill|Hill running|Sprint intervals|Track running|Road running|Ultra running|Cross country running|Race walking|Hiking|Backpacking|Rucking|Orienteering|Nordic walking|Stair climbing|Stair machine|Elliptical|Jump rope|Rowing machine|Ski erg|Assault bike|Spinning|Cycling|Road cycling|Gravel cycling|Mountain biking|BMX|Track cycling|Bike commuting|E-bike riding|Hand cycling|Triathlon|Duathlon|Aquathlon|Swimming|Open water swimming|Lap swimming|Water aerobics|Water polo|Artistic swimming|Surfing|Kitesurfing|Windsurfing|Bodyboarding|Paddleboarding|Rowing|Sculling|Sailing|Dragon boat|Canoeing|Kayaking|Rafting|Wakeboarding|Water skiing|Snorkeling|Diving|Alpine skiing|Cross-country skiing|Backcountry skiing|Snowboarding|Snowshoeing|Ice skating|Speed skating|Figure skating|Ice hockey|Curling|Sledding|Roller skating|Inline skating|Skateboarding|Longboarding|Scootering|Bouldering|Rock climbing|Indoor climbing|Mountaineering|Ice climbing|Gymnastics|Trampoline|Parkour|Dance|Ballet|Hip hop dance|Salsa|Ballroom dance|Zumba|Barre|Yoga|Hot yoga|Power yoga|Yin yoga|Pilates|Reformer Pilates|Stretching|Mobility|Foam rolling|Physical therapy|Tai chi|Qigong|Meditation|Breathwork|Boxing|Kickboxing|Karate|Judo|Taekwondo|Brazilian jiu-jitsu|Wrestling|Muay Thai|Martial arts|Fencing|Soccer|Indoor soccer|American football|Australian football|Rugby union|Rugby league|Touch rugby|Basketball|Wheelchair basketball|Netball|Volleyball|Beach volleyball|Handball|Baseball|Softball|Cricket|Field hockey|Floorball|Lacrosse|Ultimate frisbee|Disc golf|Golf|Mini golf|Tennis|Table tennis|Pickleball|Padel|Squash|Badminton|Racquetball|Bowling|Horse riding|Polo|Dog walking|Gardening|Yard work|Housework|Carrying groceries|Functional training|Circuit training|HIIT|Boot camp|Calisthenics|Weightlifting|Powerlifting|Bodybuilding|Resistance bands|Kettlebell training|Suspension training|Squat|Front squat|Goblet squat|Split squat|Deadlift|Romanian deadlift|Bench press|Overhead press|Incline press|Push-up|Pull-up|Chin-up|Dip|Bent-over row|Seated row|Biceps curl|Hammer curl|Triceps extension|Lateral raise|Leg press|Leg extension|Hamstring curl|Lunge|Hip thrust|Calf raise|Plank|Burpee|Sit-up|Kettlebell swing|Farmer carry|Battle ropes`.split('|');
/*phone:nav*/let snapshot,loaded=false,inFlight=false;
const dot=color=>'<i class="dot" style="--ink:'+color+'"></i>';
function choose(i){
 el('coachTitle').textContent=names[i];
 pane.forEach((name,j)=>{
  el(name+'Pane').hidden=i!==j;
  el('coachNav').children[j].setAttribute('aria-pressed',String(i===j));
 });
}
// Only direct navigation may reposition the page. A new report or a hub
// default can select a pane while someone is reading a different section.
function navigateCoach(i){
 choose(i);
 const header=el('coachNav').parentElement.getBoundingClientRect();
 if(header.top<0||header.bottom>innerHeight*.6)daily.scrollIntoView({block:'start'});
}
for(const [i,name] of names.entries()){
 const b=document.createElement('button');b.textContent=name;b.onclick=()=>navigateCoach(i);
 b.setAttribute('aria-controls',pane[i]+'Pane');
 el('coachNav').append(b);
}
window._strapCoachSelect=choose;
choose(0);
/*/phone*/daily.querySelectorAll('[data-control]').forEach(x=>x.hidden=fixed);
// The offline Android reader keeps the printed source URLs without external navigation.
el('sleepCredit').querySelectorAll('span').forEach((source,i)=>{
 const link=document.createElement('a');
 link.href=source.textContent;link.rel='noopener noreferrer';link.target='_blank';
 link.textContent=i?'License':'Dataset';source.replaceWith(link);
});
el('catalog').innerHTML=activities.map(a=>'<option value="'+esc(a)+'"></option>').join('');
el('activity').placeholder='Search '+activities.length+' activities or type your own';
/*phone:trends*/function dayLens(host, days, view='archive', priorDays=[]) {
 // Always keep the newest full dataset on the host so span switches never read a stale closure.
 host.lensDays=days;host.lensView=view;host.lensPrior=priorDays;
 // Null stays visible as a striped tick. A measured zero has a solid baseline.
 const rawRows=(Array.isArray(days)?days:[]).filter(d=>d&&/^\d{4}-\d{2}-\d{2}$/.test(d.date));
 host.hidden=!rawRows.length;
 if(!rawRows.length)return;
 const hasActive=view==='archive'&&rawRows.some(d=>Number.isFinite(d.activeMin));
 const metrics=view==='sensor'?{rawMin:['Raw pairs',' min']}:{
  hrv:['Night HRV',' ms'], rhr:['Resting HR',' bpm'], resp:['Breathing',' / min'],
  recovery:['Recovery',' / 100'],cardio:['Cardio',' / 100'],
  ...(view==='phone'?{restMin:['Sleep',' min']}:{asleep:['Sleep',' min']}),
  ...(view==='phone'&&rawRows.some(d=>Number.isFinite(d.asleep))?{asleep:['Mac sleep',' min']}:{}),
  ...(hasActive?{activeMin:['Active min',' min']}:{})
 };
 const titles=Object.keys(metrics);
 const availSpans=view==='archive'&&rawRows.length>14?[7,14,30,...(rawRows.length>30?[90]:[])]:[];
 const spanChoice=availSpans.includes(host.lensSpan)?host.lensSpan:14;
 const rows=rawRows.slice(-spanChoice);
 const earlier=rawRows.slice(0,Math.max(0,rawRows.length-rows.length));
 const prefix=(Array.isArray(priorDays)&&priorDays.length?priorDays:earlier).slice(-7)
  .filter(d=>d&&/^\d{4}-\d{2}-\d{2}$/.test(d.date)&&d.date<rows[0].date);
 const history=[...prefix,...rows];
 const metricSig=titles.join(',')+'|'+availSpans.join(',');
 const signature=metricSig+'|'+spanChoice+'|'+prefix.length+'|'+rawRows.length+'|'+JSON.stringify(history);
 if(signature===host.lastDays)return;
 host.lastDays=signature;
 let key=host.lensKey&&metrics[host.lensKey]?host.lensKey:titles.find(k=>Number.isFinite(rows.at(-1)[k]))||titles[0];
 const pinned=rows.findIndex(d=>d.date===host.lensDate);
 let selected=pinned<0?rows.length-1:pinned;
 const format=(v,u)=>!Number.isFinite(v)?'—':u===' min'&&v>=60?
    Math.floor(v/60)+'h '+Math.floor(v%60)+'m':number(v)+u;
 const label=d=>new Date(d+'T12:00:00Z').toLocaleDateString('en-GB',{month:'short',day:'numeric',timeZone:'UTC'});
 const spanBar=availSpans.length?'<div class="lens-spans" role="group" aria-label="Trend span">'+
  availSpans.map(n=>'<button type="button" data-span="'+n+'" aria-pressed="'+String(n===spanChoice)+'">'+n+'D</button>').join('')+'</div>':'';
 if(host.dataset.metricSig!==metricSig){
  host.dataset.metricSig=metricSig;
  host.innerHTML='<div class="lens-top"><div class="lens-tabs">'+titles.map(k=>'<button type="button" data-metric="'+k+'">'+metrics[k][0]+'</button>').join('')+
    '</div>'+spanBar+'</div><div class="lens-head" aria-live="polite"></div><div class="lens-bars"></div><svg class="lens-svg" viewBox="0 0 400 112" hidden tabindex="0" role="img" aria-label="Long-range trend, use arrow keys to inspect"></svg><div class="lens-info"></div>';
 }
 const bars=host.querySelector('.lens-bars'), svg=host.querySelector('.lens-svg');
 function inspect(i) {
  selected=i;
  host.lensDate=i===rows.length-1?null:rows[i].date;
  const [name,unit]=metrics[key], v=rows[i][key];
  const index=i+prefix.length,day=Date.parse(rows[i].date);
  const prior=history.slice(Math.max(0,index-7),index)
   .filter(d=>d.date<rows[i].date&&day-Date.parse(d.date)<=7*86400000)
   .map(d=>d[key]).filter(Number.isFinite).sort((a,b)=>a-b);
  const median=(prior[Math.floor((prior.length-1)/2)]+prior[Math.floor(prior.length/2)])/2;
  const delta=v-median;
  const compare=Number.isFinite(v)&&prior.length>=3&&key!=='cardio'&&key!=='rawMin'&&key!=='activeMin';
  const changeUnit=key==='recovery'?' points':unit;
  host.querySelector('.lens-head').innerHTML='<b>'+format(v,unit)+'</b><span>'+esc(name+' · '+label(rows[i].date))+'</span>';
  const windows=rows[i][key+'Windows'];
  const gap=key==='recovery'&&rows[i].recoveryReason?rows[i].recoveryReason:
   (key==='hrv'||key==='resp')&&Number.isFinite(windows)?windows+' qualifying quiet windows.':
   'Insufficient observations for this day.';
  const message=!Number.isFinite(v)?gap:
   key==='rawMin'?'Paired waveform minutes on this phone since the update.':
   key==='activeMin'?'Active motion minutes estimated from 104 Hz wrist IMU.':
   key==='cardio'?'Based on observed pulse.'+(i===rows.length-1?' The current day is partial.':''):
   compare?(delta>0?'+':'')+number(delta)+changeUnit+' vs median of '+prior.length+' previous days.':
   'Needs 3 previous readings in 7 days for comparison.';
  const source=view==='phone'&&Number.isFinite(v)&&rows[i].macKeys ?
   (rows[i].macKeys.includes(key)?'Mac report · ':'Pixel · '):
   key==='recovery'&&rows[i].recoverySource?rows[i].recoverySource+' · ':'';
  host.querySelector('.lens-info').textContent=source+message+' Stripes mark gaps.';
  Array.from(bars.children).forEach((b,j)=>b.setAttribute('aria-pressed',String(i===j)));
 }
 function drawSeries() {
  const [name,unit]=metrics[key];
  const vals=rows.map(d=>d[key]).filter(Number.isFinite);
  const peak=['cardio','recovery'].includes(key)?100:Math.max(1,...vals);
  for(const b of host.querySelectorAll('[data-metric]'))b.setAttribute('aria-pressed',String(b.dataset.metric===key));
  for(const b of host.querySelectorAll('[data-span]'))b.setAttribute('aria-pressed',String(+b.dataset.span===spanChoice));
  if(rows.length>14&&svg){
   bars.hidden=true;svg.removeAttribute('hidden');
   const step=384/Math.max(1,rows.length);
   const sorted=[...vals].sort((a,b)=>a-b);
   const med=sorted.length?(sorted[Math.floor((sorted.length-1)/2)]+sorted[Math.floor(sorted.length/2)])/2:null;
   let out='';
   if(med!=null){
    const my=(94-82*med/peak).toFixed(1);
    out+='<line x1="8" y1="'+my+'" x2="392" y2="'+my+'" stroke="var(--m3-outline,#9cb8ae)" stroke-dasharray="3 3" stroke-width="1"/>';
   }
   rows.forEach((d,i)=>{
    const v=d[key],x=8+i*step,w=Math.max(1.5,step*.72);
    if(Number.isFinite(v)){
     const h=Math.max(3,82*v/peak);
     out+='<rect x="'+x.toFixed(1)+'" y="'+(94-h).toFixed(1)+'" width="'+w.toFixed(1)+'" height="'+h.toFixed(1)+'" rx="2" fill="'+(i===selected?'var(--m3-bar-active,#097861)':'var(--m3-bar,#82c8b6)')+'"><title>'+esc(label(d.date)+' · '+format(v,unit))+'</title></rect>';
    }else{
     out+='<rect x="'+x.toFixed(1)+'" y="91" width="'+w.toFixed(1)+'" height="3" rx="1" fill="var(--m3-outline,#c7d3d0)" opacity=".55"/>';
    }
   });
   out+='<text x="8" y="108" font-size="10" fill="var(--m3-dim,#4f6962)">'+esc(label(rows[0].date))+'</text>';
   out+='<text x="392" y="108" text-anchor="end" font-size="10" fill="var(--m3-dim,#4f6962)">'+esc(label(rows.at(-1).date))+'</text>';
   svg.innerHTML=out;
   const scrub=ev=>{
    let svgX;
    const ctm=svg.getScreenCTM&&svg.getScreenCTM();
    if(ctm){
     const pt=svg.createSVGPoint();
     pt.x=ev.clientX;pt.y=ev.clientY;
     svgX=pt.matrixTransform(ctm.inverse()).x;
    }else{
     const r=svg.getBoundingClientRect();
     if(!r.width)return;
     svgX=((ev.clientX-r.left)/r.width)*400;
    }
    const idx=Math.max(0,Math.min(rows.length-1,Math.floor((svgX-8)/step)));
    if(idx!==selected){selected=idx;drawSeries()}
   };
   svg.onpointerdown=scrub;
   svg.onpointermove=ev=>{if(ev.pointerType==='mouse'||ev.buttons)scrub(ev)};
   svg.onkeydown=ev=>{
    if(ev.key==='ArrowLeft'&&selected>0){ev.preventDefault();selected--;drawSeries()}
    else if(ev.key==='ArrowRight'&&selected<rows.length-1){ev.preventDefault();selected++;drawSeries()}
   };
   inspect(selected);
   return;
  }
  if(svg)svg.setAttribute('hidden','');
  bars.hidden=false;
  bars.innerHTML=rows.map(d=>{
   const v=d[key],valid=Number.isFinite(v);
   const desc=name+' · '+label(d.date)+' · '+(valid?format(v,unit):'No reading');
   return '<button type="button" aria-label="'+esc(desc)+'" title="'+esc(desc)+'">'+
    (valid?'<i style="height:'+Math.max(2,Math.round(66*v/peak))+'px"></i>':'<i class="absent"></i>')+
    d.date.slice(-2)+'</button>';
  }).join('');
  Array.from(bars.children).forEach((b,i)=>b.onclick=()=>inspect(i));
  inspect(selected);
 }
 for(const b of host.querySelectorAll('[data-metric]')){
  b.onclick=()=>{host.lensKey=key=b.dataset.metric;drawSeries()};
 }
 for(const b of host.querySelectorAll('[data-span]')){
  b.onclick=()=>{host.lensSpan=+b.dataset.span;host.lastDays='';dayLens(host,host.lensDays,host.lensView,host.lensPrior)};
 }
 drawSeries();
}
/*/phone*//*phone:render*/function ringSvg(pct,color){
 const r=15,c=2*Math.PI*r,p=pct==null?0:Math.max(0,Math.min(100,pct));
 return '<svg class="m3-ring" viewBox="0 0 38 38" aria-hidden="true"><circle class="ring-bg" cx="19" cy="19" r="'+r+'"/>'+
  (pct!=null?'<circle cx="19" cy="19" r="'+r+'" stroke="'+(color||'#176f5e')+'" stroke-dasharray="'+c.toFixed(1)+'" stroke-dashoffset="'+(c*(1-p/100)).toFixed(1)+'"/>':'')+'</svg>';
}
function tile(title,x,sub,pct,barColor,metricKey=''){
 const meter=pct!=null?'<div class="meter"><i style="width:'+Math.max(0,Math.min(100,pct))+'%;background:'+(barColor||'#176f5e')+'"></i></div>':'';
 const status=pct==null&&x!=='—'?' style="font-size:clamp(16px,4vw,22px);letter-spacing:-.4px"':'';
 const attr=metricKey?' data-open-metric="'+esc(metricKey)+'" tabindex="0" role="button"':'';
 return '<div class="tile"'+attr+'><div class="tile-head"><small>'+esc(title)+'</small>'+ringSvg(pct,barColor)+'</div><strong'+status+'>'+esc(x)+'</strong><small>'+esc(sub)+'</small>'+meter+'</div>';
}
function mergeHistoryDays(c){
 const base=Array.isArray(c.days)?c.days:[];
 const full=Array.isArray(c.longDays)?c.longDays:[];
 if(!full.length)return base;
 const byDate=new Map(full.map(d=>[d.date,d]));
 const older=base.length?full.filter(d=>d.date<base[0].date):full;
 return [...older,...base.map(d=>{
  const ex=byDate.get(d.date);
  return ex&&ex.activeMin!=null&&d.activeMin==null?{...d,activeMin:ex.activeMin}:d;
 })];
}
function openMetricSheet(metricKey,c){
 const backdrop=el('metricSheet'),body=el('sheetBody'),title=el('sheetTitle');
 if(!backdrop||!body||!c)return;
 const meta={
  recovery:['Recovery estimate',' / 100','#14825c'],
  asleep:['Sleep duration',' min','#7c5ce0'],
  cardio:['Cardio load',' / 100','#d4922a'],
  hrv:['Overnight HRV',' ms','#169873'],
  rhr:['Resting heart rate',' bpm','#e0635a'],
  resp:['Breathing rate',' / min','#4e89c7'],
  activeMin:['Active motion · IMU',' min','#d4922a']
 }[metricKey];
 if(!meta)return;
 const [name,unit,color]=meta;
 const allDays=mergeHistoryDays(c);
 const base=c.baselines?.[metricKey];
 const fmt=v=>!Number.isFinite(v)?'—':unit===' min'&&v>=60?Math.floor(v/60)+'h '+Math.floor(v%60)+'m':number(v)+unit;
 let span=allDays.length>14?30:14;
 title.textContent=name;
 function paintSheet(){
  const slice=allDays.slice(-span);
  const vals=slice.map(d=>d[metricKey]).filter(Number.isFinite);
  const latestVal=slice.at(-1)?.[metricKey];
  const minV=vals.length?Math.min(...vals):null, maxV=vals.length?Math.max(...vals):null;
  const sorted=[...vals].sort((a,b)=>a-b);
  const medV=sorted.length?(sorted[Math.floor((sorted.length-1)/2)]+sorted[Math.floor(sorted.length/2)])/2:null;
  const peak=['recovery','cardio'].includes(metricKey)?100:Math.max(1,...vals,base?.hi||0);
  const step=384/Math.max(1,slice.length);
  let svg='<svg class="chart" viewBox="0 0 400 148" role="img" aria-label="'+esc(name+' history')+'">';
  if(base&&Number.isFinite(base.lo)&&Number.isFinite(base.hi)){
   const yHi=126-108*Math.min(peak,base.hi)/peak, yLo=126-108*Math.min(peak,base.lo)/peak;
   svg+='<rect x="8" y="'+yHi.toFixed(1)+'" width="384" height="'+Math.max(4,yLo-yHi).toFixed(1)+'" rx="4" fill="'+color+'" opacity=".15"/>';
  }
  slice.forEach((d,i)=>{
   const v=d[metricKey],x=8+i*step,w=Math.max(2,step*.68);
   if(Number.isFinite(v)){
    const h=Math.max(3,108*Math.min(peak,v)/peak);
    svg+='<rect x="'+x.toFixed(1)+'" y="'+(126-h).toFixed(1)+'" width="'+w.toFixed(1)+'" height="'+h.toFixed(1)+'" rx="3" fill="'+color+'"><title>'+esc(d.date+' · '+fmt(v))+'</title></rect>';
   }else{
    svg+='<rect x="'+x.toFixed(1)+'" y="122" width="'+w.toFixed(1)+'" height="4" rx="1" fill="var(--m3-outline,#c7d3d0)" opacity=".5"/>';
   }
  });
  if(slice.length){
   svg+='<text x="8" y="142">'+esc(slice[0].date.slice(5))+'</text><text x="392" y="142" text-anchor="end">'+esc(slice.at(-1).date.slice(5))+'</text>';
  }
  svg+='</svg>';
  const pill=base&&base.status?'<span class="rng-pill'+(base.status==='in'?'':' out')+'">'+(base.status==='in'?'Inside personal range':base.status==='high'?'Above range':'Below range')+'</span>':'';
  const spans=[7,14,...(allDays.length>14?[30]:[]),...(allDays.length>30?[90]:[])];
  body.innerHTML='<div class="m3-sheet-hero"><strong>'+esc(fmt(latestVal))+'</strong>'+pill+'</div>'+
   '<div class="lens-spans" style="margin-bottom:10px">'+spans.map(n=>'<button type="button" data-shspan="'+n+'" aria-pressed="'+String(n===span)+'">'+n+'D</button>').join('')+'</div>'+
   svg+
   '<div class="m3-sheet-stats"><div><small>Low</small><b>'+esc(fmt(minV))+'</b></div><div><small>Median</small><b>'+esc(fmt(medV))+'</b></div><div><small>High</small><b>'+esc(fmt(maxV))+'</b></div></div>'+
   (base?'<p class="note">Personal range: '+esc(fmt(base.lo)+' – '+fmt(base.hi))+' (median '+esc(fmt(base.median))+' across '+base.count+' prior days). Shaded band marks your typical zone.</p>':
    '<p class="note">'+(metricKey==='recovery'?'Collect at least 3 prior scored recovery days to display your personal baseline band.':'Collect at least 3 qualifying days to display your personal baseline band.')+'</p>');
  for(const b of body.querySelectorAll('[data-shspan]')){
   b.onclick=()=>{span=+b.dataset.shspan;paintSheet()};
  }
 }
 paintSheet();
 const opener=document.activeElement;
 backdrop.hidden=false;
 const close=()=>{
  backdrop.hidden=true;
  window.removeEventListener('keydown',onKey);
  if(opener&&typeof opener.focus==='function')opener.focus();
 };
 const onKey=ev=>{if(ev.key==='Escape'&&!backdrop.hidden)close()};
 window.addEventListener('keydown',onKey);
 el('sheetClose').onclick=close;
 backdrop.onclick=ev=>{if(ev.target===backdrop)close()};
 el('sheetClose').focus();
}
function chart(rows,max,labels,ink,activeSet){
 const width=400,step=width/Math.max(1,rows.length);
 let svg='<div class="scrub-read">Touch or hover bars to inspect</div><svg class="chart" viewBox="0 0 400 150" role="img" aria-label="'+esc(labels.join(' and '))+'">';
 for(let y of [10,65,120])svg+='<path stroke="#dbe4df" d="M0 '+y+'h400"/>';
 for(const [i,row] of rows.entries()){
  const x=(i+.5)*step;
  if(activeSet&&activeSet.has(row[0])&&row[1]==null){
   svg+='<rect x="'+(x-step*.35)+'" y="114" width="'+Math.max(1,step*.7)+'" height="6" rx="1" fill="#d9e3de"/>';
  }
  for(let k=1;k<row.length;k++){
   if(row[k]==null)continue;
   const h=Math.min(max,row[k])*110/max;
   svg+='<rect x="'+(x+step*(k===1?-.3:.03))+'" y="'+(120-h)+'" width="'+Math.max(1.2,step*(rows.length>20?.68:.26))+'" height="'+Math.max(1.5,h)+'" rx="2" fill="'+ink[k-1]+'"><title>'+esc(row[0]+' · '+labels[k-1]+' '+row[k])+'</title></rect>';
  }
  if(rows.length<=8||i%48===0)svg+='<text x="'+Math.max(18,Math.min(x,380))+'" y="140" text-anchor="middle">'+esc(row[0])+'</text>';
 }
 svg+='<line class="c-scrub" x1="0" y1="8" x2="0" y2="122" stroke="var(--m3-primary,#123d37)" stroke-dasharray="2 2" stroke-width="1" hidden/>';
 return svg+'</svg><div class="legend">'+labels.map((v,i)=>'<span>'+dot(ink[i])+esc(v)+'</span>').join('')+(activeSet?'<span>'+dot('#d9e3de')+'Active motion</span>':'')+'</div>';
}
function bindBarScrub(containerId,rows,labels,activeSet){
 const box=el(containerId);
 if(!box||!box.querySelector)return;
 const svg=box.querySelector('svg'),read=box.querySelector('.scrub-read'),line=box.querySelector('.c-scrub');
 if(!svg||!read||!line||!rows.length)return;
 const inspect=ev=>{
  const rect=svg.getBoundingClientRect();
  if(!rect.width)return;
  const idx=Math.max(0,Math.min(rows.length-1,Math.floor((ev.clientX-rect.left)/rect.width*rows.length)));
  const row=rows[idx],cx=(idx+.5)*(400/rows.length);
  line.setAttribute('x1',cx.toFixed(1));line.setAttribute('x2',cx.toFixed(1));line.removeAttribute('hidden');
  const vals=labels.map((lbl,k)=>row[k+1]!=null?lbl+': '+row[k+1]:null).filter(Boolean);
  read.textContent=row[0]+' · '+(vals.length?vals.join(' · '):activeSet&&activeSet.has(row[0])?'Active movement (excluded from quiet stress)':'No reading');
 };
 svg.onpointerdown=inspect;
 svg.onpointermove=ev=>{if(ev.pointerType==='mouse'||ev.buttons)inspect(ev)};
}
function stressSeries(c){
 // Old saved reports predate the absolute start/end fields.
 if(!c.stressDay){
  const scores=new Map(c.trace.map(([t,v])=>[local(t),v]));
  const points=Array.from({length:288},(_,i)=>{
   const label=String(Math.floor(i/12)).padStart(2,'0')+':'+String(i%12*5).padStart(2,'0');
   return [label,scores.get(label)??null];
  });
  return [points,new Set((c.stressActive||[]).map(local))];
 }
 const [start,end]=c.stressDay;
 const count=(end-start)/300;
 if(!Number.isFinite(start)||![276,288,300].includes(count))throw Error('Invalid stress window');
 const scores=new Map(c.trace),active=new Set(c.stressActive||[]),activeLabels=new Set();
 // Keep the two fall-back hours distinct, including their movement markers.
 const labels=Array.from({length:count},(_,i)=>local(start+300*i));
 const points=labels.map((time,i)=>{
  const t=start+300*i;
  const label=time===labels[i+12]?time+' (1)':time===labels[i-12]?time+' (2)':time;
  if(active.has(t))activeLabels.add(label);
  return [label,scores.get(t)??null];
 });
 return [points,activeLabels];
}
const wakeDate=new Intl.DateTimeFormat('en-GB',{timeZone:'UTC',weekday:'short',day:'numeric',month:'short'});
const sleepSpan=x=>local(x.start)+'–'+local(x.end);
const sleepTime=minutes=>Math.floor(Math.round(minutes)/60)+'h '+Math.round(minutes)%60+'m';
const sleepTotal=n=>n.totalAsleep??(n.complete&&n.source!=='planned'?n.asleep:null);
let reviewedNight=null;
function pairedNights(c,history){
 const host=el('pairedCheck'), check=c.pixelCheck;
 if(!host)return;
 host.hidden=!check;
 if(!check)return;
 const at=stamp=>new Date(stamp*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});
 const state=['Stream status unavailable','Motion and optical live','Standard pulse only','Storage limit',
  'Checking firmware support','Waiting for charge reading','Conserving strap charge','Waiting for both high-rate streams',
  'Retry in '+check.retry+' s','Restoring readings','Starting high-rate streams'][check.radio];
 const status=Date.now()/1000-check.received>90?'Last contact '+at(check.received):state;
 el('pairedSummary').textContent='Pixel build '+check.build+' · '+status+' · '+
  (check.asOf?'Estimates from '+at(check.asOf):'Waiting for phone estimates');
 const rows=el('pairedRows');
 rows.replaceChildren();
 function row(...fields){
  const line=document.createElement('div');
  line.style.cssText='display:grid;grid-template-columns:52px 1fr 1fr;gap:6px;padding:7px 0;border-bottom:1px solid #87978b42';
  fields.forEach(x=>{const cell=document.createElement('span');cell.textContent=x;line.appendChild(cell)});
  rows.appendChild(line);
 }
 row('Date','Pixel · recovery','Mac sleep');
 for(const p of (check.days||[]).slice().reverse()){
  const m=history.find(x=>x.date===p.date)?.sleep;
  const reason=p.provisional?'unconfirmed':p.eligible?p.baselineNights+'/3 baseline':'insufficient data';
  row(p.date.slice(5),p.start?sleepSpan(p)+(p.macMotionMin?'*':'')+' · '+(p.recovery??reason):'—',
      m&&m.source!=='planned'?sleepSpan(m):'—');
  if(Array.isArray(p.episodes)){
   const phone=p.episodes.map(x=>sleepSpan(x)+' · '+x.restMin+'m asleep');
   const mac=(m?.episodes||[]).map(x=>sleepSpan(x)+(Number.isFinite(x.asleep)?' · '+x.asleep+'m sleep':''));
   if(phone.length||mac.length)row('Extra',phone.join(' · ')||'—',mac.join(' · ')||'—');
  }
 }
}
function renderNights(c,diagnostics){
 const history=[c.today,...(c.sleepHistory||[]).slice().reverse()];
 pairedNights(c,history);
 const list=el('sleepList');
 if(!history.some(d=>d.date===reviewedNight))reviewedNight=null;
 function show(){
  const target=reviewedNight||c.today.date;
  for(const btn of list.children)btn.setAttribute('aria-pressed',String(btn.dataset.date===target));
  const day=history.find(d=>d.date===target);
  renderNight(day.sleep,wakeDate.format(new Date(day.date+'T12:00Z')),diagnostics,
      diagnostics?.pixelRests?.get(target)||[],c.now);
 }
 const entries=history.map(({date,sleep:n})=>{
  const extra=(n.episodes||[]).map(x=>'<small>'+(x.kind==='nap'?'Nap':'Sleep')+' · '+sleepSpan(x)+'</small>').join('');
  const phone=diagnostics?.pixelRests?.get(date)||[];
  const phoneText=phone.length?'<small>Pixel · '+sleepTime(phone.reduce((sum,p)=>sum+p.restMin,0))+
   ' asleep'+(phone.length>1?' · '+phone.length+' sleeps':'')+'</small>':'';
  return '<button type="button" data-date="'+esc(date)+'" aria-controls="restSummary coachNight"><span>'+
   esc(wakeDate.format(new Date(date+'T12:00Z')))+phoneText+
   '<small>'+(phoneText?'Mac · ':'')+(n.source==='planned'?'No main sleep':sleepSpan(n))+'</small>'+extra+
   '</span><b>'+(Number.isFinite(sleepTotal(n))?sleepTime(sleepTotal(n)):'—')+'</b></button>';
 }).join('');
 if(entries!==list.lastEntries){
  list.innerHTML=entries;
  list.lastEntries=entries;
 }
 list.onclick=event=>{
  const btn=event.target.closest('button[data-date]');
  if(!btn)return;
  reviewedNight=btn.dataset.date===c.today.date?null:btn.dataset.date;
  show();
  if(el('restSummary').getBoundingClientRect().top<0)el('sleepPane').scrollIntoView({block:'start'});
 };
 show();
}
function renderNight(night,dateLabel,diagnostics,phone=[],reportAt){
 const observed=night.source!=='planned';
 const label=night.source==='logged'?'Logged rest':'Detected sleep';
 const episodes=night.episodes||[], total=sleepTotal(night);
 const awakeIn=x=>Array.isArray(x.stages)?x.stages.reduce((sum,[a,b,label])=>sum+(label==='Awake'?(b-a)/60:0),0):0;
 const extra=episodes.map(x=>{
  const detail=!x.complete&&x.asleep>0?sleepTime(x.asleep)+' estimated sleep · not enough data for stages':x.complete&&Number.isFinite(x.asleep)?sleepTime(x.asleep)+' estimated sleep · '+number(awakeIn(x))+' min awake'+
   ((x.end-x.start)/60>x.covered?' · '+number((x.end-x.start)/60-x.covered)+' min unclassified':''):
   'Insufficient coverage for a sleep estimate';
  return '<div class="rest-extra"><b>'+(x.kind==='nap'?'Nap':'Sleep')+' · '+sleepSpan(x)+(x.marked?' · your times':'')+'</b>'+
   sleepTime((x.end-x.start)/60)+' in total<small>'+detail+'</small></div>';
 }).join('');
 const localRest=phone.length?'<div class="sleep-summary"><small>'+esc(dateLabel)+' · Pixel</small><strong>'+
  sleepTime(phone.reduce((sum,p)=>sum+p.restMin,0))+' asleep</strong>'+
  phone.map(p=>'<small>'+sleepSpan(p)+' · '+p.restMin+' min asleep'+(p.provisional?' · provisional':'')+'</small>').join('')+
  (phone.some(p=>p.end>reportAt)?'<b>The saved Mac report predates this sleep. Sync on the same Wi-Fi for newer stages.</b>':'')+'</div>':'';
 el('restSummary').innerHTML=localRest+'<div class="sleep-summary"><small>'+
  (diagnostics?'Mac report · '+local(reportAt)+' · ':'')+esc(dateLabel)+' · '+
  (observed?label:'Automatic detection')+'</small>'+
  (extra&&Number.isFinite(total)?'<strong>'+sleepTime(total)+' estimated sleep</strong><small>'+
    (observed?'Day total · Main sleep below':'Naps only · Recovery needs a main sleep')+'</small>':'')+'<strong>'+
  (observed?sleepSpan(night):'No main sleep confirmed')+'</strong>'+
  (observed?'<b>'+(night.complete?sleepTime(night.asleep)+' estimated sleep':'Partial coverage')+
   ' · '+text(night.coveragePct,'%')+' classified</b>':'')+
  '<small>'+esc(night.reason||'')+(night.confidence?' · '+esc(night.confidence)+' support':'')+'</small>'+extra+'</div>';
 const shades={Awake:'#d69a4c',Light:'#7cccb4',Deep:'#0c6557',REM:'#8073b7'};
 const levels=['Awake','REM','Light','Deep'];
 const grid=[31,62,93].map(y=>'<line x1="0" y1="'+y+'" x2="100%" y2="'+y+'" stroke="#dce6de"/>').join('');
 function timeline(x,caption){
  const duration=x.end-x.start;
  const bars=(x.stages||[]).map(([a,b,label])=>{
   if(!(duration>0&&Number.isFinite(a)&&Number.isFinite(b)&&b>a&&levels.includes(label)))return '';
   return '<rect x="'+100*(a-x.start)/duration+'%" y="'+(levels.indexOf(label)*31+4)+'" height="23" width="'+100*(b-a)/duration+'%" fill="'+shades[label]+'"><title>'+label+' · '+local(a)+'–'+local(b)+'</title></rect>';
  }).join('');
  if(!bars)return '';
  const ticks=Array.from({length:5},(_,i)=>'<small>'+local(x.start+i*duration/4)+'</small>').join('');
  return (caption?'<h4>'+caption+' · '+sleepSpan(x)+'</h4>':'')+
   '<div class="sleep-plot"><div class="sleep-key">'+levels.map(k=>'<span>'+k+'</span>').join('')+
   '</div><svg role="img" aria-label="Estimated sleep timeline">'+grid+bars+'</svg></div>'+
   '<div class="sleep-ticks">'+ticks+'</div>';
 }
 const segments=observed?timeline(night,extra?'Main sleep':''):'';
 const more=episodes.map(x=>timeline(x,x.kind==='nap'?'Nap':'Sleep')).join('');
 el('coachNight').innerHTML=(segments||(more?'':note(observed?'Waiting for enough pulse data to draw the night.':'Waiting for a rest with enough coverage.')))+
  (segments?
  Object.entries(shades).map(([k,col])=>'<div class="row detail"><span>'+dot(col)+k+'</span><b>'+text(night.covered?night.minutes[k]:null,' min')+(night.covered?' · '+Math.round(100*night.minutes[k]/night.covered)+'%':'')+'</b></div>').join(''):'')+
  more+note((segments?(night.motionCoveragePct?'Wrist pulse & motion smoothing · ':'Wrist pulse smoothing · ')+number(night.covered)+' min classified in the main sleep. Gray areas have missing or conflicting signals. ':'')+
   (diagnostics?'':'Paired coverage counts seconds with matching high-rate frames. Pulse can support stage estimates when waveforms are missing. ')+
   'This experimental model used training data from a different device. Accuracy on this strap is unknown. The beat interval model runs independently.');
}
function render(c, diagnostics=null){
 snapshot=c;daily.hidden=false;
 if(c.zone){useZone(c.zone);const at=el('wakeZone');if(at)at.textContent=place()}
 const openToday=i=>{
  if(i===1){reviewedNight=null;renderNights(c,diagnostics)}
  navigateCoach(i);
 };
 const d=c.today, night=d.sleep, tr=d.training, v=c.current;
 el('dayStamp').textContent=d.date+' · '+place()+' · '+(diagnostics?local(c.now):fixed?'offline':'updated '+local(c.now));
 const recCol=d.recovery==null?'#176f5e':d.recovery>=67?'#14825c':d.recovery>=34?'#d49b38':'#c8524a';
 const strCol=c.stress==null?'#246e63':c.stress<1.2?'#14825c':c.stress<2.1?'#d49b38':'#c8524a';
 const progress=d.recoveryNextNights;
 const pending=progress>=3?'Baseline ready':d.recoveryEligible?'Building baseline':'Pending';
 const recovery=d.recovery==null?pending:text(d.recovery);
 const reason=d.recoveryReason||(!night.complete?'Needs sleep coverage':'Needs three earlier nights with all vitals.');
 const sleepGoal=night.totalPerformance??night.performance;
 el('coachScores').innerHTML=tile('Recovery estimate',recovery,d.recovery==null?reason:d.recoverySource==='Pixel'?'Pixel · out of 100':d.recoverySource==='Mac'?'Mac fallback · out of 100':'Out of 100',d.recovery,recCol,'recovery')+
  tile('Sleep goal',text(sleepGoal,'%'),Number.isFinite(sleepTotal(night))?number(sleepTotal(night))+' min estimated':'Awaiting coverage',sleepGoal,'#7c5ce0','asleep')+
  tile('Cardio strain',text(tr.cardio),number(tr.observed/60)+' min observed',tr.cardio,'#d4922a','cardio')+
  tile('Stress estimate',text(c.stress),c.stress==null?(v.stressReason||'Needs quiet periods'):'Quiet periods · out of 3',c.stress==null?null:c.stress*100/3,strCol,'stress');
 for(const node of el('coachScores').querySelectorAll('[data-open-metric]')){
  const key=node.dataset.openMetric;
  const open=()=>key==='stress'?navigateCoach(3):openMetricSheet(key,c);
  node.onclick=open;
  node.onkeydown=ev=>{if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();open()}};
 }
 const briefEl=el('coachBrief'), ins=c.insights;
 if(briefEl){
  briefEl.hidden=!(ins&&ins.headline);
  if(!briefEl.hidden){
   const chips=[];
   if(Array.isArray(ins.targetCardio))chips.push('<span class="brief-chip">Cardio target '+esc(ins.targetCardio[0]+'–'+ins.targetCardio[1])+'</span>');
   if(c.activity&&Number.isFinite(c.activity.activeMin))chips.push('<span class="brief-chip">'+esc(number(c.activity.activeMin))+' min active · IMU</span>');
   const hubMap={today:0,sleep:1,fitness:2,vitals:0};
   briefEl.innerHTML='<div class="brief-head"><span class="brief-kicker"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2l2.4 7.6L22 12l-7.6 2.4L12 22l-2.4-7.6L2 12l7.6-2.4z"/></svg>Daily coach brief</span><div class="brief-chips">'+chips.join('')+'</div></div>'+
    '<p class="brief-headline">'+esc(ins.headline)+'</p>'+
    (Array.isArray(ins.cards)&&ins.cards.length?'<div class="brief-cards">'+ins.cards.map(card=>
     '<button type="button" class="brief-card" data-tone="'+esc(card.tone||'steady')+'" data-hub="'+esc(card.hub||'today')+'">'+
     '<div class="bc-top"><span>'+esc(card.kicker)+'</span><span class="bc-val">'+esc(card.value)+'</span></div>'+
     '<strong>'+esc(card.title)+'</strong><small>'+esc(card.detail)+'</small></button>').join('')+'</div>':'');
   for(const btn of briefEl.querySelectorAll('.brief-card')){
    btn.onclick=()=>openToday(hubMap[btn.dataset.hub]??0);
   }
  }
 }
 const rangesEl=el('healthRanges'), bMap=c.baselines;
 if(rangesEl){
  const spec=[['hrv','HRV',' ms'],['rhr','Resting HR',' bpm'],['resp','Breathing',' / min'],['asleep','Sleep',' min'],['cardio','Cardio load',''],['activeMin','Active motion · IMU',' min']];
  const entries=bMap?spec.filter(([k])=>bMap[k]):[];
  rangesEl.hidden=!entries.length;
  if(entries.length){
   const fmtR=(v,u)=>v==null?'—':u===' min'&&v>=60?Math.floor(v/60)+'h '+Math.floor(v%60)+'m':number(v)+u;
   rangesEl.innerHTML='<h4>Personal health ranges <small>Tap any metric to inspect</small></h4>'+entries.map(([k,lbl,u])=>{
    const b=bMap[k], spanV=Math.max(1,(b.hi-b.lo)*2.2);
    const minS=b.lo-spanV*.3, maxS=b.hi+spanV*.3;
    const pos=val=>Math.max(4,Math.min(96,100*(val-minS)/Math.max(1e-6,maxS-minS)));
    const bLeft=pos(b.lo), bRight=pos(b.hi);
    const dotPos=b.current!=null?pos(b.current):null;
    const isOut=b.status&&b.status!=='in';
    const tag=!b.status?'':b.status==='in'?'In range':b.status==='high'?'Above':'Below';
    return '<div class="rng-row" data-open-metric="'+esc(k)+'" tabindex="0" role="button">'+
     '<div class="rng-lbl"><b>'+esc(lbl)+'</b><small>'+esc(fmtR(b.lo,u)+'–'+fmtR(b.hi,u))+'</small></div>'+
     '<div class="rng-track"><div class="rng-band" style="left:'+bLeft.toFixed(1)+'%;width:'+Math.max(8,bRight-bLeft).toFixed(1)+'%"></div>'+
     (dotPos!=null?'<div class="rng-dot'+(isOut?' out':'')+'" style="left:'+dotPos.toFixed(1)+'%"></div>':'')+'</div>'+
     '<div class="rng-val"><b>'+esc(fmtR(b.current,u))+'</b>'+(tag?'<span class="rng-pill'+(isOut?' out':'')+'">'+esc(tag)+'</span>':'')+'</div></div>';
   }).join('');
   for(const rowNode of rangesEl.querySelectorAll('[data-open-metric]')){
    const open=()=>openMetricSheet(rowNode.dataset.openMetric,c);
    rowNode.onclick=open;
    rowNode.onkeydown=ev=>{if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();open()}};
   }
  }
 }
 const alerts=el('coachAlerts');alerts.hidden=!d.alerts.length;alerts.className='warning';alerts.textContent=d.alerts.join(' · ');
 const observed=night.source!=='planned';
 const src=observed?(night.source==='logged'?'Logged rest':'Detected rest')+' · '+local(night.start)+'–'+local(night.end):'Main sleep pending';
 const band=el('nightBand'), raw=observed?night.rawCoverage:c.recentCoverage;
 band.hidden=!night.source;
 const rawLabel=raw&&raw.total>0?number(raw.seconds*100/raw.total)+(diagnostics?'% covered':'% paired'):'Awaiting samples';
 const gapTime=Number.isFinite(raw?.gapStart)&&raw.longestGap>=60?
    ' ('+local(raw.gapStart)+'–'+local(raw.gapStart+raw.longestGap)+')':'';
 const gapLabel=raw?.longestGap<60?raw.longestGap+' s':raw?number(raw.longestGap/60)+' min':'';
 const binTime=i=>local((raw.start??night.start)+Math.ceil(i*raw.total/raw.bins.length));
 const rawStrip=raw&&Array.isArray(raw.bins)?'<div class="signal-strip" role="img" aria-label="Paired high-rate signal coverage · '+rawLabel+'">'+
   raw.bins.slice(0,48).map((p,i)=>'<i title="'+binTime(i)+'–'+binTime(i+1)+' · '+number(p)+'% paired" style="background:rgba(13,111,88,'+
     (Number.isFinite(p)?Math.min(1,.08+.0092*Math.max(0,p)):.08)+')"></i>').join('')+'</div>':'';
 const support='<small>'+esc(night.reason||'')+(night.confidence?' · '+esc(night.confidence)+' support':'')+'</small>';
 const coverage='<small>'+text(night.coveragePct,'%')+' classified · '+text(night.motionCoveragePct,'%')+' in usable pulse + motion windows</small>';
 const paired='<div><div class="night-detail"><strong>Motion + optical'+(observed?'':' · recent hour')+'</strong><span>'+rawLabel+'</span></div>'+rawStrip+
   (raw?'<small>'+number(raw.seconds/60)+' of '+number(raw.total/60)+' min · longest gap '+gapLabel+gapTime+'</small>':'')+'</div>';
 band.innerHTML='<div><b>'+src+'</b>'+
   (diagnostics?'':support+(observed?coverage:''))+
   '<button class="night-link" type="button">View sleep timeline →</button></div>'+(diagnostics?'':paired);
 if(diagnostics){
  diagnostics.night.hidden=band.hidden;
  const interval=raw && Number.isFinite(raw.start) && raw.total>0 ?
   local(raw.start)+'–'+local(raw.start+raw.total)+' '+place() :
   (observed?local(night.start)+'–'+local(night.end)+' '+place():'Recent hour');
  diagnostics.night.innerHTML='<h2>Sensor coverage · Mac report</h2><small>'+esc(d.date)+' · '+
   interval+' · '+(observed?'Main sleep':'Recent hour')+
   '</small>'+paired+'<small>Coverage counts seconds with matching motion and optical packets. See Strap status for live Pixel readings.</small>'+
   (observed?coverage+support:'');
 }
 band.querySelector('button').onclick=()=>openToday(1);
 const ev=data?.evidence,thermal=ev?.thermal;
 const drv=d.recoveryDrivers;
 let driverHtml='';
 if(drv&&Object.keys(drv).length){
  const items=[['HRV',drv.hrv,' ms'],['Resting HR',drv.rhr,' bpm'],['Respiration',drv.resp,' / min'],
   ['Sleep',drv.rest,' min'],
   ['Sleep goal',drv.sleep!=null?{delta:drv.sleep,impact:(drv.sleep-75)/25}:null,'%']];
  const rowsHtml=items.filter(([,val])=>val!=null).map(([label,val,kind])=>{
   const impact=typeof val==='object'?val.impact:val;
   const delta=typeof val==='object'?val.delta:null;
   const legacyZ=delta==null&&typeof val==='object'&&val.z!=null?val.z:null;
   const clamped=Math.max(-2.5,Math.min(2.5,impact));
   const pct=Math.abs(clamped)/2.5*50;
   const left=clamped>=0?50:50-pct;
   const col=impact===0?'var(--m3-dim,#526862)':impact>0?'var(--m3-good-ink,#198763)':'var(--m3-warn-ink,#ad511f)';
   const arrow=impact===0?'–':impact>0?'↑':'↓';
   const lbl=delta!=null?(kind!=='%'&&delta>0?'+':'')+number(delta)+kind+' ':
    legacyZ!=null?(legacyZ>0?'+':'')+legacyZ.toFixed(1)+'σ ':'';
   return '<div class="drv-row"><span>'+esc(label)+'</span><div class="drv-track"><div class="drv-fill" style="left:'+left.toFixed(1)+'%;width:'+pct.toFixed(1)+'%;background:'+col+'"></div></div><b style="text-align:right;color:'+col+'">'+esc(lbl+arrow)+'</b></div>';
  }).join('');
  if(rowsHtml)driverHtml='<div class="drivers"><b>Recovery drivers</b>'+rowsHtml+'<small>'+(drv.rest?'Pixel changes from the median of qualifying nights in the previous 21 days. Sleep includes naps.':'Vitals show changes from the median of qualifying nights in the previous 21 days. Sleep shows the percentage of your goal reached, naps included.')+' Arrows show how each contributes to the score.</small></div>';
 }
 const rhythm=c.opticalRhythm==null?'':detail('Optical rhythm · candidate',text(c.opticalRhythm,' / min'));
 const temperature=detail('Thermal signal · uncalibrated',thermal?.samples?thermal.lo+'–'+thermal.hi+' counts':'No counts');
 const sampling=v.seconds+' of 300 pulse seconds · '+v.pairs+' accepted beat pairs.';
 if(diagnostics)diagnostics.signals.innerHTML=rhythm+temperature+note(sampling+' Raw optics do not establish blood oxygen.');
 el('coachVitals').innerHTML=driverHtml+detail('Pulse · 5 min median',text(v.hr,' bpm'))+
  detail('Last valid RR',v.lastRR?text(v.lastRR.ms,' ms')+' · '+local(v.lastRR.t):'None in 24 h')+
  detail('5 min HRV · filtered RMSSD',v.hrv==null?(v.hrvReason||'Waiting for beats'):text(v.hrv,' ms'))+
  detail('Resting heart rate',text(d.rhr,' bpm'))+
  detail('Respiration · estimated',text(v.resp,' / min'))+
  (diagnostics?'':rhythm)+
  detail('Night HRV',text(d.hrv,' ms'))+detail('Night respiration',text(d.resp,' / min'))+
  (diagnostics?'':temperature)+
  detail('SpO₂ · manual entry only',text(c.oxygen,'%'))+
  (c.referenceBreaths!=null?detail('Respiration · manual',text(c.referenceBreaths,' / min')):'')+
  note(diagnostics?'Respiration requires a consistent spectral peak.':sampling+' Respiration requires a consistent spectral peak. Raw optics do not establish blood oxygen.');
 dayLens(el('coachHistory'),mergeHistoryDays(c));
 const trendRows=c.trend.map(([date,...scores])=>[date.slice(-2),...scores]);
 el('coachTrend').innerHTML=chart(trendRows,100,['Recovery estimate','Cardio strain'],['#176f5e','#d39e47'])+
  note('Recovery needs three earlier qualifying nights in 21 days. '+(d.recoverySource==='Pixel'?'Pixel compares sleep, resting pulse, HRV and breathing against your own typical values.':'The Mac estimate includes sleep goal performance, resting pulse, HRV and breathing.'));
 bindBarScrub('coachTrend',trendRows,['Recovery','Cardio strain']);
 renderNights(c,diagnostics);
 el('coachPlan').innerHTML=detail('Suggested bedtime',local(c.bedtime))+detail('Target wake time',local(c.wake))+
  detail('Time reserved',number((c.wake-c.bedtime)/60)+' min')+note('Your goal and recent shortfall guide this suggestion. Detection runs all day, independent of the plan. Saving a plan never arms an alarm.');
 const zTotal=tr.zones.reduce((a,b)=>a+b,0)||1;
 const zStack='<div class="zstack" role="img" aria-label="Heart rate zone distribution">'+tr.zones.map((n,i)=>n?'<span style="width:'+(100*n/zTotal).toFixed(2)+'%;background:'+colors[i]+'" title="'+(i?'Z'+i:'Rest')+': '+number(n/60)+' min"></span>':'').join('')+'</div>';
 el('coachZones').innerHTML=zStack+tr.zones.map((n,i)=>'<div class="row detail"><span>'+dot(colors[i])+(i?'Z'+i+' · '+c.thresholds[i-1]+(i<5?'–'+(c.thresholds[i]-1):'+'):'Below '+c.thresholds[0])+' bpm</span><b>'+number(n/60)+' min'+(tr.observed?' · '+Math.round(100*n/zTotal)+'%':'')+'</b></div>').join('')+
  note('Observed seconds only. Cardio strain weights time at higher intensities. Edit zone thresholds in Personal patterns.');
 el('coachFitness').innerHTML=(c.activity&&Number.isFinite(c.activity.activeMin)?detail('Active motion · IMU estimate',number(c.activity.activeMin)+' min ('+number(c.activity.vigorousMin)+' vigorous)'):'')+
  detail('Heart rate reserve load',text(tr.reserveLoad,' min'))+
  note('Equivalent minutes at full heart rate reserve. Needs a measured maximum, sufficient quiet night data and at least ten minutes of pulse.')+
  detail(d.vo2Estimated?'VO₂ max · ratio estimate':'VO₂ max · logged',text(d.vo2,' ml/kg/min'))+note('Ratio estimate requires your measured maximum and a quiet overnight pulse. Limited transfer beyond the original study population.');
 el('coachSessions').innerHTML=detail('Muscular strain · 0–100',text(tr.muscle))+detail('Sets · repetitions',tr.sets+' · '+tr.reps)+
  detail('External volume',text(tr.kg,' kg'))+
  c.sessions.map(s=>detail(s.name,number(s.minutes)+' min'+(s.sets?' · '+s.sets+' × '+s.reps+' @ '+s.kg+' kg':''))).join('')+
  note('Muscular strain estimates effort from logged repetitions and perceived intensity. External volume uses sets × reps × weight.');
 const [points,activeSet]=stressSeries(c);
 el('coachStress').innerHTML=chart(points,3,['Quiet periods'],['#246e63'],activeSet)+
  note('Five-minute windows compare pulse and HRV with earlier quiet periods. Physical activity (light ticks) and missing data leave gaps. This is a physiological proxy, independent of how you feel.');
 bindBarScrub('coachStress',points,['Stress'],activeSet);
 el('coachWeek').innerHTML=weekView(c);
}
function weekView(c){
 const w=c.weekProgress;
 let preview='';
 if(w){
  const duration=min=>{
   const rounded=Math.round(min);
   if(min>0&&!rounded)return '<1 min';
   return rounded<60?rounded+' min':Math.floor(rounded/60)+'h '+rounded%60+'m';
  };
  const card=(label,value,n,period='day')=>n?'<div><small>'+label+'</small><b>'+esc(value)+
   '</b><small>'+number(n)+' '+period+(n===1?'':'s')+'</small></div>':'';
  const cards=card('Pulse recorded',duration(w.pulseSeconds/60),w.pulseDays)+
   card('Active motion',duration(w.activeMin),w.motionDays)+
   card('Median sleep',duration(w.asleep),w.nights,'night')+
   card('Median resting HR',text(w.rhr,' bpm'),w.rhrDays);
  preview='<h3>Last 7 days · including today</h3>'+(cards?
   '<div class="week-preview">'+cards+'</div>':
   note('No recent pulse or movement readings yet. Recorded time will appear here as it arrives.'));
 }
 const cell=(value,count,required)=>{
  if(value!=null||count==null||!required)return text(value);
  return '<small class="week-pending">'+number(count)+' / '+number(required)+'</small>';
 };
 return preview+'<h3>Weekly comparison</h3>'+
  note('Latest covers the seven days through yesterday. Prior covers the seven days before that.'+
   (w?' Fractions show qualifying days or nights out of the minimum needed. Zone totals count days with at least 8 hours of pulse.':''))+
  '<table><thead><tr><th>Measure</th><th>Prior</th><th>Latest</th><th>Change</th></tr></thead><tbody>'+
  c.week.map(row=>{
   let diff='—';
   if(row.current!=null&&row.previous!=null){
    const dVal=row.current-row.previous;
    const cls=dVal===0?'':dVal>0?' up':' dn';
    diff='<span class="delta'+cls+'">'+(dVal>0?'+':'')+number(dVal)+'</span>';
   }
   return '<tr><td>'+esc(row.name)+' <small>'+esc(row.unit)+'</small></td><td>'+
    cell(row.previous,row.previousCount,row.required)+'</td><td>'+
    cell(row.current,row.currentCount,row.required)+'</td><td>'+diff+'</td></tr>';
  }).join('')+
  '</tbody></table>'+note('Change requires both periods. Missing days can distort totals. Steps, strength and lean mass come from your log. VO₂ max can be logged or estimated.');
}
/*/phone*/function loadControls(c){
 if(!loaded){
  el('planWake').value=local(c.wake);el('planGoal').value=c.today.sleep.goal;
  el('maxHR').value=c.measuredMax??'';loaded=true;
 }
}
async function request(path,payload){
 const headers={Authorization:'Bearer '+token,'Content-Type':'application/json'};
 const r=await fetch('/api/'+path,{headers,method:payload?'POST':'GET',body:payload?JSON.stringify(payload):undefined});
 if(!r.ok)throw Error(r.status===409?'Conflict or strap unavailable. Refresh before retrying.':'Check your inputs and connection.');
 return r.json();
}
async function loadDay(){
 if(inFlight||fixed)return;
 inFlight=true;
 try{const c=await request('coach');render(c);loadControls(c);await alarmState()}
 catch(e){daily.hidden=false;msg.textContent=e.message}
 finally{inFlight=false}
}
async function alarmState(){
 const result=await request('alarm');
 el('alarmInfo').textContent=(result.status||'Alarm control unavailable')+(result.when?' · '+dt(result.when):'');
 if(result.pending)setTimeout(()=>alarmState().catch(()=>{el('alarmInfo').textContent='Alarm state unknown'}),3000);
}
function bind(id,action){
 el(id).onsubmit=async e=>{
  e.preventDefault();const button=e.target.querySelector('button:not([type=button])');button.disabled=true;
  try{await action();await loadDay()}catch(error){msg.textContent=error.message}finally{button.disabled=false}
 };
}
async function update(key,change){
 const current=(await request('logbook'))[key]||{rev:0,value:{}};
 change(current.value);
 await request('logbook',{key,rev:current.rev,value:current.value});msg.textContent='Saved locally';
}
/*phone:breath*/let breathing=0;
function endBreath(){
 clearInterval(breathing);breathing=0;el('breathDisc').style.transform='scale(.62)';
 el('breathWord').textContent='Ready';el('breathStart').textContent='Start two minutes';el('breathLeft').textContent='4 s in · 6 s out';
}
el('breathStart').onclick=()=>{
 if(breathing){endBreath();return}
 const start=performance.now();el('breathStart').textContent='Stop';
 const tick=()=>{
  const seconds=(performance.now()-start)/1000,part=seconds%10;
  if(seconds>=120){endBreath();el('breathWord').textContent='Complete';return}
  el('breathWord').textContent=part<4?'Breathe in':'Breathe out';
  el('breathLeft').textContent=Math.ceil(120-seconds)+' s remaining';
  if(!matchMedia('(prefers-reduced-motion: reduce)').matches)
   el('breathDisc').style.transform='scale('+(.62+.38*(part<4?part/4:(10-part)/6))+')';
 };
 breathing=setInterval(tick,80);tick();
};
/*/phone*/if(fixed){if(portableData.coach)render(portableData.coach);return}
let counter=null;
window.setMotion=row=>{
 if(!counter||row.t<counter.start||!row.wave)return;
 const c=counter;
 if(row.t-c.last>2){c.axis=null;c.dir=0;c.interrupted=true}
 c.last=row.t;
 for(let i=0;i<100;i+=5){
  const rates=['wx','wy','wz'].map(k=>row.wave[k].slice(i,i+5).reduce((a,b)=>a+b,0)/5);
  if(!c.axis){
   const axis=rates.map(Math.abs).indexOf(Math.max(...rates.map(Math.abs)));
   if(Math.abs(rates[axis])<40)continue;
   c.axis=axis+1;c.sign=Math.sign(rates[axis]);
  }
  const value=rates[c.axis-1]*c.sign,t=row.t+i/104;
  if(value>35)c.dir=1;
  if(value< -35&&c.dir===1){
   if(t-c.at>.65){c.reps++;c.at=t}
   c.dir=0;
  }
 }
 el('setHint').textContent=c.reps+' motion cycles · '+(c.interrupted?'signal gap · ':'')+'check before logging';
};
el('repcounter').onclick=()=>{
 if(!counter){
  const start=Date.now()/1000;
  counter={start,last:start,axis:null,at:0,dir:0,reps:0};
  el('setHint').textContent='Counting wrist rotation cycles. Keep this tab visible.';
  el('repcounter').textContent='Finish set';
 }else{
  el('sets').value=1;el('reps').value=counter.reps||'';
  if(!el('duration').value)el('duration').value=Math.max(1,Math.round((Date.now()/1000-counter.start)/60));
  el('setHint').textContent=counter.reps?'Check the motion count and enter the load.':'No cycles detected. Enter reps manually.';
  counter=null;el('repcounter').textContent='Count a set';
 }
};
bind('workout',async()=>{
 if(counter)throw Error('Finish the set first.');
 const s={name:el('activity').value.trim(),minutes:+el('duration').value,effort:+el('effort').value};
 for(const [key,id] of [['sets','sets'],['reps','reps'],['kg','weight']])if(el(id).value!=='')s[key]=+el(id).value;
 await update(snapshot.today.date,v=>{v.sessions=[...(v.sessions||[]),s]});
 el('workout').reset();
});
bind('sleepPlan',()=>update('settings',v=>{v.alarm=el('planWake').value;v.restGoal=+el('planGoal').value}));
bind('hrForm',()=>update('settings',v=>{if(el('maxHR').value)v.maxHR=+el('maxHR').value;else delete v.maxHR}));
bind('wakeForm',async()=>{
 const when=Math.floor(new Date(el('wakeTime').value).getTime()/1000);
 if(!confirm('Replace the strap alarm with '+dt(when)+'?'))return;
 await request('alarm',{action:'set',when});msg.textContent='Requested. Check readback below the alarm controls.';
});
el('disableAlarm').onclick=async()=>{
 if(!confirm('Disable the existing alarm on this strap?'))return;
 try{await request('alarm',{action:'disable',when:null});await alarmState()}catch(e){msg.textContent=e.message}
};
loadDay();setInterval(()=>{if(!document.hidden)loadDay()},30000);
})();
