// UI logic checks against standalone exports, independent of BLE.
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
function check(path){
 const html=fs.readFileSync(path,'utf8');
 assert.match(html,/CSV exports are unencrypted/);
 const src=html.split('<script>')[1].split('</script>')[0];
 const dom={};
 const el=id=>dom[id]??={value:id==='filter'?'all':'',style:{},clientWidth:320,
  setAttribute(){},querySelector(){return {getBoundingClientRect:()=>({left:0,width:300})}}};
 const ctx=vm.createContext({document:{getElementById:el},window:{addEventListener(){}}});
 const run=code=>vm.runInContext(code,ctx);
 run(src);
 const n=run('lanes.length');
 assert.match(el('mode').textContent,/Simulated/);
 if(n){
   for(let f of run('lanes')){
     el('lane').value=f.key;el('lane').onchange();
     assert(!el('plot').innerHTML.includes('NaN'));
     el('plot').onpointermove({clientX:150});
     assert.match(el('readout').textContent,/Sample/);
     if(!el('prev').disabled){el('prev').onclick();el('next').onclick()}
   }
 }else assert(el('save').hidden);
 for(let v of ['all','present','flat','absent']){
   el('filter').value=v;el('filter').onchange();
   assert(!el('rows').innerHTML.includes('undefined'));
 }
 console.log(n,'waveform selectors tested');
}
process.argv.slice(2).forEach(check);
