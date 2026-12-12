// Local calculations shared by the connected dashboard and standalone HTML.
const defaults={restGoal:480,weekly:150,movement:10,quiet:15,zone1:100,zone2:120,zone3:140,zone4:160,zone5:180,alarm:'07:00'};
const zcolors=['#becbc4','#5ba8a2','#207769','#e3ac47','#da7747','#943d52'];
let book={},prefs={},stats=[],trend='pulse',control='',future=30,scenario=2;
const formRanges={
 lean:['Lean mass · %',1,100],
 steps:['Steps',0,200000],weight:['Weight · kg',1,600],oxy:['SpO₂ (manual) · %',1,100],systolic:['Systolic · mmHg',1,400],diastolic:['Diastolic · mmHg',1,300],breaths:['Breaths / min',1,100],vo2:['VO₂ max · ml/kg/min',1,150],nap:['Nap · min',0,720],mood:['Mood · 1–5',1,5],stress:['Self-rated stress · 1–5',1,5],energy:['Energy · 1–5',1,5],awake:['Awake in bed · min',0,1440],water:['Water · ml',0,30000],calories:['Food · kcal',0,30000],protein:['Protein · g',0,1000],cycle:['Cycle day',1,365]
};
const sessionFields={minutes:['Duration · min',1,1440],effort:['Effort · 1–10',1,10],km:['Distance · km',0,2000],sets:['Sets',1,1000],reps:['Reps per set',1,1000],kg:['Weight · kg',0,1500]};
const prefFields={restGoal:['Rest goal · min',240,840],weekly:['Z1+ weekly min',5,4000],movement:['Active hours goal',1,24],quiet:['Quiet limit · mg',1,1000]};
for(let i=1;i<=5;i++)prefFields['zone'+i]=['Zone '+i+' starts · bpm',29+i,244+i];
const metrics={tcxMinutes:['TCX time','min'],tcxKm:['TCX distance','km'],pulse:['Overnight pulse','bpm'],variability:['Overnight RMSSD','ms'],thermal:['Thermal signal · uncalibrated','counts'],rest:['Rest window','min'],active:['Z1+ time','min'],load:['Pulse load','points'],busy:['Movement hours','h'],rpe:['Session load','points'],volume:['Strength volume','kg'],distance:['Workout distance','km'],...Object.fromEntries(Object.entries(formRanges).map(([k,[v]])=>[k,v.split(' · ')]))};
const total=a=>a.reduce((x,y)=>x+y,0);
const hm=m=>N(m)?Math.floor(Math.round(m)/60)+'h '+Math.round(m)%60+'m':'—';
const minute=s=>Number(s.slice(0,2))*60+Number(s.slice(-2));
function hours(m){if(!N(m))return '—';m=((Math.round(m)%1440)+1440)%1440;return String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0')}
const prior=(i,n)=>stats.slice(Math.max(0,i-n),i);
const entry=i=>book[days[i]?.date]?.value||{};
const pulseAt=(b,q=quality)=>b&&b[7]>=q&&N(b[2])?b[2]:null;
const zones=()=>[1,2,3,4,5].map(i=>prefs['zone'+i]);
const level=hr=>zones().filter(t=>hr>=t).length;
const calcVol=s=>N(s.kg)?s.kg*s.reps*s.sets:null;
const sessionSum=(a,fn)=>{let v=values(a.map(fn));return v.length?total(v):null};
function restoreBook(){
 book={...db.book};
 if(embedded){
   try{let k=localStorage.getItem(bookKey());if(k)book={...book,...JSON.parse(k)}}catch{sessionOnly=true}
 }
 prefs={...defaults,...book.settings?.value};
}
function bookKey(){return storeKey()+'.entries.'+(db.bookVersion||'v4')}
function restWindow(i,pref=prefs,q=quality){
 const prev=days[i-1],d=days[i],e=entry(i),manual=!!(e.bed&&e.wake);
 if(d.length!==288||d.excluded)return null;
 const at=j=>j<0?prev?.slots[j+288]:d.slots[j];
 const good=j=>N(pulseAt(at(j),q))&&N(at(j)?.[4]);
 const quiet=j=>good(j)&&at(j)[4]<=pref.quiet;
 let start,end;
 if(manual){
   start=minute(e.bed);end=minute(e.wake);
   if(start>=end)start-=1440;
   if(start<0&&(prev?.length!==288||prev.excluded))return null
 }else{
   if(prev?.length!==288||prev.excluded)return null;
   // Count a run only when both transitions are observed, with at most two nonquiet slots in a row.
   let best=0;
   for(let j=-48;j<144;){
     if(!quiet(j)){j++;continue}
     let a=j,last=j,n=0;
     while(j<144&&j-last<=3){if(quiet(j)){last=j;n++}j++}
     let span=last+1-a;
     if(span>=36&&span<=168&&n/span>=.8&&a>-48&&last<143&&last>=0&&good(a-1)&&good(last+1)&&n>best){
       start=a*5;end=(last+1)*5;best=n
     }
   }
   if(!N(start))return null
 }
 let v=[];
 for(let j=Math.ceil(start/5);j<Math.floor(end/5);j++)v.push(at(j));
 const count=v.length,usable=v.filter(b=>N(pulseAt(b,q))),motion=usable.filter(b=>N(b[4]));
 const adequate=x=>x.length>=Math.max(12,Math.ceil(.7*count));
 let rr=values(usable.map(b=>b[3])),heat=values(usable.map(b=>b[5])),breaks=0,on=false;
 for(let b of v){let busy=N(pulseAt(b,q))&&b[4]>pref.quiet;if(busy&&!on)breaks++;on=busy}
 return {manual,start,end,raw:end-start,rest:manual&&N(e.awake)?Math.max(0,end-start-e.awake):end-start,
   pulse:adequate(usable)?med(usable.map(b=>b[2])):null,
   variability:adequate(usable)&&rr.length>=Math.max(12,.4*count)?med(rr):null,
   thermal:adequate(heat)?med(heat):null,breaks:adequate(motion)?breaks:null,rr:rr.length,usable:usable.length,count}
}
function training(d,q=quality){
 let z=[0,0,0,0,0,0],bouts=[],movement=new Map(),seq=[],prev=null;
 function flush(){if(seq.length>=3)bouts.push({slot:seq[0][1],minutes:seq.length*5,hr:med(seq.map(b=>b[2])),peak:Math.max(...seq.map(b=>b[2]))});seq=[]}
 for(let b of d.bins){
   let hr=pulseAt(b,q),l=N(hr)?level(hr):-1;
   if(l>=0)z[l]+=5;
   if(N(b[4])&&b[4]>prefs.quiet){
     let h=Math.floor(b[1]/12);movement.set(h,(movement.get(h)||0)+1)
   }
   if(l<1||prev!==b[0]-300)flush();
   if(l>=1)seq.push(b);
   prev=b[0]
 }
 flush();
 let mins=total(z),load=total(z.map((m,i)=>m*i)),full=mins>=.8*d.length*5;
 return {z,bouts,mins,partial:load,full,active:mins?mins-z[0]:null,load:full?load:null,
  busy:d.bins.some(b=>N(b[4]))?[...movement.values()].filter(x=>x>=2).length:null}
}
function summarizeDay(d,i){
 let e=entry(i),s=e.sessions||[],n=restWindow(i);
 let foreign=imported(i);
 return {...foreign.v,...e,tcxMinutes:sessionSum(foreign.workouts,x=>x.seconds/60),tcxKm:sessionSum(foreign.workouts,x=>x.km),...training(d),night:n,pulse:n?.pulse??null,variability:n?.variability??null,thermal:n?.thermal??null,rest:n?.rest??null,
   volume:sessionSum(s,calcVol),rpe:sessionSum(s,x=>x.minutes*x.effort),distance:sessionSum(s,x=>x.km)}
}
function baseline(i,k){
 const a=values(prior(i,28).map(r=>r[k])),x=stats[i][k];
 if(a.length<7||!N(x))return {n:a.length,x};
 let m=med(a);return {n:a.length,x,m,d:x-m,low:quant(a,.1),high:quant(a,.9)}
}
function block(i,k,n,minCount=n){
 if(i<0)return {n:0,sum:null,mean:null};
 let a=values(stats.slice(Math.max(0,i+1-n),i+1).map(s=>s[k]));
 return {n:a.length,sum:a.length>=minCount?total(a):null,mean:a.length>=minCount?avg(a):null}
}
function weekly(i){
 let a=block(i,'load',7),b=block(i-7,'load',28,24);
 return {a,b,change:N(a.mean)&&b.mean>0?100*(a.mean/b.mean-1):null}
}
function weeklyGaps(i){
 let span=prior(i+1,7),r=values(span.map(s=>s.rest));
 return r.length===7?total(r.map(v=>Math.max(0,prefs.restGoal-v))):null
}
function recentChart(k,i=index,n=35){
 let first=Math.max(0,i+1-n),a=stats.slice(first,Math.max(0,i+1)).map(s=>s[k]);
 if(a.length<2||!values(a).length)return empty('More recorded days are needed for this trend.');
 let [name,unit='']=metrics[k];
 return graph('trend-'+k,[{a,name,color:'#08776d'}],{label:j=>dayName(days[first+j].date),unit,name,h:178})
}
const panel=(title,body,eyebrow='')=>'<section class="panel">'+(eyebrow?cap(eyebrow):'')+'<h2>'+title+'</h2>'+body+'</section>';
const big=(x,u='')=>'<div class="num">'+x+' <em>'+u+'</em></div>';
const hint=t=>'<p class="hint">'+t+'</p>';
const table=(heads,rows)=>'<div class="scroll"><table><thead><tr>'+heads.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
function ribbon(i,k){
 let {x,n,m,d,low,high}=baseline(i,k),[name,unit='']=metrics[k];
 return [name,fmt(x)+' '+unit,N(d)?delta(d):'—',N(m)?fmt(low)+' – '+fmt(high):'—',n,N(m)?x<low?'Below':x>high?'Above':'Within':'Pending']
}
function goals(s,w){
 let a=[[s.rest,prefs.restGoal,'Overnight rest','min','#b5dded'],[s.busy,prefs.movement,'Movement hours','h','#ffc073'],[w.sum,prefs.weekly,'Z1+ · last 7 days','min','#8de7bb']];
 let circles=a.map(([v,g,,,color],i)=>{
    let r=86-i*20;
    return '<circle cx="105" cy="105" r="'+r+'" fill="none" stroke="#295552" stroke-width="14"/>'+(N(v)?'<circle cx="105" cy="105" r="'+r+'" fill="none" stroke="'+color+'" stroke-width="14" pathLength="100" stroke-dasharray="'+Math.min(100,v/g*100)+' 100" transform="rotate(-90 105 105)" stroke-linecap="round"/>':'')
 }).join('');
 return '<div class="hero" style="padding-block:26px"><div>'+cap('Your targets · '+dayName(days[index].date,true))+'<h1>Daily review</h1><div style="margin-top:20px">'+a.map(([v,g,t,u,c])=>'<div class="row" style="padding:7px 0"><span><i class="legend" style="--color:'+c+'"></i>'+t+'</span><b>'+fmt(v,0)+' / '+fmt(g,0)+' '+u+'</b></div>').join('')+'</div></div><svg class="dial" style="max-width:234px" viewBox="0 0 210 210" role="img" aria-label="Progress towards the three listed goals">'+circles+'<text x="105" y="111" text-anchor="middle" fill="#fff" font-size="21">'+a.filter(([v,g])=>N(v)&&v>=g).length+' / 3</text></svg></div>'
}
function review(){
 let s=stats[index],w=block(index,'active',7),c=weekly(index),keys=['pulse','variability','thermal','rest','load'];
 let unusual=keys.filter(k=>{let b=baseline(index,k);return N(b.m)&&(b.x<b.low||b.x>b.high)});
 let guide=unusual.length?'Outside the recent range — '+unusual.map(k=>metrics[k][0]).join(', ')+'. Check the underlying nights and coverage before interpreting this.':keys.some(k=>N(baseline(index,k).m))?'Available readings with enough history fall inside the recent range.':'Building a reference. Each line needs seven usable earlier days.';
 if(c.a.n<7)w.sum=null;
 return goals(s,w)+panel('What changed?', '<div class="remark">'+guide+'</div>'+table(['Measure','Today','Δ median','Prior 10–90%','Days','Position'],keys.map(k=>ribbon(index,k)))+
 hint('References use only the preceding 28 days. Activity totals can be incomplete. Movement hours contain at least two bins above the wrist threshold. Goals are editable examples.')+
 '<div class="controls">'+btn('Review the night','go(6)')+btn('Open training','go(7)')+btn('Log or edit targets','go(8)')+'</div>','Personal ranges')+
 '<div class="grid">'+panel('Seven-day load',big(delta(c.change),N(c.change)?'% vs previous 28 days':'')+hint(c.a.n+' / 7 recent days and '+c.b.n+' / 28 earlier days qualify.')+recentChart('load'))+
 panel('Overnight rhythm',big(fmt(s.pulse),'bpm')+hint('Median pulse during the recorded or inferred rest window.')+recentChart('pulse'))+'</div>'+
 mismatchPanel()+scorecard()+panel('Compare two weeks',sel('trend',Object.entries(metrics).map(([k,[name]])=>[k,name]),trend,'Metric')+weekTrend(),'Personal history')
}
function weekTrend(){
 let a=block(index,trend,7,5),b=block(index-7,trend,7,5);
 return big(N(a.mean)&&N(b.mean)?delta(a.mean-b.mean):'—',metrics[trend][1]||'')+hint('Difference in daily means over the latest seven days and the preceding seven. At least five readings per week. Available days '+a.n+' and '+b.n+'.')+
 (['load','pulse'].includes(trend)?hint('See the chart above.'):recentChart(trend,index,90))
}

function nights(){
 const s=stats[index],n=s.night,g=weeklyGaps(index),hist=prior(index+1,14),base=index+1-hist.length;
 let starts=values(prior(index,14).map(v=>v.night?.start));
 let shift=n&&starts.length>=4?Math.abs(n.start-med(starts)):null;
 let tracks=hist.map((v,k)=>{
   const a=v.night,scale=x=>100*(x+360)/1200;
   let bar=a?'<span class="nightbar" style="left:'+Math.max(0,scale(a.start))+'%;width:'+Math.max(0,Math.min(100,scale(a.end))-Math.max(0,scale(a.start)))+'%;background:'+(a.manual?'#da8948':'#188372')+'"></span>':'';
   return '<div class="nightrow">'+btn(dayName(days[base+k].date),'selectDay('+(base+k)+')')+'<div class="nightspan">'+bar+'</div><small>'+hm(v.rest)+'</small></div>'
 }).join('');
 let label=n?n.manual?'Logged window':'Quiet-wrist estimate':'No rest window';
 return '<div class="grid">'+panel(label,big(hm(n?.rest),n?hours(n.start)+' – '+hours(n.end):'')+
 (n?table(['Measure','Observed'],[['Start vs typical · absolute',fmt(shift,0)+' min'],['Movement episodes',fmt(n.breaks)],['Pulse bins',n.usable+' / '+n.count],['RMSSD bins',n.rr+' / '+n.count],['Logged nap',fmt(s.nap)+' min']]):empty('Use the logbook to enter both times. Automatic detection needs consecutive evenings and mornings with motion and pulse. Clock-change nights are skipped.'))+
 '<div class="controls">'+btn('Enter rest times','go(8)')+'</div>','Rest ending on this date')+
 panel('Rest planning',big(hours(minute(prefs.alarm)-prefs.restGoal),'target start')+hint('For '+hours(minute(prefs.alarm))+' wake time and '+hm(prefs.restGoal)+' in bed.')+
 big(hm(g),'7-day shortfall')+hint('Adds each night’s shortfall against your target. Extra time and logged naps are shown separately. All seven windows must be available.')+btn('Change goals','go(8)'))+'</div>'+
 panel('Timing over two weeks','<div class="nightrow"><span></span><div class="row"><small>18:00</small><small>04:00</small><small>14:00</small></div><span></span></div>'+tracks+hint('Green marks a quiet-wrist estimate. Orange marks a manual interval. Bars are clipped to the displayed hours. Select a date to inspect it.')+
 info('How detection works','Looks from 20:00 to noon for a 3–14 hour run with observed boundaries and at least 80% quiet pulse-covered bins. Up to two nonquiet or missing bins in a row are tolerated. The longest by quiet bin count wins. Movement episodes are groups of above-threshold bins. Still wakefulness can look like rest. Actual sleep, awakenings and sleep stages cannot be established from this rule. Logged awake minutes are deducted only from a manual interval. Start difference uses four or more earlier starts within 14 days.'))+
 '<div class="grid">'+panel('Overnight variability',big(fmt(s.variability),'ms · RMSSD')+recentChart('variability')+hint('Requires 70% pulse coverage across bins and at least 12 valid variability bins covering at least 40% of the window.'))+panel('Thermal signal',big(fmt(s.thermal),'sensor counts')+recentChart('thermal')+hint('Counts are device-specific. A shift may reflect contact or ambient changes.'))+'</div>'
}
function sessionsTable(s,edit=false){
 let list=s.sessions||[];
 if(!list.length)return empty('No sessions entered for this date.');
 return table(['Session','Minutes','Effort','Load','kg × reps total','km','min/km',...(edit?['Edit']:[])],list.map((x,i)=>[escapeText(x.name)+' '+(x.start?escapeText(x.start):''),x.minutes,x.effort,fmt(x.minutes*x.effort),fmt(calcVol(x)),fmt(x.km),x.km?fmt(x.minutes/x.km,2):'—',...(edit?[btn('Remove','removeSession('+i+')')]:[])]))
}
function trainingView(){
 let s=stats[index],w=weekly(index),levels=zones();
 let z=Array.from({length:6},(_,k)=>total(prior(index+1,7).map(r=>r.z[k])));
 let pct=m=>100*m/Math.max(1,total(z));
 let estimate=N(w.a.sum)?w.a.sum-stats[index-6].load+scenario*future:null;
 let ahead=N(estimate)&&w.b.mean>0?100*(estimate/7/w.b.mean-1):null;
 return '<div class="grid">'+panel('Pulse load',big(fmt(s.mins?s.partial:null,0),'observed points')+
 hint(hm(s.mins)+' of qualifying bins. '+(s.full?'Included in week comparisons.':'Excluded from week comparisons below 80% of the day.'))+recentChart('load')+info('How to reproduce this','Each qualifying five-minute median is assigned to the highest threshold it reaches. Points equal minutes times zone number. Below Z1 contributes zero. Weekly change compares seven complete daily loads with the mean of at least 24 qualifying days in the 28 days before those seven. This simple measure is independent of commercial scores. All five thresholds are editable.'))+
 panel('Intensity mix','<div class="zonebar">'+z.map((m,i)=>'<div style="width:'+pct(m)+'%;background:'+zcolors[i]+'"></div>').join('')+'</div>'+
 table(['Zone','From bpm','Today','7 days'],s.z.map((m,i)=>['<i class="legend" style="--color:'+zcolors[i]+'"></i>'+(i?'Z'+i:'Below'),levels[i-1]||'—',hm(m),hm(z[i])]))+hint('Observed time only. These bands start with example thresholds. Set your own in Logbook.')+btn('Edit zones','go(8)'))+'</div>'+
 panel('What would tomorrow change?',big(delta(ahead),'% vs fixed 28-day reference')+
 '<div class="controls">'+sel('future',[0,10,20,30,45,60,90,120].map(v=>[v,v+' minutes']),future,'Duration')+sel('scenario',levels.map((x,i)=>[i+1,'Z'+(i+1)+' · ≥ '+x+' bpm']),scenario,'Hypothetical zone')+'</div>'+
 hint('Current difference '+delta(w.change)+'%. Replace the oldest of seven days with '+future*scenario+' points and assume no other load tomorrow. The reference stays fixed. This is arithmetic only and does not predict recovery. Requires 7 recent and 24 earlier complete days.'),'Planning sandbox')+
 panel('Sustained pulse episodes',(s.bouts.length?table(['Start','Duration','Median','Peak bin'],s.bouts.map(v=>[btn(clock(v.slot),'inspectPulse('+v.slot+')'),hm(v.minutes),fmt(v.hr)+' bpm',fmt(v.peak)+' bpm'])):empty('No continuous 15-minute periods at or above Z1.'))+hint('These are candidates for review. Elevated pulse alone cannot identify exercise.'))+
 panel('Workout log',sessionsTable(s)+hint('Session load is duration × perceived effort. Strength volume is sets × reps × kg. Pulse points are kept separate to avoid counting the same workout twice.')+btn('Add a session','go(8)'))+
 '<div class="grid">'+panel('Training effort',big(fmt(s.rpe),'session points')+recentChart('rpe'))+panel('Lifting volume',big(fmt(s.volume),'kg')+recentChart('volume'))+'</div>'
}
function field(name,type,label,value='',attrs=''){
 return '<label>'+escapeText(label)+'<input type="'+type+'" name="'+name+'" value="'+escapeText(value??'')+'" '+attrs+'></label>'
}
function inputs(spec,data,required=false){
 return Object.entries(spec).map(([k,[label,lo,hi]])=>field(k,'number',label,data[k],'min="'+lo+'" max="'+hi+'" step="any" '+(required?'required':''))).join('')
}
function form(id,body,button){
 return '<form id="'+id+'" class="editForm"><div class="formGrid">'+body+'</div><button class="primary">'+button+'</button></form>'
}
function logView(){
 let s=entry(index);
 return panel('Rest and daily readings',hint('Record the interval ending on the selected day. Leave unknown fields blank. All values here are self-reported or supplied by another device. Ratings run from low to high.')+
 form('dailyForm',field('bed','time','Rest start',s.bed)+field('wake','time','Rest end',s.wake)+inputs(formRanges,s)+field('note','text','Note',s.note,'maxlength="500"'),'Save day'),'Manual log · '+dayName(days[index].date,true))+
 panel('Workouts',sessionsTable(s,true)+form('sessionForm',field('name','text','Activity or exercise','','required maxlength="60"')+field('start','time','Start time')+inputs(sessionFields,{}),'Add workout')+hint('Name, duration and effort are required. Log separate exercises as separate blocks of time. Enter all three lifting fields together.'))+
 panel('Your targets and thresholds',hint('Example values only. These settings apply to the entire comparison period. First day hides older sensor dates from Patterns after saving on the server. It leaves the packet archive intact.')+
 form('prefForm',inputs(prefFields,prefs,true)+field('alarm','time','Preferred wake time',prefs.alarm,'required')+(embedded||db.demo?'':field('first','date','First day worn by me',prefs.first)),'Save settings'))+
 externalView()+panel('Logbook exports',hint(embedded?'Changes are kept in browser storage when available. Export before closing.':db.demo?'Simulation edits disappear on server shutdown.':'The Mac saves your logbook locally. Configured Drive backups can include journal entries and logbook data.')+hint('These exports are unencrypted. Keep them private.')+btn('Export logbook','exportBook()')+' '+btn('Download daily CSV','dailyCSV()'))
}
function exportBook(){download((db.demo?'demo-':'')+'logbook.json',JSON.stringify({format:'strap-book-1',demo:db.demo,identity:db.identity,book},null,2))}
function formData(form,numeric){
 let v={};for(let [k,x] of new FormData(form)){let str=x.trim();if(str)v[k]=Object.hasOwn(numeric,k)?Number(str):str}
 return v
}
let savingBook=false;
async function saveEntry(k,value){
 if(savingBook)return;
 savingBook=true;
 const rev=book[k]?.rev||0,prev=prefs.first,active=days[index].date,owner=db;
 try{
   if(!embedded)await request('logbook',{method:'POST',body:JSON.stringify({key:k,value,rev})});
   if(owner!==db){warn('Refresh to see your saved record.');return}
   book[k]={rev:rev+1,value};
   if(embedded){try{localStorage.setItem(bookKey(),JSON.stringify(book))}catch{sessionOnly=true}}
   prefs={...defaults,...book.settings?.value};
   if(prev!==prefs.first&&!embedded){await reloadData();index=Math.max(0,days.findIndex(d=>d.date===active))}
   render();warn(sessionOnly?'Kept in this tab only. Export before closing.':'Saved · '+(k==='settings'?'Preferences':k))
 }catch(e){warn(e.message)}finally{savingBook=false}
}
function removeSession(i){
 let s=entry(index);if(confirm('Remove this entry?'))saveEntry(days[index].date,{...s,sessions:s.sessions.filter((_,k)=>i!==k)})
}
function bindBook(){
 let daily=$('dailyForm'),sess=$('sessionForm'),settings=$('prefForm');
 if(daily)daily.onsubmit=e=>{
   e.preventDefault();let v=formData(daily,formRanges);
   if(!!v.bed!==!!v.wake||v.bed&&v.wake===v.bed)return warn('Enter both start and end, or clear both.');
   if(v.awake&&(!v.bed||v.awake>(minute(v.wake)-minute(v.bed)+1440)%1440))return warn('Check awake time against the logged interval.');
   saveEntry(days[index].date,{sessions:entry(index).sessions||[],...v})
 };
 if(sess)sess.onsubmit=e=>{
   e.preventDefault();let x=formData(sess,sessionFields),s=entry(index);
   if(!x.name||!x.minutes||!x.effort)return warn('Enter name, minutes and effort.');
   if(![0,3].includes(values([x.kg,x.reps,x.sets]).length))return warn('Enter all lifting fields or leave all three blank.');
   if(s.sessions?.length>=64)return warn('64 sessions already recorded.');
   saveEntry(days[index].date,{...s,sessions:[...s.sessions||[],x]})
 };
 if(settings)settings.onsubmit=e=>{
   e.preventDefault();let v=formData(settings,prefFields);
   if([1,2,3,4].some(i=>v['zone'+i]>=v['zone'+(i+1)]))return warn('Zone thresholds must increase.');
   if(prefs.maxHR)v.maxHR=prefs.maxHR;
   saveEntry('settings',v)
 }
}
function dailyCSV(){
 const keys=Object.keys(metrics);
 let rows=[['date','coverage_threshold_pct','pulse_minutes',...keys],...stats.map((s,i)=>[days[i].date,quality/3,s.mins,...keys.map(k=>N(s[k])?s[k]:'')])];
 download((db.demo?'demo-':'')+'daily.csv',rows.map(r=>r.join(',')).join('\n'),'text/csv')
}

// Compare the sensitivity of an association to inclusion rules, one change at a time.
function evaluate(q,w,l,hold){
 let saved=[quality,match,lag,control];
 try{
   quality=q;match=w;lag=l;control=hold;
   const rows=pairs().matched,ds=rows.map(r=>r.d),n=ds.length;
   let loo=n>=4?ds.map((_,i)=>med(ds.filter((x,j)=>i!==j))):[];
   return {n,d:n>=3?med(ds):null,range:loo.length?[Math.min(...loo),Math.max(...loo)]:null}
 }finally{[quality,match,lag,control]=saved}
}
function robustness(){
 const tags=[...new Set(notes.map(e=>e.tag))].filter(t=>t!==tag),unit=outcome==='rr'?'ms':'bpm';
 if(!tags.includes(control))control='';
 const rows=[['Chosen rules',quality,match,lag,control],['Relaxed coverage',150,match,lag,control],['Strict coverage',285,match,lag,control],['Any weekday',quality,false,lag,control],['Same weekday',quality,true,lag,control],['Without second habit',quality,match,lag,'']];
 const checks=rows.map(([t,...opts])=>[t,evaluate(...opts)]),est=values(checks.map(a=>a[1].d));
 let caution=est.length&&Math.min(...est)<0&&Math.max(...est)>0?'The direction reverses under different rules. Treat the result as unstable.':'Inspect the pair counts. Rows with fewer than three pairs stay blank.';
 return panel('Does the finding survive a change of rules?',hint(caution)+
 table(['Rule','Pairs','Δ '+unit,'Omit one pair · range'],checks.map(([t,r])=>[t,r.n,delta(r.d),r.range?r.range.map(v=>delta(v)).join(' to '):'—']))+
 info('What the range measures','For each comparison with at least four pairs, omit each pair in turn and recompute the median. A wide range shows how much one pair can change the result. It is not a confidence interval. A reversal can arise from changing the dates included.'))+
 panel('When is the association strongest?',table(['Outcome delay','Pairs','Median Δ '+unit],[0,1,2,3].map(l=>{let r=evaluate(quality,match,l,control);return [l?l+' day'+(l===1?'':'s')+' later':'Same day',r.n,delta(r.d)]}))+hint('These are overlapping observations. Many comparisons increase the chance of a misleading result. Same-day values may precede the event.'))
}
function deviations(i,q=quality){
 const d=days[i],runs=[];let current=[];
 function finish(){if(current.length>=3)runs.push({a:current[0].j,b:current.at(-1).j+1,n:current.length,d:med(current.map(v=>v.delta)),ref:Math.min(...current.map(v=>v.n))});current=[]}
 if(d.length!==288)return [];
 for(let j=0;j<288;j++){
    const b=d.slots[j],p=pulseAt(b,q);
    if(!N(p)||!N(b[4])){finish();continue}
    const refs=days.slice(Math.max(0,i-14),i).map(x=>x.slots[j]).filter(x=>N(pulseAt(x,q))&&N(x[4])&&Math.abs(x[4]-b[4])<=Math.max(5,b[4]*.3)).map(x=>x[2]);
    if(refs.length<4){finish();continue}
    const delta=p-med(refs);
    if(Math.abs(delta)<10){finish();continue}
    if(current.length&&Math.sign(current.at(-1).delta)!==Math.sign(delta))finish();
    current.push({j,delta,n:refs.length})
 }
 finish();return runs
}
function mismatchPanel(){
 const rows=deviations(index),strict=deviations(index,285);
 return panel('Which differences persist?',(rows.length?table(['Start','Duration','Median Δ','Min. days','At 95% coverage'],rows.map(r=>[btn(clock(r.a),'inspectPulse('+r.a+')'),hm(5*r.n),delta(r.d)+' bpm',r.ref,strict.some(s=>Math.min(s.b,r.b)-Math.max(s.a,r.a)>=3)?'Still present':'Insufficient overlap'])):empty('No qualifying stretch at this threshold. The comparison needs wrist motion and four or more earlier days.'))+
 hint('At least 15 consecutive minutes with pulse 10 bpm or more above or below the motion-matched median in one direction. The final column repeats the comparison with a stricter coverage filter and checks for 15 minutes of overlap. These are exploratory filters, without clinical thresholds. Clock-change dates are skipped.'),'Time and movement matched')
}

function imported(i){
 const e=db.external?.[days[i].date]||{readings:[],workouts:[]};
 const v={};
 for(let r of e.readings)v[r.key]=r.value;
 return {v,...e}
}
function externalView(){
 let {readings,workouts}=imported(index);
 return panel('Other devices',
 (workouts.length?table(['Start','Sport','Minutes','km','min/km','Lap-weighted bpm','Laps'],workouts.map(w=>[escapeText(w.time),escapeText(w.sport),fmt(w.seconds/60),fmt(w.km,2),w.km?fmt(w.seconds/60/w.km,2):'—',fmt(w.hr),w.laps])):hint('No TCX laps on this day.'))+
 (readings.length?table(['Time','Imported measure','Value'],readings.map(r=>[escapeText(r.time),escapeText(metrics[r.key][0]),fmt(r.value,2)+' '+(metrics[r.key][1]||'')])):hint('No imported Apple readings for this day.'))+
 info('How records are combined','The latest imported value of each type per day appears in trends unless you entered one manually. TCX distance and time remain separate from logged sessions and pulse load to avoid accidental double counts. See import-health in the guide. Coordinates and device IDs are omitted.'),'External sources')
}
let targetRating='energy';
function comparison(i,field=targetRating){
 const features=['rest','pulse','variability'];
 const ready=v=>features.every(k=>N(v[k]));
 if(!ready(stats[i]))return null;
 const pool=stats.slice(0,i).map((v,j)=>({v,j})).filter(r=>ready(r.v)&&N(r.v[field]));
 if(pool.length<10)return null;
 const scales=features.map((k,r)=>{
   let a=pool.map(p=>p.v[k]);
   return Math.max([15,2,3][r],quant(a,.75)-quant(a,.25))
 });
 const distance=v=>total(features.map((k,r)=>Math.abs(v[k]-stats[i][k])/scales[r]));
 pool.forEach(p=>p.dist=distance(p.v));
 let closest=pool.sort((a,b)=>a.dist-b.dist||b.j-a.j).slice(0,5);
 return {closest,ref:med(pool.map(p=>p.v[field])),estimate:med(closest.map(p=>p.v[field])),count:pool.length}
}
function scorecard(){
 const field=targetRating,p=comparison(index),observed=stats[index][field];
 let errors=[];
 for(let i=0;i<index;i++){
   let x=stats[i][field];if(!N(x))continue;
   let a=comparison(i);if(a)errors.push([Math.abs(x-a.estimate),Math.abs(x-a.ref)])
 }
 const summary=errors.length>=7?table(['Tested days','Similar nights · MAE','All earlier · MAE'],[[errors.length,fmt(avg(errors.map(e=>e[0])),2),fmt(avg(errors.map(e=>e[1])),2)]]):empty('At least seven test days with ratings are required for an error comparison.');
 return panel('Do similar nights tell you how you’ll feel?',
 '<div class="controls">'+sel('rating',[[ 'energy','Energy'],['stress','Stress'],['mood','Mood']],field,'Rating to test')+btn('Record a rating','go(8)')+'</div>'+
 (p?'<div class="remark">The five closest earlier nights had a median rating of <b>'+fmt(p.estimate)+' / 5</b>, compared with '+fmt(p.ref)+' across all '+p.count+' eligible nights. Your selected day’s rating is '+fmt(observed)+'.</div>'+
 table(['Date','Rest','Pulse','RMSSD','Rating'],p.closest.map(r=>[btn(dayName(days[r.j].date),'selectDay('+r.j+')'),hm(r.v.rest),fmt(r.v.pulse),fmt(r.v.variability),r.v[field]])):empty('Needs pulse, rest duration and RMSSD for this date and ten earlier dates with those readings and your rating.'))+
 '<h3 style="margin-top:16px">How well did it work on earlier days?</h3>'+summary+
 hint('Lower mean absolute error (MAE) is better. A similar-night estimate can be worse than simply using the usual rating.')+
 info('How the replay works','On each earlier day with a recorded rating, compare only with days before it. Rank by summed absolute differences in rest duration, overnight pulse and RMSSD, divided by each earlier interquartile range with floors of 15 min, 2 bpm and 3 ms. Compare two medians against your rating. This is a retrospective association. Entries may have been edited later, and closeness is relative to the available nights.'),'Personal model check')
}
