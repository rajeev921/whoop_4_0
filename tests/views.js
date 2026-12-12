// Exercise the exact scripts embedded in offline HTML, with an in-memory UI adapter.
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
let src=fs.readFileSync(process.argv[2],'utf8').split('<script>')[1].split('</script>')[0]
let dom={},storage={}
function el(){return {clientWidth:330,children:Array(9).fill({}),style:{},setAttribute(){},parentElement:{scrollTop:0},click(){},innerHTML:'',textContent:'',getBoundingClientRect:()=>({left:0})}}
global.document={createElement:el,getElementById:id=>dom[id]??=el(),querySelector:el}
global.window={addEventListener(){},scrollTo(){}}
global.localStorage={getItem:k=>storage[k],setItem:(k,v)=>storage[k]=v}
const run=code=>vm.runInThisContext(code)
run(src)
assert.equal(dom.msg?.textContent||'','')
assert.match(dom.mode.textContent,/Simulated/)
assert.match(dom.footer.textContent,/exports are unencrypted/)
assert.match(dom.content.innerHTML,/Daily review/)
assert.match(dom.content.innerHTML,/similar nights/)
assert.match(dom.content.innerHTML,/Which differences persist/)
assert.equal(run('stats.length'),42)
assert.equal(run('stats.at(-1).pulse'),54.5)
assert.equal(run('stats.at(-1).rest'),465)
assert.equal(run('stats.at(-1).tcxMinutes'),35)
assert.equal(run('weekly(index).a.n'),7)
assert.equal(run('weekly(index).b.n'),27)
assert.equal(run('weekly(1).b.n'),0)
assert.equal(run('comparison(2)'),null)
assert(run('comparison(index).closest.every(x=>x.j<index)'))
assert.equal(run('weeklyGaps(index)'),30)
assert.equal(run('calcVol({sets:4,reps:5,kg:40})'),800)
assert(!run('training({length:288,bins:[]}).full'))
assert.equal(run('training({length:288,bins:[]}).load'),null)
assert.equal(run('training({length:288,bins:[[0,0,120,null,1,null,null,300],[300,1,140,null,1,null,null,300],[900,3,155,null,1,null,null,300]]}).bouts.length'),0)
assert(run('deviations(index).every(x=>x.n>=3&&x.ref>=4)'))
assert(run('evaluate(240,true,1,"Training").n<evaluate(240,true,1,"").n'))
assert.equal(run('control'),"")
run('let orig=book[days[index].date];book[days[index].date]={value:{bed:"23:00",wake:"07:00",awake:20}}')
assert.equal(run('restWindow(index).rest'),460)
run('book[days[index].date]=orig')
for(let k of run('Object.keys(metrics)')){
 run("trend='"+k+"';go(5)")
 assert(!dom.content.innerHTML.includes('NaN'))
}
console.log('Overnight, activity, import, model, gap and sensitivity checks passed.')
run('go(0)')
assert.match(dom.content.innerHTML,/stood out/)
for(let i=0;i<9;i++){
 run('go('+i+')')
 let body=dom.content.innerHTML
 if(i===8)assert.match(body,/exports are unencrypted/)
 assert(!body.includes('NaN')&&!body.includes('undefined'))
 console.log('View',i,body.length)
 if(process.env.PREVIEW_DIR)fs.writeFileSync(process.env.PREVIEW_DIR+'/tab'+i+'.html',body)
}
assert(run('twins().length')>0)
assert.equal(run('contrasts().length'),5)
assert(run('contrasts()[0].j')>=0)
assert(run('contrasts().every((r,i,a)=>a.slice(0,i).every(x=>Math.abs(x.j-r.j)>=12))'))
assert(run('contrasts().every(r=>r.k<=r.n&&(r.k>=4||r.m===null))'))
assert(run('events().length')>2)
assert(run('pairs().matched.length')>3)
assert(run("pairs().matched.every(r=>Math.abs(r.a.i-r.b.i)%7===0)"))
run("go(3);setEntry(0,-1)")
assert(!run("notes.some(x=>x.date===days[0].date&&x.tag===tag)"))
run("setEntry(0,1);go(0);$('day').onpointermove({clientX:150})")
assert.match(dom['day-read'].textContent,/prior days/)
run("quality=285; useMotion=true; compare=3;render();")
for(let k of run('Object.keys(labels)')){
 run("key='"+k+"';heatKey=key;go(0);go(1)")
 assert(!dom.content.innerHTML.includes('NaN'))
}
run("prepare({...db,days:[{date:'2026-10-25',length:300,bins:[]}],notes:[]});compare=-1")
for(let i=0;i<9;i++){run('go('+i+')');assert(!dom.content.innerHTML.includes('NaN'))}
console.log('Filters, journal, comparison, pointer inspection and empty data passed.')


const pocket=fs.readFileSync(__dirname+'/../pocket.html','utf8').split('<script>')[1].split('</script>')[0]
const pc=vm.createContext({document:{getElementById:el,addEventListener(){}},window:{addEventListener(){}},console})
vm.runInContext(pocket,pc)
assert.equal(vm.runInContext('parse([16,70,0,4]).ms',pc),1000)
assert.equal(vm.runInContext('parse([1,20,1]).hr',pc),276)
assert.equal(vm.runInContext('parse([4,80]).off',pc),true)
assert.throws(()=>vm.runInContext('parse([16,70,1])',pc))
console.log('Phone script and Bluetooth measurement decoder passed.')
