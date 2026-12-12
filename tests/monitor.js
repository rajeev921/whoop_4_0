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
 assert.match(dom.light.textContent,/No samples/)
 assert.match(dom.lightLabel.textContent,/Channel A/)
 run('cycleLight();cycleLight()')
 assert.match(dom.light.innerHTML,/svg/)
 assert.match(dom.lightLabel.textContent,/2 positions/)
}
exercise('monitor.html',false)
if(process.argv[2])exercise(process.argv[2],true)
console.log('Monitor logic passed')
