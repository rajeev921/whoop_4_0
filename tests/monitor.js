const fs=require('fs'),vm=require('vm'),assert=require('node:assert/strict')
function exercise(file,review){
 const dom={},links=[{href:'/'},{href:'/patterns'}]
 function element(){return {innerHTML:'',textContent:'',clientWidth:320,children:[],dataset:{},append(el){this.children.push(el);el.parentElement=this},classList:{add(){},remove(){},toggle(){}}}}
 const node=id=>dom[id]??=element()
 const ctx=vm.createContext({document:{getElementById:node,createElement:element,querySelectorAll:()=>links},window:{addEventListener(){}},
  location:{hash:'#local'},history:{replaceState(){}},sessionStorage:{setItem(){}},setInterval(){},fetch:()=>new Promise(()=>{})})
 const run=code=>vm.runInContext(code,ctx)
 run(fs.readFileSync(file,'utf8').split('<script>')[1].split('</script>')[0])
 if(review){
  assert.match(dom.primary.innerHTML,/60 values/)
  assert.match(dom.battery.innerHTML,/10–22%/)
  assert.match(dom.inventory.innerHTML,/75 packets/)
  assert.match(dom.status.textContent,/Pulse received/)
  return
 }
 const xs={n:4,points:[[15,20],[16,21],[70,30],[99,20]],low:20,high:30,median:20.5}
 const record={state:{state:'Connected',model:'WHOOP 4.0 service'},hr:xs,rr:xs,battery:xs,trend:{samples:2,level:20},counts:{standard:4},start:0,end:100,now:100,latest:99,zero:0,gaps:2}
 ctx.d=record
 run('show(d)')
 record.state={station:true,state:'Pixel primary · waiting for pulse',lastPulse:99,pixelSignals:['motion']}
 run('show(d)')
 assert.match(dom.device.innerHTML,/Live pulse<[^>]+><[^>]+>Waiting/)
 assert.match(dom.device.innerHTML,/Motion<[^>]+><[^>]+>Receiving/)
 assert.match(dom.device.innerHTML,/Optical<[^>]+><[^>]+>Waiting/)
 record.state={station:true,state:'Connected',lastPulse:99,since:98,last_motion:92}
 run('show(d)')
 assert.match(dom.device.innerHTML,/Live pulse<[^>]+><[^>]+>Receiving/)
 assert.match(dom.device.innerHTML,/Motion<[^>]+><[^>]+>Waiting/)
 run('inventory({standard:3,realtime:5,battery:1,"vendor-battery":3,motion:2})')
 assert.match(dom.inventory.innerHTML,/Pulse 8/)
 assert.match(dom.inventory.innerHTML,/Battery 4/)
 ctx.d.thresholds=[90,120,140,160,180]
 run('pulse={t:Date.now()/1000,v:95};currentPulse()')
 assert.equal(dom.pulseZone.textContent,'Z1')
 run('pulse={t:Date.now()/1000-7,v:190};currentPulse()')
 assert.equal(dom.pulseZone.hidden,true)
 assert.equal(dom.pulseNow.textContent,'—')
 assert.match(dom.pulseState.textContent,/Last 190 bpm/)
 for(const button of dom.tabs.children){
  button.onclick()
  assert.match(dom.primary.innerHTML,/svg/)
  assert(!/NaN|undefined/.test(dom.primary.innerHTML))
 }
 assert.match(links[0].href,/#local/)
 ctx.d.battery={n:0,points:[]}
 run('show(d)')
 assert.match(dom.primary.innerHTML,/No battery/)
 run('light={t:81,wave:{A:[],B:[],C:[1,2],D:[3,4],ppg:[]}};lightIndex=0;lanes()')
 assert.equal(dom.lane.hidden,false)
 assert.match(dom.lightLabel.textContent,/Channel C/)
 run('cycleLight()')
 assert.match(dom.lightLabel.textContent,/Channel D/)
 assert.match(dom.light.innerHTML,/svg/)
 assert.match(dom.lightLabel.textContent,/2 positions/)
 run('cycleLight()')
 assert.match(dom.lightLabel.textContent,/2 lanes overlaid/)
 run('light={t:82,wave:{A:[],B:[],C:[],D:[],ppg:[]}};lanes()')
 assert.match(dom.light.textContent,/No samples/)
}
exercise('monitor.html',false)
if(process.argv[2])exercise(process.argv[2],true)
// Berlin's fall-back day has two distinct observations labelled 02:15.
const coach=fs.readFileSync('coach.js','utf8')
const stress=vm.runInNewContext(coach.slice(coach.indexOf('let zone='),coach.indexOf('const colors='))+
 coach.slice(coach.indexOf('function stressSeries('),coach.indexOf('function render('))+"useZone('Europe/Berlin');stressSeries")
const october=Date.parse('2026-10-25T00:00:00+02:00')/1000
const first=october+135*60,second=first+3600
const [longDay,active]=stress({stressDay:[october,october+90000],trace:[[first,1.5]],stressActive:[second]})
assert.equal(longDay.length,300)
assert.equal(longDay[27][0],'02:15 (1)')
assert.equal(longDay[27][1],1.5)
assert(!active.has(longDay[27][0]))
assert.equal(longDay[39][1],null)
assert(active.has('02:15 (2)'))
const march=Date.parse('2026-03-29T00:00:00+01:00')/1000
const [shortDay]=stress({stressDay:[march,march+82800],trace:[]})
assert.equal(shortDay.length,276)
assert.equal(shortDay[24][0],'03:00')
console.log('Monitor logic passed')
