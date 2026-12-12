(()=>{
'use strict';
if(review)return;
const names=['Vitals','Sleep','Training','Stress','Weekly trends'],pane=['overview','sleep','train','stress','week'];
const daily=el('daily'),msg=el('coachMsg');
const fixed=!!portableData;
const text=(x,s='')=>x==null?'—':number(x)+s;
const local=t=>new Date(t*1000).toLocaleTimeString('en-GB',{timeZone:'Europe/Berlin',hour:'2-digit',minute:'2-digit'});
const colors=['#c2cac4','#6bb8ad','#26836a','#d3ac50','#df773b','#a84a4f'];
const activities=`Walking|Running|Trail running|Treadmill|Hill running|Sprint intervals|Track running|Road running|Ultra running|Cross country running|Race walking|Hiking|Backpacking|Rucking|Orienteering|Nordic walking|Stair climbing|Stair machine|Elliptical|Jump rope|Rowing machine|Ski erg|Assault bike|Spinning|Cycling|Road cycling|Gravel cycling|Mountain biking|BMX|Track cycling|Bike commuting|E-bike riding|Hand cycling|Triathlon|Duathlon|Aquathlon|Swimming|Open water swimming|Lap swimming|Water aerobics|Water polo|Artistic swimming|Surfing|Kitesurfing|Windsurfing|Bodyboarding|Paddleboarding|Rowing|Sculling|Sailing|Dragon boat|Canoeing|Kayaking|Rafting|Wakeboarding|Water skiing|Snorkeling|Diving|Alpine skiing|Cross-country skiing|Backcountry skiing|Snowboarding|Snowshoeing|Ice skating|Speed skating|Figure skating|Ice hockey|Curling|Sledding|Roller skating|Inline skating|Skateboarding|Longboarding|Scootering|Bouldering|Rock climbing|Indoor climbing|Mountaineering|Ice climbing|Gymnastics|Trampoline|Parkour|Dance|Ballet|Hip hop dance|Salsa|Ballroom dance|Zumba|Barre|Yoga|Hot yoga|Power yoga|Yin yoga|Pilates|Reformer Pilates|Stretching|Mobility|Foam rolling|Physical therapy|Tai chi|Qigong|Meditation|Breathwork|Boxing|Kickboxing|Karate|Judo|Taekwondo|Brazilian jiu-jitsu|Wrestling|Muay Thai|Martial arts|Fencing|Soccer|Indoor soccer|American football|Australian football|Rugby union|Rugby league|Touch rugby|Basketball|Wheelchair basketball|Netball|Volleyball|Beach volleyball|Handball|Baseball|Softball|Cricket|Field hockey|Floorball|Lacrosse|Ultimate frisbee|Disc golf|Golf|Mini golf|Tennis|Table tennis|Pickleball|Padel|Squash|Badminton|Racquetball|Bowling|Horse riding|Polo|Dog walking|Gardening|Yard work|Housework|Carrying groceries|Functional training|Circuit training|HIIT|Boot camp|Calisthenics|Weightlifting|Powerlifting|Bodybuilding|Resistance bands|Kettlebell training|Suspension training|Squat|Front squat|Goblet squat|Split squat|Deadlift|Romanian deadlift|Bench press|Overhead press|Incline press|Push-up|Pull-up|Chin-up|Dip|Bent-over row|Seated row|Biceps curl|Hammer curl|Triceps extension|Lateral raise|Leg press|Leg extension|Hamstring curl|Lunge|Hip thrust|Calf raise|Plank|Burpee|Sit-up|Kettlebell swing|Farmer carry|Battle ropes`.split('|');
let snapshot,selected=0,loaded=false,inFlight=false;
const dot=color=>'<i class="dot" style="--ink:'+color+'"></i>';
function choose(i){
 selected=i;
 pane.forEach((name,j)=>{
  el(name+'Pane').hidden=i!==j;
  el('coachNav').children[j].setAttribute('aria-pressed',String(i===j));
 });
}
for(const [i,name] of names.entries()){
 const b=document.createElement('button');b.textContent=name;b.onclick=()=>choose(i);
 el('coachNav').append(b);
}
choose(0);
daily.querySelectorAll('[data-control]').forEach(x=>x.hidden=fixed);
// The offline Android reader keeps the printed source URLs without external navigation.
el('sleepCredit').querySelectorAll('span').forEach((source,i)=>{
 const link=document.createElement('a');
 link.href=source.textContent;link.rel='noopener noreferrer';link.target='_blank';
 link.textContent=i?'License':'Dataset';source.replaceWith(link);
});
el('catalog').innerHTML=activities.map(a=>'<option value="'+esc(a)+'"></option>').join('');
el('activity').placeholder='Search '+activities.length+' activities or type your own';
function tile(title,x,sub){
 return '<div class="tile"><small>'+esc(title)+'</small><strong>'+esc(x)+'</strong><small>'+esc(sub)+'</small></div>';
}
function chart(rows,max,labels,ink){
 const width=400,step=width/Math.max(1,rows.length);
 let svg='<svg class="chart" viewBox="0 0 400 150" role="img" aria-label="'+esc(labels.join(' and '))+'">';
 for(let y of [10,65,120])svg+='<path stroke="#dbe4df" d="M0 '+y+'h400"/>';
 for(const [i,row] of rows.entries()){
  const x=(i+.5)*step;
  for(let k=1;k<row.length;k++){
   if(row[k]==null)continue;
   const h=Math.min(max,row[k])*110/max;
   svg+='<rect x="'+(x+step*(k===1?-.3:.03))+'" y="'+(120-h)+'" width="'+step*.26+'" height="'+Math.max(1,h)+'" rx="2" fill="'+ink[k-1]+'"><title>'+esc(row[0]+' · '+labels[k-1]+' '+row[k])+'</title></rect>';
  }
  if(rows.length<=8||i%48===0)svg+='<text x="'+Math.max(18,Math.min(x,380))+'" y="140" text-anchor="middle">'+esc(row[0])+'</text>';
 }
 return svg+'</svg><div class="legend">'+labels.map((v,i)=>'<span>'+dot(ink[i])+esc(v)+'</span>').join('')+'</div>';
}
function render(c){
 snapshot=c;daily.hidden=false;
 const d=c.today, night=d.sleep, tr=d.training, v=c.current;
 el('dayStamp').textContent=d.date+' · Berlin · '+(fixed?'offline':'updated '+local(c.now));
 el('coachScores').innerHTML=tile('Recovery estimate',text(d.recovery),d.recovery==null?'Needs baseline nights':'Out of 100')+
  tile('Sleep goal',text(night.performance,'%'),night.complete?number(night.asleep)+' min estimated':'Awaiting coverage')+
  tile('Cardio strain',text(tr.cardio),number(tr.observed/60)+' min observed')+
  tile('Stress estimate',text(c.stress),c.stress==null?'Needs quiet periods':'Quiet periods · out of 3');
 const alerts=el('coachAlerts');alerts.hidden=!d.alerts.length;alerts.className='warning';alerts.textContent=d.alerts.join(' · ');
 const ev=data?.evidence,thermal=ev?.thermal;
 el('coachVitals').innerHTML=detail('Pulse · 5 min median',text(v.hr,' bpm'))+
  detail('HRV · filtered RMSSD',text(v.hrv,' ms'))+detail('Resting heart rate',text(d.rhr,' bpm'))+
  detail('Respiration · estimated',text(v.resp,' / min'))+
  (c.opticalRhythm==null?'':detail('Optical rhythm · candidate',text(c.opticalRhythm,' / min')))+
  detail('Night HRV',text(d.hrv,' ms'))+detail('Night respiration',text(d.resp,' / min'))+
  detail('Thermal signal · uncalibrated',thermal?.samples?thermal.lo+'–'+thermal.hi+' counts':'No counts')+
  detail('SpO₂ · manual entry only',text(c.oxygen,'%'))+
  (c.referenceBreaths!=null?detail('Respiration · manual',text(c.referenceBreaths,' / min')):'')+
  note(v.seconds+' of 300 pulse seconds · '+v.pairs+' accepted beat pairs. Respiration requires a consistent spectral peak. Raw optics do not establish blood oxygen.');
 el('coachTrend').innerHTML=chart(c.trend.map(([date,...scores])=>[date.slice(-2),...scores]),100,['Recovery estimate','Cardio strain'],['#176f5e','#d39e47'])+
  note('The recovery estimate combines progress toward your sleep goal with changes in quiet overnight pulse, HRV and breathing over at least three prior nights. Scores run from 0 to 100. Gaps indicate insufficient data.');
 const shades={Awake:'#d69a4c',Light:'#7cccb4',Deep:'#0c6557',REM:'#8073b7'};
 const segments=night.stages.map(([a,b,label])=>'<rect x="'+100*(a-night.start)/(night.end-night.start)+'%" y="0" height="28" width="'+100*(b-a)/(night.end-night.start)+'%" fill="'+shades[label]+'"><title>'+label+' · '+local(a)+'–'+local(b)+'</title></rect>').join('');
 el('coachNight').innerHTML='<svg style="background:#eff3ef;width:100%;height:28px;border-radius:6px" aria-label="Estimated sleep timeline">'+segments+'</svg>'+
  '<div class="row"><small>'+local(night.start)+'</small><small>'+local(night.end)+'</small></div>'+
  Object.entries(shades).map(([k,col])=>'<div class="row detail"><span>'+dot(col)+k+'</span><b>'+text(night.covered?night.minutes[k]:null,' min')+'</b></div>').join('')+
  note('Wrist pulse model · '+number(night.covered)+' min classified in '+(night.planned?'the planned':'your logged')+' window. Gray areas lack data. This experimental model used training data from a different device. Accuracy on this strap is unknown. The beat interval model runs independently.');
 el('coachPlan').innerHTML=detail('Suggested bedtime',local(c.bedtime))+detail('Target wake time',local(c.wake))+
  detail('Time reserved',number((c.wake-c.bedtime)/60)+' min')+note('Based on your goal and recent sleep shortfall. Saving a plan never arms an alarm. Log actual sleep times in Personal patterns.');
 el('coachZones').innerHTML=tr.zones.map((n,i)=>'<div class="row detail"><span>'+dot(colors[i])+(i?'Z'+i+' · '+c.thresholds[i-1]+(i<5?'–'+(c.thresholds[i]-1):'+'):'Below '+c.thresholds[0])+' bpm</span><b>'+number(n/60)+' min</b></div>').join('')+
  note('Observed seconds only. Cardio strain weights time at higher intensities. Edit zone thresholds in Personal patterns.');
 el('coachFitness').innerHTML=detail(d.vo2Estimated?'VO₂ max · ratio estimate':'VO₂ max · logged',text(d.vo2,' ml/kg/min'))+note('Ratio estimate requires your measured maximum and a quiet overnight pulse. Limited transfer beyond the original study population.');
 el('coachSessions').innerHTML=detail('Muscular strain · 0–100',text(tr.muscle))+detail('Sets · repetitions',tr.sets+' · '+tr.reps)+
  detail('External volume',text(tr.kg,' kg'))+
  c.sessions.map(s=>detail(s.name,number(s.minutes)+' min'+(s.sets?' · '+s.sets+' × '+s.reps+' @ '+s.kg+' kg':''))).join('')+
  note('Muscular strain estimates effort from logged repetitions and perceived intensity. External volume uses sets × reps × weight.');
 const byTime=new Map(c.trace.map(([t,x])=>[local(t),x]));
 const points=Array.from({length:288},(_,i)=>{const s=String(Math.floor(i/12)).padStart(2,'0')+':'+String(i%12*5).padStart(2,'0');return [s,byTime.get(s)??null]});
 el('coachStress').innerHTML=chart(points,3,['Quiet periods'],['#246e63'])+
  note('Five-minute windows compare pulse and HRV with earlier quiet periods. Physical activity and missing data leave gaps. This is a physiological proxy, independent of how you feel.');
 el('coachWeek').innerHTML='<h3>Two completed weeks · nine measures</h3><table><thead><tr><th>Measure</th><th>Prior</th><th>Latest</th><th>Change</th></tr></thead><tbody>'+
  c.week.map(row=>'<tr><td>'+esc(row.name)+' <small>'+esc(row.unit)+'</small></td><td>'+text(row.previous)+'</td><td>'+text(row.current)+'</td><td>'+(row.current==null||row.previous==null?'—':(row.current>row.previous?'+':'')+number(row.current-row.previous))+'</td></tr>').join('')+
  '</tbody></table>'+note('These comparisons use the original units. Missing days can distort the change. Add steps and lean mass to your daily log in Personal patterns.');
 if(!loaded){
  el('planWake').value=local(c.wake);el('planGoal').value=night.goal;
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
 try{render(await request('coach'));await alarmState()}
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
let breathing=0;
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
if(fixed){if(portableData.coach)render(portableData.coach);return}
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
