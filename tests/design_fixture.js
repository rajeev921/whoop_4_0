// Synthetic readings only. Feeds the real page the way the native app does.
window.demo = state => {
  const now = Math.floor(Date.now()/1000), zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  let seed = 41; const r = () => (seed = seed*16807 % 2147483647)/2147483647, j = a => (r()+r()-1)*a;
  const mid = new Date(now*1000); mid.setHours(0,0,0,0); const m0 = mid/1000, D = 86400, key = t => new Date(t*1000).toLocaleDateString('sv-SE');
  const off = state === 'off', few = state === 'new';
  const day = i => { const d = m0 - i*D, bed = Math.round((d - 600 + j(2400))/300)*300, rest = Math.round(412+j(40)), end = Math.ceil((bed + (rest+34)*60)/300)*300, x = {date:key(d+43200), start:bed, end, restMin:rest, breakMin:(end-bed)/60-rest, awakeMin:20, wakes:[[bed+7200,bed+7500],[bed+15000,bed+15900]], unsure:[], marked:false, periods:1, confidence:'moderate', provisional:false,
    hrv:+(43+j(6)).toFixed(1), rhr:+(54+j(2.5)).toFixed(1), resp:+(14.4+j(.5)).toFixed(1), recovery:Math.round(62+j(18)), eligible:true, baselineNights:13, nextBaselineNights:14, hrvWindows:9, respWindows:8, observedMin:1290, dayMotionMin:1200, motionMin:380, historyMotionMin:20, macMotionMin:0, rawMin:1200, cardio:+(22+j(14)).toFixed(1), episodes:i%4===1?[{kind:'nap',start:d+34200,end:d+36900,restMin:45,marked:true},{kind:'nap',start:d+55200,end:d+56700,restMin:25,marked:false}]:[]};
    return x; };
  let all = Array.from({length:14},(_,i)=>day(13-i)); const T = all.at(-1);
  Object.assign(T,{hrv:47.2,rhr:54.6,resp:14.8,restMin:411,recovery:67,cardio:24.5,recoveryInputs:[.9,-.7,.5,-.35,4.2,-1.1,.4,-21]});
  if (now > T.end+8100) { T.episodes=[{kind:'nap',start:T.end+4500,end:T.end+7200,restMin:45,marked:false}]; T.recoverySteps=[[T.end,411,65],[T.end+7200,456,67]]; }
  const Y = all.at(-2); Y.unsure=[{kind:'nap',start:Y.end+900*24,end:Y.end+900*25,restMin:15,marked:false}];
  if (few) all = all.slice(-2).map(d=>({...d,recovery:null,baselineNights:0,nextBaselineNights:1,recoveryInputs:[],eligible:true}));
  const runS = m0+18*3600+300 < now-3600 ? m0+18*3600+300 : now-3*3600;
  const pulseAt = t => { const h=((t-m0)/3600+24)%24; let v = t>T.start&&t<T.end ? 56-3*Math.sin((t-T.start)/(T.end-T.start)*3.14) : 74+6*Math.sin(t/5000); if(t>=runS&&t<runS+2700) v = 118+38*Math.sin((t-runS)/2700*2.6); return Math.round(v+j(5)); };
  const bins=[]; let load=0; for(let t=Math.floor((now-D)/300)*300;t<now-299;t+=300){ const gap=t>now-7*3600&&t<now-6.5*3600, v=gap?null:pulseAt(t); if(t>=m0) load=Math.min(99,load+(v>140?1.9:v>120?1.1:v>100?.5:.04)); bins.push([t,v,gap?null:(t>T.start&&t<T.end?(r()<.12?r()*.5:r()*.05):.2+r()*.6),t>=m0?+load.toFixed(1):null]); }
  const item=(id,type,start,min,lo,hi,extra)=>{const tr=Array.from({length:50},(_,i)=>Math.round(lo+(hi-lo)*Math.sin(Math.min(1,i/36)*1.57)+j(5))); return {id,type,start,end:start+min*60,state:'done',pausedSec:0,activeSec:min*60,observedSec:min*59,avg:Math.round(tr.reduce((a,b)=>a+b)/50),max:Math.max(...tr),maxAt:start+min*40,zones:[60,min*10,min*20,min*20,min*8,0],load:+(min*.38).toFixed(1),trace:tr,sets:[],...extra}};
  const items = few?[]:[item(9,'Run',runS,45,108,156),{...item(8,'Walk',m0+12.5*3600<now-4000?m0+12.5*3600:now-6*3600,28,96,112),state:'suggested'},item(7,'Strength',m0-2*D+36000,52,92,128,{sets:[{reps:10,at:1},{reps:10,at:2},{reps:8,at:3}]}),item(6,'Run',m0-3*D+33000,38,108,150),item(5,'Ride',m0-4*D+64000,64,98,137),item(4,'Walk',m0-5*D+46000,35,84,107),item(3,'Run',m0-6*D+65000,41,106,153)];
  const wrist=(s,kinds,x)=>{s.motion={from:s.start,kinds,known:[...kinds].filter(c=>c!=='-').length,walk:[...kinds].filter(c=>c==='w').length,run:[...kinds].filter(c=>c==='r').length,ride:0,walkPace:null,runPace:null,steps:0,...x};};
  if(!few){wrist(items[0],'www'+'r'.repeat(18)+'ww--'+'r'.repeat(17)+'so'.slice(0,1),{walkPace:108,runPace:166,steps:6350});wrist(items[1],'w'.repeat(12)+'oo'+'w'.repeat(14),{walkPace:104,steps:2704});wrist(items[2],'gsggsogsgg--gsggsgsggs'.padEnd(52,'gsg'));}
  const hist = all.slice(-7), snap = {now,span:21600,start:now-21600,end:now,thresholds:[100,120,140,160,180],lastPulse:{t:off?now-1440:now-1,bpm:off?76:64,source:'pixel'},lastRR:{t:off?now-1440:now-1,v:932,source:'pixel'},lastHRV:{t:now-1800,v:43,pairs:240},hr5m:off?null:66,hr5mDelta:-2,hrv5m:off?null:44,pairs5m:off?0:280,minPairs5m:60,
    activeMin:73,observedMin:1230,cardio:24.5,zones:[67000,1700,1400,1100,240,0],workout:null,wellness:{sleepMarks:few?[]:[[Y.episodes[0].start,Y.episodes[0].end,true]],phoneFirst:true,asOf:now-10,zone,days:hist,priorDays:all.slice(0,-7),baselineNights:13,stress:.6,stressAt:now-120,stressSource:'live',stressReason:'',stressWindows:20},
    dbMiB:212.4,unsent:0,lastMacSync:now-4,verified:2840000,totalFrames:2841304,driveStatus:'Upload confirmed by Drive',syncMessage:'',historyStatus:off?'History · waiting for recording':'History · saved on Pixel',warning:'',
    retention:{rawFrames:172540,oldest:now-D,waiting:0,removed:1894230,uploaded:2840000,uploadedAt:now-900,uploadSlots:4,checked:now-300,countedAt:now-300},
    phoneDrain:{state:'ready',rows:[{start:1,end:now-14*3600,from:88,to:76,durationMs:27000000,perHour:1.6,mahPerHour:78,complete:true},{start:2,end:now-30*3600,from:60,to:50,durationMs:25900000,perHour:1.4,mahPerHour:75,complete:true}]}};
  window.S = snap;
  const V = {};
  V.day={view:'day',asOf:now,bins,usualLoad:few?null:Array.from({length:48},(_,i)=>[(i+1)*1800,+(24/(1+Math.exp(-(i-32)/5))).toFixed(1)]),hours:Array.from({length:7},(_,k)=>({date:key(m0-(6-k)*D+43200),active:Array.from({length:24},(_,h)=>h<7||h>21?0:h===18&&k%2?44:r()<.4?Math.round(r()*14):0)})),
    stress:Array.from({length:30},(_,i)=>[T.end+i*1500,+Math.max(.1,.8+j(.8)).toFixed(2)]).filter(s=>s[0]<now),coverage:Array.from({length:96},(_,i)=>i>67&&i<70?0:98)};
  V.workouts={view:'workouts',asOf:now,items};
  for(const d of all) V['night:'+d.date]={view:'night:'+d.date,asOf:now,start:d.start,end:d.end,episodes:[],bins:Array.from({length:Math.floor((Math.max(d.end,...[...d.episodes,...d.unsure].map(e=>e.end))-d.start+3600)/300)},(_,i)=>{const t=d.start-1800+i*300,on=t>=d.start&&t<d.end&&!d.wakes.some(w=>t>=w[0]&&t<w[1])||d.episodes.some(e=>t>=e.start&&t<e.end);return [t,on?Math.round(57-4*Math.sin((t-d.start)/(d.end-d.start)*3.1)+j(2.5)):Math.round(70+j(6)),on?(r()<.14?.2+r()*.4:r()*.05):.5+r()*.4,on&&i%8===3?+(42+j(6)).toFixed(1):null,on&&i%8===3?+(14.4+j(.4)).toFixed(1):null]})};
  for(const s of items){const n=240;V['workout:'+s.id]={view:'workout:'+s.id,asOf:now,item:{...s,series:Array.from({length:n},(_,i)=>[s.start+i*(s.end-s.start)/n,Math.round(s.trace[Math.floor(i/n*50)]+j(4))]),five:Array.from({length:Math.ceil((s.end-s.start)/300)},(_,i)=>[i*300,Math.min(s.end-s.start,i*300+300),s.avg+Math.round(j(9)),s.avg+14]),drop:{at0:138,after60:107,after120:93,series:Array.from({length:181},(_,i)=>[i,Math.round(88+50*Math.exp(-i/55)+j(2))])}}}}
  window.V = V;
  strapNative({version:'1.41',paired:true,connected:true,syncing:false,recording:!off,period:21600,workout:null});
  strapDirect(!off,true); strapStatus('',true,true);
  strapLocal(snap);
  if(!off){strapPulse(64,[932],null,Date.now());strapBattery(71,Date.now());}
  strapChart({span:21600,start:now-21600,end:now,hr:{n:360,low:54,high:150,median:72,points:Array.from({length:360},(_,i)=>[now-21600+i*60,Math.max(54,Math.min(150,pulseAt(now-21600+i*60)))])}});
  window.answer = () => { const m=document.title.match(/ · (day|workouts|night:.+|workout:.+)$/); if(m&&V[m[1]]) strapView(V[m[1]]); };
  new MutationObserver(answer).observe(document.querySelector('title'),{childList:true}); answer();
};
window.demoLive = (type='Run', sets=2) => { const now=Math.floor(Date.now()/1000), L=[100,120,140,160,180];
  strapLocal({...S,now,workout:{id:20,type,start:now-1500,end:null,state:'live',pausedSec:0,activeSec:1500,observedSec:1490,avg:131,max:149,maxAt:now-300,zones:[0,300,520,600,70,0],load:9.4,trace:Array.from({length:50},(_,i)=>Math.round(104+40*Math.sin(Math.min(1,i/30)*1.57)+Math.sin(i)*4)),sets:type==='Strength'?Array(sets).fill({reps:10,at:1}):[],pausedAt:null,now}}); strapPulse(142,[],null,Date.now()+1); };
