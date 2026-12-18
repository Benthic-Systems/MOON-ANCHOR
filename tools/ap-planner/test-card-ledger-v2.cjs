'use strict';
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync(path.join(__dirname,'card-ledger-v2.html'),'utf8');
const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
class Element {
 constructor(){this.value='';this.textContent='';this.children=[];this.events={};this.style={};this.disabled=false;this.validity={badInput:false}}
 append(...items){this.children.push(...items)}
 replaceChildren(...items){this.children=items}
 setAttribute(k,v){this[k]=v}
 addEventListener(k,fn){this.events[k]=fn}
 dispatch(k){return this.events[k]?.()}
 before(x){this.previous=x;x.parent=this}
 remove(){if(this.parent)this.parent.previous=undefined}
 focus(){} select(){}
}
const ids=['budget','max-cards','cards','status','summary','results','metrics','copy','calculate','example','sort-order','more'];
const els=Object.fromEntries(ids.map(id=>[id,new Element()]));
els.budget.value='5';
els.cards.value='Quick Step | 0\nCopper Guard | 2\nMoonlit Feint | 3\nEmber Arc | 4';
const document={querySelector:s=>els[s.slice(1)],createElement:()=>new Element()};
vm.runInNewContext(script,{document,navigator:{},window:{isSecureContext:false}});
let count=0;
function test(name,fn){fn();count++;process.stdout.write('PASS '+name+'\n')}
function calculate(b,c,cap=''){els.budget.value=b;els.cards.value=c;els['max-cards'].value=cap;els.calculate.dispatch('click')}
test('synthetic example',()=>assert.equal(els.summary.textContent,'9 matching sets'));
test('duplicate names remain distinct slots',()=>{calculate('2','A | 1\nA | 1');assert.equal(els.summary.textContent,'3 matching sets');assert.match(els.results.children[2].children[0].textContent,/slot 2/)});
test('zero cost and exact budget',()=>{calculate('2','Free | 0\nCost | 2');assert.equal(els.summary.textContent,'3 matching sets')});
test('what-if cap filters subsets',()=>{calculate('2','A | 1\nB | 1','1');assert.equal(els.summary.textContent,'2 matching sets');assert.match(els.metrics.children[1].textContent,/What-if cap 1/)});
test('invalid caps rejected',()=>{for(const cap of ['0','13','1.5','-1','1e1']){calculate('5','A | 1',cap);assert.equal(els.copy.disabled,true);assert.match(els.status.textContent,/What-if maximum/)}});
test('browser badInput on blank optional cap rejected',()=>{
 els['max-cards'].validity.badInput=true;
 try{
  calculate('5','A | 1','');
  assert.equal(els.copy.disabled,true);
  assert.match(els.status.textContent,/What-if maximum/);
 }finally{els['max-cards'].validity.badInput=false}
});
test('invalid budgets rejected',()=>{for(const b of ['1.5','100001','-1','']){calculate(b,'A | 1');assert.equal(els.copy.disabled,true);assert.match(els.status.textContent,/AP budget/)}});
test('invalid card input rejected',()=>{for(const c of ['A','A | -1','A | 1.5',' | 1','A | 1 | 2']){calculate('5',c);assert.equal(els.copy.disabled,true);assert.match(els.status.textContent,/Slot/)}});
test('no affordable combinations',()=>{calculate('0','A | 1');assert.equal(els.summary.textContent,'0 matching sets');assert.match(els.results.children[0].textContent,/No nonempty/)});
test('reset clears cap',()=>{calculate('2','A | 1','1');els.example.dispatch('click');assert.equal(els['max-cards'].value,'');assert.equal(els.summary.textContent,'9 matching sets')});
test('editing invalidates stale results',()=>{els.cards.dispatch('input');assert.equal(els.copy.disabled,true);assert.equal(els.results.children.length,0)});
test('each parameter invalidates results',()=>{
 for(const field of ['budget','max-cards','cards']){
  calculate('3','A | 1');
  els[field].dispatch('input');
  assert.equal(els.copy.disabled,true);
  assert.equal(els.results.children.length,0);
 }
});
test('empty and oversized hands rejected',()=>{
 for(const cards of ['', '  \n  ', Array.from({length:13},(_,i)=>'Card '+i+' | 0').join('\n')]){
  calculate('0',cards);
  assert.equal(els.copy.disabled,true);
  assert.match(els.status.textContent,/1 to 12/);
 }
});
test('maximum hand and cap include every zero-cost subset',()=>{
 const cards=Array.from({length:12},(_,i)=>'Card '+i+' | 0').join('\n');
 calculate('0',cards,'12');
 assert.equal(els.summary.textContent,'4095 matching sets');
 assert.equal(els.results.children.length,100);
 assert.equal(els.more.hidden,false);
 while(!els.more.hidden)els.more.dispatch('click');
 assert.equal(els.results.children.length,4095);
 calculate('0',cards,'1');
 assert.equal(els.summary.textContent,'12 matching sets');
});
test('subset counts agree with independent recursive enumeration',()=>{
 const costs=[0,1,2,3,4,5],budget=6,cap=3;
 let count=0;
 function visit(index,sum,size){
  if(sum>budget||size>cap)return;
  if(index===costs.length){if(size)count++;return}
  visit(index+1,sum,size);
  visit(index+1,sum+costs[index],size+1);
 }
 visit(0,0,0);
 calculate(String(budget),costs.map((n,i)=>'Card '+i+' | '+n).join('\n'),String(cap));
 assert.equal(els.results.children.length,count);
});
test('sort order changes without losing sets',()=>{
 els['sort-order'].value='high';calculate('3','A | 1\nB | 2');
 assert.match(els.results.children[0].children[0].textContent,/A \[slot 1\] \+/);
 els['sort-order'].value='few';els['sort-order'].dispatch('change');
 assert.match(els.results.children[0].children[0].textContent,/A \[slot 1\]/);
 els.example.dispatch('click');
});
test('card names render as text',()=>{
 calculate('1','<img src=x onerror=alert(1)> | 1');
 assert.equal(els.results.children[0].children[0].textContent,'<img src=x onerror=alert(1)> [slot 1]');
});
(async()=>{calculate('2','A | 1','1');await els.copy.dispatch('click');test('offline copy includes what-if cap',()=>{assert.match(els.results.previous.value,/What-if cap: 1/);assert.match(els.status.textContent,/selected/)});els.budget.dispatch('input');test('copy fallback box cleared with stale results',()=>assert.equal(els.results.previous,undefined));console.log(count+' tests passed')})().catch(e=>{console.error(e);process.exitCode=1});
