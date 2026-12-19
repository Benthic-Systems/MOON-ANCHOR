'use strict';
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict'),os=require('node:os'),childProcess=require('node:child_process'),crypto=require('node:crypto');
const buildSite=require(path.join(__dirname,'build-site.cjs'));
const html=fs.readFileSync(path.join(__dirname,'card-ledger-v2.html'),'utf8');
const dataScript=fs.readFileSync(path.join(__dirname,'card-data.js'),'utf8');

function matchesSelector(el,selector){
	const s=String(selector).trim();
	if(s.startsWith('#'))return el.id===s.slice(1);
	if(s.startsWith('.'))return String(el.className||'').split(/\s+/).includes(s.slice(1));
	return String(el.tagName||'').toLowerCase()===s.toLowerCase();
}
class Element {
	constructor(tag='DIV'){
		this.tagName=String(tag).toUpperCase();
		this.id='';this.className='';this.value='';this.textContent='';
		this.children=[];this.events={};this.style={};this.disabled=false;this.hidden=false;
		this.readOnly=false;this.validity={badInput:false};this.attributes={};this.dataset={};
		this.parent=null;this.previous=undefined;
		const self=this;
		this.classList={
			add(...cs){const set=new Set(String(self.className||'').split(/\s+/).filter(Boolean));for(const c of cs)set.add(c);self.className=[...set].join(' ');},
			remove(...cs){const drop=new Set(cs);self.className=String(self.className||'').split(/\s+/).filter(c=>c&&!drop.has(c)).join(' ');},
			contains(c){return String(self.className||'').split(/\s+/).includes(c);},
			toggle(c,force){
				const has=this.contains(c),on=force===undefined?!has:!!force;
				if(on)this.add(c);else this.remove(c);
				return on;
			}
		};
	}
	get textContent(){return this._textContent||'';}
	set textContent(v){this._textContent=v==null?'':String(v);}
	get innerHTML(){return this._innerHTML||'';}
	set innerHTML(v){
		const s=String(v);
		if(s===''){this._innerHTML='';this.children=[];return;}
		throw new Error('innerHTML must not be used to render card/search/filter data');
	}
	insertAdjacentHTML(){throw new Error('insertAdjacentHTML must not be used to render card/search/filter data');}
	append(...items){
		for(const item of items){
			if(item&&typeof item==='object'){item.parent=this;this.children.push(item);}
			else{const t=new Element('#text');t.textContent=String(item);t.parent=this;this.children.push(t);}
		}
	}
	replaceChildren(...items){this.children=[];this.append(...items);}
	setAttribute(k,v){this.attributes[k]=String(v);this[k]=v;}
	getAttribute(k){return Object.prototype.hasOwnProperty.call(this.attributes,k)?this.attributes[k]:null;}
	removeAttribute(k){delete this.attributes[k];delete this[k];}
	addEventListener(k,fn){(this.events[k]||(this.events[k]=[])).push(fn);}
	removeEventListener(k,fn){if(this.events[k])this.events[k]=this.events[k].filter(f=>f!==fn);}
	dispatch(k,ev){
		const event=Object.assign({type:k,target:this,currentTarget:this,preventDefault(){},stopPropagation(){}},ev||{});
		const list=this.events[k]||[];
		const results=list.map(fn=>fn.call(this,event));
		if(results.some(r=>r&&typeof r.then==='function'))return Promise.all(results);
		return results.length<=1?results[0]:results[results.length-1];
	}
	click(){return this.dispatch('click');}
	before(x){this.previous=x;x.parent=this;}
	remove(){
		if(this.parent){
			if(this.parent.previous===this)this.parent.previous=undefined;
			const i=this.parent.children.indexOf(this);
			if(i>=0)this.parent.children.splice(i,1);
		}
		this.parent=null;
	}
	focus(){} blur(){} select(){}
	querySelectorAll(selector){
		const out=[];
		const walk=node=>{
			for(const child of node.children||[]){
				if(matchesSelector(child,selector))out.push(child);
				walk(child);
			}
		};
		walk(this);
		return out;
	}
	querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
}

const ids=[
	'budget','turns','budget-dec','budget-inc','turns-dec','turns-inc','max-cards','cards','cards-error','status','summary','results','metrics','copy','calculate','example','sort-order','more',
	'servant-select','level-select','category-filter','keyword-filter','card-search',
	'library-summary','library','library-status','starter-deck','rules-facts','slot-count',
	'load-starter',
	'preset-name','preset-save','preset-select','preset-load','preset-delete','preset-status',
	'cap-max','slot-max','turn-max','starter-max','library-starter-size','library-slot-max','starter-note'
];
const DEFAULT_CARDS='Slash | 1\nFlower Storm | 1\nHard Strike | 2\nRosa Shield | 1';
function createSandbox(){
	const els=Object.fromEntries(ids.map(id=>[id,new Element()]));
	els.budget.value='5';
	els.turns.value='1';
	els['max-cards'].value='';
	els.cards.value=DEFAULT_CARDS;
	els['sort-order'].value='low';
	els['servant-select'].value='saber-nero';
	els['level-select'].value='1';
	els['category-filter'].value='all';
	els['keyword-filter'].value='all';
	els['card-search'].value='';
	const document={
		documentElement:new Element('html'),
		querySelector(s){
			if(typeof s==='string'&&s[0]==='#')return els[s.slice(1)]||null;
			return null;
		},
		querySelectorAll(s){
			const one=this.querySelector(s);
			return one?[one]:[];
		},
		getElementById(id){return els[id]||null;},
		createElement(tag){return new Element(tag);},
		createTextNode(text){const e=new Element('#text');e.textContent=String(text);return e;}
	};
	const nav={};
	const location={hash:''};
	const history={replaceState(state,title,url){location.hash=String(url||'')}};
	const storage=(()=>{const map=new Map();return{
		getItem:key=>map.has(String(key))?map.get(String(key)):null,
		setItem:(key,value)=>map.set(String(key),String(value)),
		removeItem:key=>map.delete(String(key)),
		clear:()=>map.clear()
	}})();
	const win={isSecureContext:false,document,navigator:nav,confirm:()=>true,location,history,localStorage:storage};
	const sandbox={document,navigator:nav,window:win,console,setTimeout,clearTimeout};
	vm.createContext(sandbox);
	return {els,document,nav,win,sandbox};
}
const mainCtx=createSandbox();
const {els,document,nav,win,sandbox}=mainCtx;
vm.runInContext(dataScript,sandbox,{filename:'card-data.js'});
const inlineScripts=[...html.matchAll(/<script(?![^>]*\bsrc\s*=)[^>]*>([\s\S]*?)<\/script>/gi)].map(m=>m[1]).filter(s=>s.trim());
assert.ok(inlineScripts.length>=1,'card-ledger-v2.html must contain an inline script');
for(const code of inlineScripts)vm.runInContext(code,sandbox,{filename:'card-ledger-v2.html'});
const inlineScript=inlineScripts.join('\n');
const DATA=win.AP_PLANNER_DATA;

function descendants(node){
	const out=[];
	for(const child of node.children||[]){out.push(child);out.push(...descendants(child));}
	return out;
}
function ownTexts(node){
	const out=[];
	if(typeof node.textContent==='string'&&node.textContent.trim())out.push(node.textContent.trim());
	for(const child of node.children||[])out.push(...ownTexts(child));
	return out;
}
function allText(node){return ownTexts(node).join(' ').replace(/\s+/g,' ');}
function hasOwn(o,k){return Object.prototype.hasOwnProperty.call(o,k);}
function availableAt(cards,level){
	const key=String(level);
	return cards.filter(c=>c&&c.costByLevel&&hasOwn(c.costByLevel,key));
}
function cardByName(servant,name){return servant.cards.find(c=>c.name===name);}
function expectedVisible(servant,level,category,keyword,search){
	const q=String(search||'').toLowerCase();
	return availableAt(servant.cards,level).filter(c=>
		(category==='all'||c.category===category)&&
		(keyword==='all'||c.keyword===keyword)&&
		(!q||String(c.name).toLowerCase().includes(q))
	);
}
function cardScore(item,name){
	let score=0;
	const aria=el=>String((el.getAttribute&&el.getAttribute('aria-label'))||el['aria-label']||'');
	for(const node of [item,...descendants(item)]){
		if(aria(node)==='Add '+name+' to card slots')score=Math.max(score,6);
	}
	for(const t of ownTexts(item)){
		if(t===name)score=Math.max(score,5);
		else if(t.startsWith(name)&&!/[A-Za-z0-9]/.test(t.charAt(name.length)||''))score=Math.max(score,4);
		else if(t.includes(name))score=Math.max(score,1);
	}
	const joined=allText(item);
	if(joined.includes(name))score=Math.max(score,0.5);
	return score;
}
function findCard(name){
	let best=null,bestScore=0;
	for(const item of els.library.children){
		const score=cardScore(item,name);
		if(score>bestScore){best=item;bestScore=score;}
	}
	return best;
}
function isCardRendered(name){
	return els.library.children.some(item=>cardScore(item,name)>=4);
}
function findAddButton(card){
	const nodes=[card,...descendants(card)];
	const labelled=nodes.find(n=>{
		if(String(n.tagName).toUpperCase()!=='BUTTON')return false;
		const label=String((n.getAttribute&&n.getAttribute('aria-label'))||n['aria-label']||'');
		return label.startsWith('Add ')||/^Add$/i.test(String(n.textContent||'').trim());
	});
	return labelled||nodes.find(n=>String(n.tagName).toUpperCase()==='BUTTON')||null;
}
function countAddButtons(root){
	return descendants(root).filter(n=>String(n.tagName).toUpperCase()==='BUTTON').length;
}
function clickAdd(name){
	const card=findCard(name);
	assert.ok(card,'card not rendered: '+name);
	const button=findAddButton(card);
	assert.ok(button,'Add button not found for '+name);
	button.dispatch('click');
}
function displayedCost(name){
	const item=findCard(name);
	assert.ok(item,'card not rendered: '+name);
	const m=allText(item).match(/(\d+)\s*AP\b/);
	assert.ok(m,'cost label not found for '+name+' in: '+allText(item));
	return Number(m[1]);
}
function assertCardCost(name,cost){assert.equal(displayedCost(name),cost,name+' should show '+cost+' AP');}
function librarySummaryText(visibleCount,availableCount,totalCount,level){
	return visibleCount===availableCount
		?availableCount+' available at level '+level+' ('+totalCount+' total)'
		:'Showing '+visibleCount+' of '+availableCount+' available at level '+level+' ('+totalCount+' total)';
}
function assertLibraryMatches(servant,level,expected){
	const available=availableAt(servant.cards,level).length;
	const total=servant.cards.length;
	assert.equal(els.library.children.length,expected.length,'rendered card count');
	assert.equal(els['library-summary'].textContent,librarySummaryText(expected.length,available,total,level));
	for(const card of expected)assert.ok(findCard(card.name),'missing rendered card '+card.name);
	if(expected.length<available){
		const shown=new Set(expected.map(c=>c.name));
		const missing=availableAt(servant.cards,level).find(c=>!shown.has(c.name));
		if(missing)assert.equal(isCardRendered(missing.name),false,'unexpected card rendered: '+missing.name);
	}
}
function changeServant(id){els['servant-select'].value=id;els['servant-select'].dispatch('change');}
function changeLevel(level){els['level-select'].value=String(level);els['level-select'].dispatch('change');}
function changeCategory(v){els['category-filter'].value=v;els['category-filter'].dispatch('change');}
function changeKeyword(v){els['keyword-filter'].value=v;els['keyword-filter'].dispatch('change');}
function typeSearch(v){els['card-search'].value=v;els['card-search'].dispatch('input');}
function resetLibraryToSaber(){
	changeServant(DATA.servants[0].id);
	changeLevel('1');
}
function prepareDefault(){
	resetLibraryToSaber();
	els.budget.value='5';
	els.turns.value='1';
	els['max-cards'].value='';
	els['sort-order'].value='low';
	els.cards.value=DEFAULT_CARDS;
	els.cards.dispatch('input');
	els.calculate.dispatch('click');
}

let count=0;
function test(name,fn){fn();count++;process.stdout.write('PASS '+name+'\n');}
function calculate(b,c,cap=''){els.budget.value=b;els.cards.value=c;els['max-cards'].value=cap;els.calculate.dispatch('click');}
function escapeRegExp(text){return String(text).replace(/[.*+?^${}()|[\]\\]/g,'\\$&');}
function countMatches(text,re){return (String(text).match(re)||[]).length;}
function tagById(id){
	const re=new RegExp(`<[a-z][a-z0-9-]*\\b[^>]*\\bid=["']${escapeRegExp(id)}["'][^>]*>`,'i');
	const m=html.match(re);
	assert.ok(m,'missing tag with id="'+id+'"');
	return m[0];
}
function textareaValueById(id){
	const re=new RegExp(`<textarea\\b[^>]*\\bid=["']${escapeRegExp(id)}["'][^>]*>([\\s\\S]*?)</textarea>`,'i');
	const m=html.match(re);
	assert.ok(m,'missing textarea with id="'+id+'"');
	return m[1].replace(/\r\n/g,'\n');
}
function optionValues(selectId){
	const re=new RegExp(`<select\\b[^>]*\\bid=["']${escapeRegExp(selectId)}["'][^>]*>([\\s\\S]*?)</select>`,'i');
	const m=html.match(re);
	assert.ok(m,'missing select with id="'+selectId+'"');
	return [...m[1].matchAll(/<option\b[^>]*\bvalue=["']([^"']*)["'][^>]*>/gi)].map(x=>x[1]);
}
function renderedOptionValues(id){return els[id].children.map(child=>child.value);}

// Initial / bundled-data context
test('default Saber sample produces 15 matching sets',()=>{
	assert.equal(els.summary.textContent,'15 matching sets');
	assert.equal(els.results.children.length,15);
	assert.equal(els.copy.disabled,false);
});
test('rules facts are populated from bundled data',()=>{
	const text=els['rules-facts'].textContent;
	const tokens=['HandMax 12','DrawNumber 5','DeckMax 10','SameCommandMax 4','DeckEditCommandMaxPerCategory 8'];
	let previous=-1;
	for(const token of tokens){
		const index=text.indexOf(token);
		assert.ok(index>previous,'rules-facts should contain '+token+' in order; got: '+text);
		previous=index;
	}
});
test('starter deck summarizes Saber starter deck',()=>{
	const text=els['starter-deck'].textContent;
	assert.match(text,/Starter deck \(13 cards, 12 AP\):/);
	assert.match(text,/13 cards/);
	assert.match(text,/12 AP/);
	assert.match(text,/Slash ×4 \(1 AP\)/);
});
test('results flag starter-deck draws',()=>{
	resetLibraryToSaber();
	calculate('20','Slash | 1\nHard Strike | 2');
	for(const entry of els.results.children)assert.match(allText(entry),/Starter draw/);
	calculate('20','Not a starter card | 0');
	assert.doesNotMatch(allText(els.results.children[0]),/Starter draw/);
});
test('starter draws respect starter deck copy counts',()=>{
	resetLibraryToSaber();
	calculate('20','Hard Strike | 2\nHard Strike | 2');
	assert.equal(els.summary.textContent,'3 matching sets');
	const flagged=els.results.children.filter(entry=>/Starter draw/.test(allText(entry)));
	assert.equal(flagged.length,2,'only the single-copy sets are legal draws');
});
test('starter draw metric counts flagged sets',()=>{
	prepareDefault();
	assert.match(allText(els.metrics),/7 starter draws/);
});
test('switching servants refreshes starter draw flags',()=>{
	resetLibraryToSaber();
	calculate('20','Sword Slice | 1');
	assert.doesNotMatch(allText(els.results.children[0]),/Starter draw/);
	assert.match(allText(els.metrics),/0 starter draws/);
	changeServant('archer-emiya');
	assert.equal(els['servant-select'].value,'archer-emiya');
	assert.match(els['starter-deck'].textContent,/Sword Slice/);
	assert.match(allText(els.results.children[0]),/Starter draw/);
	assert.match(allText(els.metrics),/1 starter draw/);
	changeServant('saber-nero');
	assert.doesNotMatch(allText(els.results.children[0]),/Starter draw/);
	assert.match(allText(els.metrics),/0 starter draws/);
});
test('load starter deck fills slots up to the hand limit',()=>{
	prepareDefault();
	const saber=DATA.servants[0];
	els['load-starter'].dispatch('click');
	const expected=saber.starterDeck.slots.slice(0,DATA.rules.HandMax);
	assert.equal(els.cards.value,expected.map(s=>s.name+' | '+s.cost).join('\n'));
	assert.equal(els['slot-count'].textContent,DATA.rules.HandMax+' / '+DATA.rules.HandMax+' slots');
	assert.match(els['library-status'].textContent,new RegExp('Loaded '+expected.length+' of '+saber.starterDeck.slots.length+' starter cards'));
	assert.match(els['library-status'].textContent,new RegExp('hand limit '+DATA.rules.HandMax));
	assert.equal(els['library-status'].className,'hint');
	assert.equal(els.summary.textContent,'Parameters changed. Calculate to refresh the ledger.');
	assert.equal(els.results.children.length,0);
	prepareDefault();
});
test('loading a starter deck preserves edits when replacement is declined',()=>{
	prepareDefault();
	const previous=win.confirm;
	let prompts=0;
	try{
		win.confirm=()=>{prompts++;return false;};
		els.cards.value='Custom | 3';
		els['load-starter'].dispatch('click');
		assert.equal(prompts,1);
		assert.equal(els.cards.value,'Custom | 3');
			win.confirm=()=>{prompts++;return true;};
		els['load-starter'].dispatch('click');
		assert.equal(prompts,2);
		assert.notEqual(els.cards.value,'Custom | 3');
	}finally{win.confirm=previous;prepareDefault();}
});
test('loading into empty or default slots needs no confirmation',()=>{
	prepareDefault();
	const previous=win.confirm;
	try{
		win.confirm=()=>{throw Error('Unexpected confirmation');};
		els['load-starter'].dispatch('click');
		els.cards.value='';
		els['load-starter'].dispatch('click');
		assert.ok(els.cards.value.length);
	}finally{win.confirm=previous;prepareDefault();}
});
test('load starter deck follows the selected servant',()=>{
	const archer=DATA.servants.find(s=>s.id==='archer-emiya');
	changeServant('archer-emiya');
	els['load-starter'].dispatch('click');
	const expected=archer.starterDeck.slots.slice(0,DATA.rules.HandMax);
	assert.equal(els.cards.value,expected.map(s=>s.name+' | '+s.cost).join('\n'));
	prepareDefault();
});
test('load starter deck loads a full deck when the hand limit allows it',()=>{
	const custom=createSandbox();
	const customData=JSON.parse(JSON.stringify(DATA));
	customData.rules.HandMax=20;
	custom.win.AP_PLANNER_DATA=customData;
	for(const code of inlineScripts)vm.runInContext(code,custom.sandbox,{filename:'card-ledger-v2.html (custom data)'});
	custom.els['load-starter'].dispatch('click');
	const saber=customData.servants[0];
	assert.equal(custom.els.cards.value,saber.starterDeck.slots.map(s=>s.name+' | '+s.cost).join('\n'));
	assert.match(custom.els['library-status'].textContent,/Loaded all 13 starter cards/);
});
test('slot count defaults to 4 / 12 slots',()=>{
	assert.equal(els['slot-count'].textContent,'4 / 12 slots');
});
test('dynamic limit spans and max attribute initialize from data',()=>{
	assert.equal(els['cap-max'].textContent,String(DATA.rules.HandMax));
	assert.equal(els['slot-max'].textContent,String(DATA.rules.HandMax));
	assert.equal(els['starter-max'].textContent,'13');
	assert.equal(els['library-starter-size'].textContent,'13');
	assert.equal(els['library-slot-max'].textContent,String(DATA.rules.HandMax));
	assert.equal(els['max-cards'].max,String(DATA.rules.HandMax));
});
test('dynamic limit spans derive from injected data values',()=>{
	const custom=createSandbox();
	const customData=JSON.parse(JSON.stringify(DATA));
	customData.rules.HandMax=7;
	for(const servant of customData.servants)servant.starterDeck.size=9;
	custom.win.AP_PLANNER_DATA=customData;
	for(const code of inlineScripts)vm.runInContext(code,custom.sandbox,{filename:'card-ledger-v2.html (custom data)'});
	assert.equal(custom.els['cap-max'].textContent,'7');
	assert.equal(custom.els['slot-max'].textContent,'7');
	assert.equal(custom.els['library-slot-max'].textContent,'7');
	assert.equal(custom.els['starter-max'].textContent,'9');
	assert.equal(custom.els['library-starter-size'].textContent,'9');
	assert.equal(custom.els['max-cards'].max,'7');
});
test('filter options are generated from injected data',()=>{
	const custom=createSandbox();
	const customData=JSON.parse(JSON.stringify(DATA));
	customData.servants[0].id='custom-id';
	customData.servants[0].name='Custom Servant';
	customData.servants[0].cards[0].category='Cosmic';
	customData.servants[0].cards[0].keyword='Void';
	customData.servants[0].cards[0].costByLevel={'9':1};
	custom.win.AP_PLANNER_DATA=customData;
	for(const code of inlineScripts)vm.runInContext(code,custom.sandbox,{filename:'card-ledger-v2.html (custom data)'});
	const values=id=>custom.els[id].children.map(child=>child.value);
	assert.equal(values('servant-select')[0],'custom-id');
	assert.ok(values('servant-select').includes('custom-id'));
	assert.ok(values('category-filter').includes('Cosmic'));
	assert.ok(values('keyword-filter').includes('Void'));
	assert.ok(values('level-select').includes('9'));
});
test('library cards show mapped icons when available',()=>{
	const custom=createSandbox();
	custom.win.AP_PLANNER_ICONS={
		'saber-nero':{'Slash':'images/T_Ner_012_Icon.png'},
		common:{'Attack Boost':'images/T_Com_001_Icon.png'}
	};
	vm.runInContext(dataScript,custom.sandbox,{filename:'card-data.js'});
	for(const code of inlineScripts)vm.runInContext(code,custom.sandbox,{filename:'card-ledger-v2.html (icons)'});
	const items=custom.els.library.children;
	const byName=name=>items.find(item=>descendants(item).some(node=>node.textContent===name));
	const iconOf=item=>descendants(item).find(node=>String(node.tagName).toUpperCase()==='IMG');
	assert.equal(iconOf(byName('Slash')).src,'images/T_Ner_012_Icon.png');
	assert.equal(iconOf(byName('Attack Boost')).src,'images/T_Com_001_Icon.png');
	assert.equal(iconOf(byName('Back Attack')),undefined,'unmapped cards render no icon');
});
test('library initially renders Saber level 1 cards with Add buttons',()=>{
	const saber=DATA.servants[0];
	const expected=availableAt(saber.cards,1);
	assertLibraryMatches(saber,1,expected);
	for(const card of expected){
		const item=findCard(card.name);
		const btn=findAddButton(item);
		assert.ok(btn,'missing Add button for '+card.name);
		assert.equal(btn.type,'button','Add button type for '+card.name);
		const label=String((btn.getAttribute&&btn.getAttribute('aria-label'))||btn['aria-label']||'');
		assert.equal(label,'Add '+card.name+' to card slots');
		assert.match(allText(item),/\b\d+ AP\b/);
		assert.ok(allText(item).includes(card.category),'card should show category '+card.category);
	}
});
test('page loads card-data.js before inline script and uses updated caveat wording',()=>{
	const dataTag=html.search(/<script\s+src=["']card-data\.js["']\s*><\/script>/i);
	const inlineTag=html.search(/<script(?![^>]*\bsrc\s*=)[^>]*>/i);
	assert.ok(dataTag>=0,'missing script src="card-data.js"');
	assert.ok(inlineTag>dataTag,'card-data.js must load before inline script');
	assert.match(html,/<script src="card-data\.js"><\/script>/);
	assert.doesNotMatch(html,/Actual game AP and combo rules are unverified/i);
	assert.match(html,/demo battle tables/i);
	assert.match(html,/stage-specific AP/i);
});
test('static HTML: required IDs, script references, labels, buttons, and defaults',()=>{
	const idSet=new Set();
	for(const id of ids){
		const count=countMatches(html,new RegExp(`\\bid=["']${escapeRegExp(id)}["']`,'g'));
		assert.equal(count,1,'id="'+id+'" should appear exactly once in HTML');
		idSet.add(id);
	}
	const referenced=new Set();
	for(const m of inlineScript.matchAll(/\$\('#([^']+)'\)/g))referenced.add(m[1]);
	assert.ok(referenced.size>0,'expected $(\'#...\') references in inline script');
	for(const id of referenced)assert.ok(idSet.has(id),'inline script references missing id '+id);
	const labelTargets=[...html.matchAll(/<label\b[^>]*\bfor=["']([^"']+)["'][^>]*>/gi)].map(m=>m[1]);
	for(const target of labelTargets)assert.ok(idSet.has(target),'label for missing id '+target);
	for(const required of ['budget','turns','max-cards','cards','sort-order','servant-select','level-select','category-filter','keyword-filter','card-search'])
		assert.ok(labelTargets.includes(required),'missing label for '+required);
	const buttonTags=[...html.matchAll(/<button\b[^>]*>/gi)].map(m=>m[0]);
	assert.ok(buttonTags.length>=4,'expected static buttons in HTML');
	for(const tag of buttonTags)assert.match(tag,/\btype=["']button["']/, 'button must have type="button": '+tag);
	assert.match(tagById('budget'),/\bvalue=["']5["']/);
	assert.match(tagById('budget'),/\btype=["']number["']/);
	assert.match(tagById('turns'),/\btype=["']number["']/);
	for(const id of ['budget-dec','budget-inc','turns-dec','turns-inc'])assert.match(tagById(id),/\btype=["']button["']/);
	assert.match(tagById('budget-inc'),/aria-label=["']Increase AP per turn["']/);
	assert.match(tagById('budget-dec'),/aria-label=["']Decrease AP per turn["']/);
	assert.match(tagById('turns-inc'),/aria-label=["']Increase Turns["']/);
	assert.match(tagById('turns-dec'),/aria-label=["']Decrease Turns["']/);
	assert.match(tagById('turns'),/\bmax=["']100["']/);
	assert.match(tagById('turns'),/\bvalue=["']1["']/);
	assert.match(tagById('max-cards'),/\bmax=["']12["']/);
	assert.equal(textareaValueById('cards'),DEFAULT_CARDS);
	assert.match(html,/<span\b[^>]*\bid=["']slot-count["'][^>]*>4 \/ 12 slots<\/span>/);
	assert.match(html,/<span\b[^>]*\bid=["']cap-max["'][^>]*>12<\/span>/);
	assert.match(html,/<span\b[^>]*\bid=["']turn-max["'][^>]*>100<\/span>/);
	assert.match(html,/<span\b[^>]*\bid=["']slot-max["'][^>]*>12<\/span>/);
	assert.match(html,/<span\b[^>]*\bid=["']starter-max["'][^>]*>13<\/span>/);
	assert.match(html,/<span\b[^>]*\bid=["']library-starter-size["'][^>]*>13<\/span>/);
	assert.match(html,/<span\b[^>]*\bid=["']library-slot-max["'][^>]*>12<\/span>/);
	assert.match(tagById('copy'),/\bdisabled\b/);
	assert.match(tagById('more'),/\bhidden\b/);
	const dataTag=html.search(/<script\s+src=["']card-data\.js["']\s*><\/script>/i);
	const inlineTag=html.search(/<script(?![^>]*\bsrc\s*=)[^>]*>/i);
	assert.ok(dataTag>=0&&inlineTag>dataTag,'card-data.js must load before inline script');
	assert.doesNotMatch(html,/https?:\/\//i,'HTML must not reference external http(s) resources');
	assert.doesNotMatch(html,/\b(?:fetch|XMLHttpRequest|WebSocket|EventSource)\b/i,'HTML must not use network APIs');
	assert.doesNotMatch(html,/\b(?:innerHTML|insertAdjacentHTML)\b/i,'HTML must not use HTML injection APIs');
	assert.doesNotMatch(dataScript,/\b(?:innerHTML|insertAdjacentHTML)\b/i,'card-data.js must not use HTML injection APIs');
});
test('static HTML sets a restrictive CSP that still allows local data',()=>{
	const match=html.match(/<meta\b[^>]*http-equiv=["']Content-Security-Policy["'][^>]*>/i);
	assert.ok(match,'missing Content-Security-Policy meta tag');
	const contentMatch=match[0].match(/\bcontent=(?:"([^"]*)"|'([^']*)')/i);
	const content=contentMatch&&(contentMatch[1]!==undefined?contentMatch[1]:contentMatch[2]);
	assert.ok(content,'CSP meta tag needs content');
	for(const token of ["default-src 'none'","base-uri 'none'","form-action 'none'","style-src 'unsafe-inline'","font-src 'self' file:","img-src 'self' file: data:"])assert.ok(content.includes(token),'CSP missing '+token);
	const scriptSrc=(content.match(/script-src([^;]*)/)||[])[1]||'';
	for(const token of ["'self'","'unsafe-inline'","file:"])assert.ok(scriptSrc.includes(token),'script-src missing '+token);
	assert.doesNotMatch(content,/https?:/);
});
test('static theme: local fonts and brand tokens',()=>{
	assert.equal((html.match(/@font-face/g)||[]).length,5);
	for(const file of ['chakra-petch-600-latin.woff2','ibm-plex-sans-400-latin.woff2','ibm-plex-sans-500-latin.woff2','ibm-plex-sans-600-latin.woff2','ibm-plex-mono-500-latin.woff2'])
		assert.ok(html.includes('fonts/'+file),'missing font reference '+file);
	assert.doesNotMatch(html,/fonts\.googleapis|fonts\.gstatic/i);
	assert.doesNotMatch(html,/linear-gradient|radial-gradient/i,'theme uses flat surfaces only');
	assert.match(html,/:root\{[^}]*--bg:#07070a/);
	assert.match(html,/:root\{[^}]*--accent:#ff4d5e/);
	assert.match(html,/:root\{[^}]*--value:#e8c27a/);
	assert.match(html,/:root\[data-servant="archer-emiya"\]\{--accent:#8fa3b8\}/);
	assert.match(html,/:root\[data-servant="caster-tamamo"\]\{--accent:#5b8cf0\}/);
	assert.match(html,/<svg width="26" height="26" viewBox="0 0 72 72" aria-hidden="true">/);
});
test('static accessibility: live regions, labels, and select options match data',()=>{
	const libraryTag=tagById('library');
	assert.match(libraryTag,/\brole=["']region["']/);
	assert.match(libraryTag,/\baria-label=["'][^"']+["']/);
	assert.match(tagById('library-status'),/\brole=["']status["']/);
	assert.match(tagById('library-status'),/\baria-live=["']polite["']/);
	for(const id of ['slot-count','library-summary','starter-deck'])
		assert.match(tagById(id),/\baria-live=["']polite["']/,id+' needs aria-live="polite"');
	const servantOptions=renderedOptionValues('servant-select');
	const categoryOptions=renderedOptionValues('category-filter');
	const keywordOptions=renderedOptionValues('keyword-filter');
	const levelOptions=renderedOptionValues('level-select');
	for(const id of ['servant-select','level-select','category-filter','keyword-filter'])
		assert.deepEqual(optionValues(id),[],id+' options must be generated at runtime from card data');
	for(const servant of DATA.servants)assert.ok(servantOptions.includes(servant.id),'missing servant option '+servant.id);
	const levels=new Set();
	for(const servant of DATA.servants)for(const card of servant.cards)for(const level of Object.keys(card.costByLevel))levels.add(level);
	for(const level of levels)assert.ok(levelOptions.includes(level),'missing level option '+level);
	const categories=new Set(),keywords=new Set();
	for(const servant of DATA.servants)for(const card of servant.cards){categories.add(card.category);keywords.add(card.keyword);}
	assert.ok(categoryOptions.includes('all'),'category filter needs all');
	assert.ok(keywordOptions.includes('all'),'keyword filter needs all');
	for(const category of categories)assert.ok(categoryOptions.includes(category),'missing category option '+category);
	for(const keyword of keywords)assert.ok(keywordOptions.includes(keyword),'missing keyword option '+keyword);
});
test('missing card data falls back without throwing',()=>{
	const fallback=createSandbox();
	assert.doesNotThrow(()=>{
		for(const code of inlineScripts)vm.runInContext(code,fallback.sandbox,{filename:'card-ledger-v2.html (missing data)'});
	});
	assert.equal(fallback.els['library-summary'].textContent,'Card data unavailable.');
	assert.equal(fallback.els['starter-deck'].textContent,'Starter deck unavailable.');
	assert.match(fallback.els['rules-facts'].textContent,/unavailable/i);
	assert.equal(fallback.els['cap-max'].textContent,'12');
	assert.equal(fallback.els['slot-max'].textContent,'12');
	assert.equal(fallback.els['starter-max'].textContent,'13');
	assert.equal(fallback.els['library-starter-size'].textContent,'13');
	assert.equal(fallback.els['library-slot-max'].textContent,'12');
	assert.equal(fallback.els['max-cards'].max,'12');
});
test('load starter deck reports missing card data without touching slots',()=>{
	const fallback=createSandbox();
	for(const code of inlineScripts)vm.runInContext(code,fallback.sandbox,{filename:'card-ledger-v2.html (missing data)'});
	fallback.els['load-starter'].dispatch('click');
	assert.equal(fallback.els['library-status'].textContent,'Starter deck unavailable.');
	assert.equal(fallback.els['library-status'].className,'hint error');
	assert.equal(fallback.els.cards.value,DEFAULT_CARDS);
});
test('build-site.cjs emits a landing page and the planner under AP-PLANNER',()=>{
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-site-'));
	try{
		const buildScript=path.join(__dirname,'build-site.cjs');
		const result=childProcess.spawnSync(process.execPath,[buildScript,tempDir],{encoding:'utf8'});
		assert.equal(result.status,0,'build-site.cjs failed: '+(result.stderr||result.stdout));
		const expectedDataName='card-data.'+crypto.createHash('sha256').update(dataScript).digest('hex').slice(0,10)+'.js';
		assert.notEqual(expectedDataName,'card-data.js','data file name must be content-hashed');
		assert.deepEqual(fs.readdirSync(tempDir).sort(),['AP-PLANNER','index.html']);
		const plannerDir=path.join(tempDir,'AP-PLANNER');
		assert.deepEqual(fs.readdirSync(plannerDir).sort(),[expectedDataName,'fonts','index.html']);
		const fontFiles=fs.readdirSync(path.join(plannerDir,'fonts')).sort();
		assert.deepEqual(fontFiles,fs.readdirSync(path.join(__dirname,'fonts')).sort());
		assert.ok(fontFiles.filter(name=>name.endsWith('.woff2')).length>=5,'expected the bundled woff2 fonts');
		assert.ok(fontFiles.filter(name=>/^OFL-/.test(name)).length>=3,'expected font licenses');
		const landing=fs.readFileSync(path.join(tempDir,'index.html'),'utf8');
		assert.match(landing,/href="AP-PLANNER\/"/);
		assert.match(landing,/id="planner-link"/);
		assert.match(landing,/location\.hash/,'landing page must forward the URL fragment to the planner');
		const builtHtml=fs.readFileSync(path.join(plannerDir,'index.html'),'utf8');
		const builtData=fs.readFileSync(path.join(plannerDir,expectedDataName),'utf8');
		assert.equal(builtData,dataScript);
		assert.equal(builtHtml,html.replace('<script src="card-data.js"></script>','<script src="'+expectedDataName+'"></script>'));
		const scriptSources=[...builtHtml.matchAll(/<script\b[^>]*\bsrc=["']([^"']+)["'][^>]*>/gi)].map(m=>m[1]);
		assert.deepEqual(scriptSources,[expectedDataName]);
		const dataIndex=builtHtml.indexOf('<script src="'+expectedDataName+'"></script>');
		const inlineIndex=builtHtml.search(/<script(?![^>]*\bsrc\s*=)[^>]*>/i);
		assert.ok(dataIndex>=0&&inlineIndex>dataIndex,'built planner page must load the hashed data file before inline script');
		assert.doesNotMatch(builtHtml,/<script\b[^>]*\bsrc=["'](?:https?:)?\/\//i);
	}finally{
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('build rewrite accepts ./card-data.js like the validator does',()=>{
	const source='<script src="./card-data.js"></script>';
	assert.equal(buildSite.referencesRelativeData(source,'card-data.js'),true);
	assert.equal(buildSite.rewriteDataReference(source,'card-data.0123456789.js'),'<script src="./card-data.0123456789.js"></script>');
	assert.equal(buildSite.rewriteDataReference('<script src="card-data.js"></script>','card-data.0123456789.js'),'<script src="card-data.0123456789.js"></script>');
});
test('build-site.cjs removes the previously referenced hashed data file only',()=>{
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-stale-'));
	try{
		const stale='card-data.0000000000.js';
		const unrelated='card-data.aaaaaaaaaa.js';
		const plannerDir=path.join(tempDir,'AP-PLANNER');
		fs.mkdirSync(plannerDir);
		fs.writeFileSync(path.join(plannerDir,stale),'stale');
		fs.writeFileSync(path.join(plannerDir,unrelated),'unrelated');
		fs.writeFileSync(path.join(plannerDir,'index.html'),'<script src="'+stale+'"></script>');
		fs.writeFileSync(path.join(tempDir,'notes.txt'),'keep');
		assert.deepEqual(buildSite.previousDataFiles(plannerDir),[stale]);
		const result=childProcess.spawnSync(process.execPath,[path.join(__dirname,'build-site.cjs'),tempDir],{encoding:'utf8'});
		assert.equal(result.status,0,'build-site.cjs failed: '+(result.stderr||result.stdout));
		assert.equal(fs.existsSync(path.join(plannerDir,stale)),false,'previously referenced data file should be removed');
		assert.equal(fs.existsSync(path.join(plannerDir,unrelated)),true,'unrelated file with the same naming pattern must be kept');
		assert.equal(fs.readFileSync(path.join(tempDir,'notes.txt'),'utf8'),'keep');
		assert.match(result.stdout,/removed 1 stale data file/);
	}finally{
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('build-site.cjs keeps unrelated planner files',()=>{
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-unrelated-'));
	try{
		const plannerDir=path.join(tempDir,'AP-PLANNER');
		const imagesDir=path.join(plannerDir,'images');
		fs.mkdirSync(imagesDir,{recursive:true});
		fs.writeFileSync(path.join(plannerDir,'notes.txt'),'keep me');
		fs.writeFileSync(path.join(imagesDir,'unrelated.png'),'keep me too');
		const result=childProcess.spawnSync(process.execPath,[path.join(__dirname,'build-site.cjs'),tempDir],{encoding:'utf8'});
		assert.equal(result.status,0,'build-site.cjs failed: '+(result.stderr||result.stdout));
		assert.equal(fs.readFileSync(path.join(plannerDir,'notes.txt'),'utf8'),'keep me');
		assert.equal(fs.readFileSync(path.join(imagesDir,'unrelated.png'),'utf8'),'keep me too');
	}finally{
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('build-site.cjs keeps files named like source images without an icon build',()=>{
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-source-named-'));
	try{
		const imagesDir=path.join(tempDir,'AP-PLANNER','images');
		fs.mkdirSync(imagesDir,{recursive:true});
		fs.writeFileSync(path.join(imagesDir,'T_Com_001_Icon.png'),'not produced by the builder');
		const result=childProcess.spawnSync(process.execPath,[path.join(__dirname,'build-site.cjs'),tempDir],{encoding:'utf8'});
		assert.equal(result.status,0,'build-site.cjs failed: '+(result.stderr||result.stdout));
		assert.equal(fs.readFileSync(path.join(imagesDir,'T_Com_001_Icon.png'),'utf8'),'not produced by the builder');
	}finally{
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('legacy icon builds fail safely without deleting files',()=>{
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-legacy-'));
	try{
		const plannerDir=path.join(tempDir,'AP-PLANNER');
		const imagesDir=path.join(plannerDir,'images');
		fs.mkdirSync(imagesDir,{recursive:true});
		fs.writeFileSync(path.join(imagesDir,'T_Ner_012_Icon.webp'),'private webp');
		fs.writeFileSync(path.join(imagesDir,'Private Art.webp'),'private image with a space');
		fs.writeFileSync(path.join(imagesDir,'holiday-photo.png'),'unrelated photo');
		fs.writeFileSync(path.join(plannerDir,'card-icons.js'),'window.AP_PLANNER_ICONS = {"saber-nero":{"Arts":"images/Private%20Art.webp"}};\n');
		const result=childProcess.spawnSync(process.execPath,[path.join(__dirname,'build-site.cjs'),tempDir],{encoding:'utf8'});
		assert.notEqual(result.status,0,'a legacy icon build must stop the build rather than guess');
		assert.match(String(result.stderr||result.stdout),/older build without a manifest/i);
		assert.equal(fs.existsSync(path.join(plannerDir,'card-icons.js')),true,'legacy mapping must be left for the user to clean');
		assert.deepEqual(fs.readdirSync(imagesDir).sort(),['Private Art.webp','T_Ner_012_Icon.webp','holiday-photo.png'],'no file may be deleted');
	}finally{
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('--with-icons refuses to overwrite unrelated files',()=>{
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-conflict-'));
	const iconsScript=path.join(__dirname,'card-icons.js');
	const imagesDir=path.join(__dirname,'images');
	const createdScript=!fs.existsSync(iconsScript);
	const createdImages=!fs.existsSync(imagesDir);
	try{
		if(createdScript) fs.writeFileSync(iconsScript,'window.AP_PLANNER_ICONS = {};\n');
		if(createdImages){
			fs.mkdirSync(imagesDir);
			fs.writeFileSync(path.join(imagesDir,'T_Com_000_Icon.png'),'synthetic');
		}
		const plannerDir=path.join(tempDir,'AP-PLANNER');
		fs.mkdirSync(plannerDir,{recursive:true});
		fs.writeFileSync(path.join(plannerDir,'card-icons.js'),'user file, not a generated mapping');
		const result=childProcess.spawnSync(process.execPath,[path.join(__dirname,'build-site.cjs'),'--with-icons',tempDir],{encoding:'utf8'});
		assert.notEqual(result.status,0,'icon build must not overwrite a user file');
		assert.match(String(result.stderr||result.stdout),/refusing to overwrite/i);
		assert.equal(fs.readFileSync(path.join(plannerDir,'card-icons.js'),'utf8'),'user file, not a generated mapping');
		assert.equal(fs.existsSync(path.join(plannerDir,'.card-icons-manifest.json')),false,'no manifest may be left after refusing');
	}finally{
		if(createdScript) fs.rmSync(iconsScript,{force:true});
		if(createdImages) fs.rmSync(imagesDir,{recursive:true,force:true});
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('manifest cleanup treats entries literally',()=>{
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-literal-'));
	try{
		const plannerDir=path.join(tempDir,'AP-PLANNER');
		const imagesDir=path.join(plannerDir,'images');
		fs.mkdirSync(imagesDir,{recursive:true});
		fs.writeFileSync(path.join(imagesDir,'100%20off.png'),'generated literal name');
		fs.writeFileSync(path.join(imagesDir,'100 off.png'),'unrelated space name');
		fs.writeFileSync(path.join(plannerDir,'.card-icons-manifest.json'),JSON.stringify(['images/100%20off.png']));
		const result=childProcess.spawnSync(process.execPath,[path.join(__dirname,'build-site.cjs'),tempDir],{encoding:'utf8'});
		assert.equal(result.status,0,'build-site.cjs failed: '+(result.stderr||result.stdout));
		assert.equal(fs.existsSync(path.join(imagesDir,'100%20off.png')),false,'manifest entry must be removed literally');
		assert.equal(fs.existsSync(path.join(imagesDir,'100 off.png')),true,'decoded name must not be removed');
	}finally{
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('normal builds remove manifest-listed private icons only',()=>{
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-private-'));
	try{
		const plannerDir=path.join(tempDir,'AP-PLANNER');
		const imagesDir=path.join(plannerDir,'images');
		fs.mkdirSync(imagesDir,{recursive:true});
		fs.writeFileSync(path.join(plannerDir,'card-icons.js'),'private mapping');
		fs.writeFileSync(path.join(imagesDir,'T_Com_001_Icon.png'),'private image');
		fs.writeFileSync(path.join(imagesDir,'unrelated.png'),'keep me');
		fs.writeFileSync(path.join(plannerDir,'.card-icons-manifest.json'),JSON.stringify(['card-icons.js','images/T_Com_001_Icon.png']));
		const result=childProcess.spawnSync(process.execPath,[path.join(__dirname,'build-site.cjs'),tempDir],{encoding:'utf8'});
		assert.equal(result.status,0,'build-site.cjs failed: '+(result.stderr||result.stdout));
		assert.equal(fs.existsSync(path.join(plannerDir,'card-icons.js')),false,'manifest-listed mapping must be removed');
		assert.equal(fs.existsSync(path.join(imagesDir,'T_Com_001_Icon.png')),false,'manifest-listed image must be removed');
		assert.equal(fs.existsSync(path.join(imagesDir,'unrelated.png')),true,'unrelated images must be kept');
		assert.equal(fs.existsSync(path.join(plannerDir,'.card-icons-manifest.json')),false,'manifest must be removed');
	}finally{
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('normal builds fail loudly on a corrupted icon manifest',()=>{
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-corrupt-'));
	try{
		const plannerDir=path.join(tempDir,'AP-PLANNER');
		fs.mkdirSync(path.join(plannerDir,'images'),{recursive:true});
		fs.writeFileSync(path.join(plannerDir,'images','T_Com_001_Icon.png'),'private image');
		fs.writeFileSync(path.join(plannerDir,'card-icons.js'),'private mapping');
		fs.writeFileSync(path.join(plannerDir,'.card-icons-manifest.json'),'not json');
		const result=childProcess.spawnSync(process.execPath,[path.join(__dirname,'build-site.cjs'),tempDir],{encoding:'utf8'});
		assert.notEqual(result.status,0,'corrupted manifest must not be silently ignored');
		assert.match(String(result.stderr||result.stdout),/corrupted/i);
	}finally{
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('--with-icons builds and normal builds remove the icons',()=>{
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-icons-'));
	const iconsScript=path.join(__dirname,'card-icons.js');
	const imagesDir=path.join(__dirname,'images');
	const createdScript=!fs.existsSync(iconsScript);
	const createdImages=!fs.existsSync(imagesDir);
	try{
		if(createdScript) fs.writeFileSync(iconsScript,'window.AP_PLANNER_ICONS = {};\n');
		if(createdImages){
			fs.mkdirSync(imagesDir);
			fs.writeFileSync(path.join(imagesDir,'T_Com_000_Icon.png'),'synthetic');
		}
		const iconBuild=childProcess.spawnSync(process.execPath,[path.join(__dirname,'build-site.cjs'),'--with-icons',tempDir],{encoding:'utf8'});
		assert.equal(iconBuild.status,0,'--with-icons build failed: '+(iconBuild.stderr||iconBuild.stdout));
		assert.equal(fs.existsSync(path.join(tempDir,'AP-PLANNER','card-icons.js')),true);
		assert.equal(fs.existsSync(path.join(tempDir,'AP-PLANNER','images')),true);
		assert.equal(fs.existsSync(path.join(tempDir,'AP-PLANNER','.card-icons-manifest.json')),true);
		const normalBuild=childProcess.spawnSync(process.execPath,[path.join(__dirname,'build-site.cjs'),tempDir],{encoding:'utf8'});
		assert.equal(normalBuild.status,0,'normal build failed: '+(normalBuild.stderr||normalBuild.stdout));
		assert.equal(fs.existsSync(path.join(tempDir,'AP-PLANNER','card-icons.js')),false,'icons must not survive a normal build');
		assert.equal(fs.existsSync(path.join(tempDir,'AP-PLANNER','images')),false,'images must not survive a normal build');
	}finally{
		if(createdScript) fs.rmSync(iconsScript,{force:true});
		if(createdImages) fs.rmSync(imagesDir,{recursive:true,force:true});
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('path guards treat Windows paths case-insensitively',()=>{
	const base=path.join(os.tmpdir(),'AP-Planner-Guard');
	assert.equal(buildSite.isSamePath(base,base),true);
	assert.equal(buildSite.isInside(path.join(base,'child'),base),true);
	assert.equal(buildSite.isInside(base,base),false);
	if(process.platform==='win32'){
		const variant=path.join(os.tmpdir(),'ap-planner-guard');
		assert.equal(buildSite.isSamePath(base,variant),true);
		assert.equal(buildSite.isInside(path.join(variant,'child'),base),true);
	}
});
test('build-site.cjs refuses to overwrite the planner source on Windows',()=>{
	if(process.platform!=='win32') return;
	const tempDir=fs.mkdtempSync(path.join(os.tmpdir(),'ap-planner-guard-'));
	try{
		const toolsDir=path.join(tempDir,'tools');
		const sourceCopy=path.join(toolsDir,'ap-planner');
		fs.mkdirSync(sourceCopy,{recursive:true});
		for(const name of ['build-site.cjs','card-ledger-v2.html','card-data.js']){
			fs.copyFileSync(path.join(__dirname,name),path.join(sourceCopy,name));
		}
		const result=childProcess.spawnSync(process.execPath,[path.join(sourceCopy,'build-site.cjs'),toolsDir],{encoding:'utf8'});
		assert.notEqual(result.status,0,'build must refuse to replace its own source directory');
		assert.match(String(result.stderr||result.stdout),/planner source directory/i);
		assert.deepEqual(fs.readdirSync(sourceCopy).sort(),['build-site.cjs','card-data.js','card-ledger-v2.html'],'source must be intact and unmodified');
	}finally{
		fs.rmSync(tempDir,{recursive:true,force:true});
	}
});
test('GitHub Pages workflow builds, tests, and deploys dist',()=>{
	const workflowPath=path.resolve(__dirname,'..','..','.github','workflows','pages.yml');
	assert.ok(fs.existsSync(workflowPath),'missing .github/workflows/pages.yml');
	const workflow=fs.readFileSync(workflowPath,'utf8');
	assert.match(workflow,/\bpush:[\s\S]*?branches:[\s\S]*?-\s*['"]?main['"]?\b/);
	assert.match(workflow,/\bworkflow_dispatch:/);
	assert.match(workflow,/permissions:[\s\S]*?\bpages:\s*write\b/);
	assert.match(workflow,/permissions:[\s\S]*?\bid-token:\s*write\b/);
	for(const action of ['actions/checkout@','actions/configure-pages@','actions/upload-pages-artifact@','actions/deploy-pages@'])
		assert.ok(workflow.includes(action),'workflow missing '+action);
	assert.match(workflow,/node\s+tools\/ap-planner\/build-site\.cjs\s+dist\b/);
	assert.match(workflow,/node\s+tools\/ap-planner\/test-card-ledger-v2\.cjs\b/);
	assert.match(workflow,/uses:\s*actions\/upload-pages-artifact@[\s\S]*?path:\s*dist\b/);
});

// Data sanity
test('data sanity: servants, rules, and card counts',()=>{
	assert.ok(DATA&&typeof DATA==='object','window.AP_PLANNER_DATA missing');
	assert.equal(DATA.version,1);
	assert.equal(typeof DATA.source,'string');
	assert.ok(DATA.source.length>0);
	assert.deepEqual({...DATA.rules},{HandMax:12,DrawNumber:5,DeckMax:10,SameCommandMax:4,DeckEditCommandMaxPerCategory:8});
	assert.deepEqual(Object.keys(DATA).sort(),['rules','servants','source','version']);
	assert.deepEqual(Array.from(DATA.servants,s=>s.id),['saber-nero','archer-emiya','caster-tamamo']);
	assert.deepEqual(Array.from(DATA.servants,s=>s.name),['Saber (Nero)','Archer (Emiya)','Caster (Tamamo)']);
	const counts=[[46,42],[44,41],[43,41]];
	DATA.servants.forEach((servant,i)=>{
		assert.equal(servant.cards.length,counts[i][0],servant.id+' total cards');
		assert.equal(availableAt(servant.cards,1).length,counts[i][1],servant.id+' level 1 cards');
	});
});
test('public servant IDs are neutral slugs with no internal codes',()=>{
	const legacy=['Se'+'Ner','Se'+'Emi','Se'+'Tam','Se'+'Com'];
	for(const servant of DATA.servants){
		assert.match(servant.id,/^[a-z]+-[a-z]+$/,servant.id+' should be a neutral slug');
		assert.equal(legacy.includes(servant.id),false,'servant id must not be an internal code');
	}
	for(const code of legacy){
		assert.equal(dataScript.includes(code),false,'card-data.js must not contain internal code '+code);
		assert.equal(html.includes(code),false,'card-ledger-v2.html must not contain internal code '+code);
	}
});
test('data sanity: starter decks have 13 cards and expected total costs',()=>{
	const totals=[12,14,13];
	DATA.servants.forEach((servant,i)=>{
		const deck=servant.starterDeck;
		assert.ok(deck&&Array.isArray(deck.slots),'starterDeck missing for '+servant.id);
		assert.deepEqual(Object.keys(deck).sort(),['size','slots','totalCost']);
		assert.equal(deck.size,13,servant.id+' starter size');
		assert.equal(deck.slots.length,13,servant.id+' starter slots');
		assert.equal(deck.totalCost,totals[i],servant.id+' starter totalCost');
		const sum=deck.slots.reduce((total,slot)=>total+slot.cost,0);
		assert.equal(sum,deck.totalCost,servant.id+' totalCost should equal sum of slot costs');
		for(const slot of deck.slots){
			assert.deepEqual(Object.keys(slot).sort(),['cost','name']);
			assert.equal(typeof slot.name,'string');
			assert.ok(slot.name.length>0);
			assert.ok(Number.isSafeInteger(slot.cost)&&slot.cost>=0);
		}
	});
	const saberSlash=DATA.servants[0].starterDeck.slots.filter(s=>s.name==='Slash');
	assert.equal(saberSlash.length,4);
	assert.ok(saberSlash.every(s=>s.cost===1));
});
test('data sanity: starter slots resolve to cards and shared cards are complete',()=>{
	const shared={
		'Tactical Guard':{cost:1,category:'Defense',keyword:'None'},
		'Instant Guard':{cost:0,category:'Defense',keyword:'None'},
		'Attack Boost':{cost:0,category:'Skill',keyword:'None'},
		'Conserve Mana':{cost:2,category:'Skill',keyword:'None'},
		'Quick Draw':{cost:1,category:'Skill',keyword:'None'},
		'Guard Supply':{cost:1,category:'Defense',keyword:'None'}
	};
	for(const servant of DATA.servants){
		for(const slot of servant.starterDeck.slots){
			const card=cardByName(servant,slot.name);
			assert.ok(card,servant.id+' starter slot '+slot.name+' must exist in cards');
			assert.ok(hasOwn(card.costByLevel,'1'),servant.id+' starter slot '+slot.name+' should resolve at level 1');
			assert.equal(card.costByLevel['1'],slot.cost,servant.id+' starter slot '+slot.name+' level 1 cost');
		}
		for(const name of Object.keys(shared)){
			const info=shared[name];
			const matches=servant.cards.filter(c=>c.name===name);
			assert.equal(matches.length,1,servant.id+' should contain exactly one '+name);
			const card=matches[0];
			for(const key of Object.keys(card.costByLevel))assert.equal(card.costByLevel[key],info.cost,servant.id+' '+name+' cost at level '+key);
			assert.equal(card.category,info.category,servant.id+' '+name+' category');
			assert.equal(card.keyword,info.keyword,servant.id+' '+name+' keyword');
		}
		const guardBlast=servant.cards.filter(c=>c.name==='Guard & Blast');
		assert.equal(guardBlast.length,1,servant.id+' should contain exactly one Guard & Blast');
		assert.equal(guardBlast[0].costByLevel['1'],1,servant.id+' Guard & Blast level 1 cost');
		assert.equal(guardBlast[0].category,'Defense',servant.id+' Guard & Blast category');
		assert.equal(guardBlast[0].keyword,'None',servant.id+' Guard & Blast keyword');
	}
});
test('data sanity: card fields, sorting, and cost level structure',()=>{
	const allowedCard=['category','costByLevel','keyword','name'];
	const allowedServant=['cards','id','name','starterDeck'];
	for(const servant of DATA.servants){
		assert.deepEqual(Object.keys(servant).sort(),allowedServant,servant.id+' fields');
		const seen=new Set();
		let previousLower='';
		for(const card of servant.cards){
			assert.deepEqual(Object.keys(card).sort(),allowedCard,servant.id+' card '+card.name+' fields');
			assert.equal(hasOwn(card,'rarity'),false,servant.id+' card '+card.name+' must not have rarity');
			for(const key of Object.keys(card))assert.doesNotMatch(key,/desc|description|internal|effect|system|price|sort|rarity/i);
			assert.equal(typeof card.name,'string');
			assert.ok(card.name.length>0);
			assert.ok(!seen.has(card.name),'duplicate card name '+card.name+' for '+servant.id);
			seen.add(card.name);
			const lower=card.name.toLowerCase();
			assert.ok(lower>=previousLower,servant.id+' cards should be sorted case-insensitively: '+card.name+' after '+previousLower);
			previousLower=lower;
			assert.equal(typeof card.category,'string');
			assert.equal(typeof card.keyword,'string');
			assert.equal(typeof card.costByLevel,'object');
			const keys=Object.keys(card.costByLevel);
			assert.ok(keys.length>0,card.name+' needs costByLevel entries');
			for(const key of keys){
				assert.match(key,/^[1-6]$/,card.name+' invalid level key '+key);
				const cost=card.costByLevel[key];
				assert.ok(Number.isSafeInteger(cost)&&cost>=0,card.name+' cost at level '+key+' must be a nonnegative integer');
			}
			const levels=keys.map(Number).sort((a,b)=>a-b);
			for(let i=0;i<levels.length;i++){
				if(i>0)assert.equal(levels[i],levels[i-1]+1,card.name+' available levels should be contiguous');
			}
			assert.equal(levels[levels.length-1],6,card.name+' should be available through level 6');
		}
	}
});
test('data sanity: cost levels match expected rules',()=>{
	const saber=DATA.servants[0],archer=DATA.servants[1],caster=DATA.servants[2];
	const aestus=cardByName(saber,'Aestus Domus Aurea');
	assert.ok(aestus);
	for(const level of ['1','2','3','4','5'])assert.ok(!hasOwn(aestus.costByLevel,level),'Aestus should not be available at level '+level);
	assert.ok(hasOwn(aestus.costByLevel,'6'));
	for(const servant of [saber,archer]){
		for(const card of servant.cards){
			const costs=Object.values(card.costByLevel);
			assert.equal(new Set(costs).size,1,servant.id+' '+card.name+' costs should be constant across levels');
		}
	}
	const flameWheel=cardByName(caster,'Flame Wheel');
	const flameProtection=cardByName(caster,"Flame's Protection");
	const frigid=cardByName(caster,'Curse: Frigid Heaven');
	assert.ok(flameWheel&&flameProtection&&frigid);
	assert.equal(flameWheel.costByLevel['1'],1);
	assert.equal(flameWheel.costByLevel['6'],0);
	assert.equal(flameProtection.costByLevel['1'],1);
	assert.equal(flameProtection.costByLevel['6'],0);
	assert.equal(frigid.costByLevel['1'],1);
	assert.equal(frigid.costByLevel['2'],0);
	for(const level of ['3','4','5','6'])assert.equal(frigid.costByLevel[level],0);
});

// Core planner themes (adapted to the real default Saber sample)
test('duplicate names remain distinct slots',()=>{
	calculate('2','A | 1\nA | 1');
	assert.equal(els.summary.textContent,'3 matching sets');
	assert.match(allText(els.results.children[2]),/slot 2/);
});
test('zero cost and exact budget',()=>{
	calculate('2','Free | 0\nCost | 2');
	assert.equal(els.summary.textContent,'3 matching sets');
});
test('what-if cap filters subsets',()=>{
	calculate('2','A | 1\nB | 1','1');
	assert.equal(els.summary.textContent,'2 matching sets');
	assert.match(els.metrics.children[1].textContent,/What-if cap 1/);
});
test('multiple turns pack cards that one budget cannot',()=>{
	els.turns.value='1';
	calculate('5','A | 4\nB | 4\nC | 2');
	assert.equal(els.summary.textContent,'3 matching sets');
	els.turns.value='2';
	calculate('5','A | 4\nB | 4\nC | 2');
	assert.equal(els.summary.textContent,'6 matching sets');
	assert.match(els.metrics.children[0].textContent,/5 AP per turn/);
	assert.match(els.metrics.children[2].textContent,/2 turns/);
	const withPlan=els.results.children.find(entry=>{
		const text=allText(entry);
		return /Turn 1\b/.test(text)&&/Turn 2\b/.test(text);
	});
	assert.ok(withPlan,'expected at least one entry with a two-turn schedule');
	const planText=allText(withPlan.children[withPlan.children.length-1]);
	assert.match(planText,/\[slot \d+\]/, 'schedule should identify slots, got: '+planText);
	els.turns.value='1';
});
test('multi-turn schedules are grouped by turn',()=>{
	els.turns.value='2';
	calculate('5','A | 4\nB | 4');
	const entry=els.results.children[els.results.children.length-1];
	const schedule=entry.children[entry.children.length-1];
	assert.equal(schedule.className,'schedule');
	assert.equal(schedule.children.length,2);
	assert.match(allText(schedule.children[0]),/^Turn 1/);
	assert.match(allText(schedule.children[1]),/^Turn 2/);
	els.turns.value='1';
});
test('planning 100 turns stays fast',()=>{
	els.turns.value='100';
	calculate('5',DEFAULT_CARDS);
	assert.equal(els.summary.textContent,'15 matching sets');
	els.turns.value='1';
});
test('invalid turns rejected',()=>{
	for(const turns of ['0','101','1.5','']){
		els.turns.value=turns;
		calculate('5','A | 1');
		assert.equal(els.copy.disabled,true);
		assert.match(els.status.textContent,/Turns/);
	}
	els.turns.value='1';
});
test('same command copies are limited by bundled rules',()=>{
	resetLibraryToSaber();
	const max=DATA.rules.SameCommandMax;
	calculate('20',Array.from({length:max+1},()=>'Slash | 1').join('\n'));
	assert.equal(els.summary.textContent,((1<<(max+1))-2)+' matching sets');
	for(const entry of els.results.children){
		const text=allText(entry);
		assert.ok((text.match(/Slash/g)||[]).length<=max,'set exceeds SameCommandMax: '+text);
	}
});
test('command and category limits ignore name casing',()=>{
	resetLibraryToSaber();
	calculate('20',['Slash','slash','SLASH','sLaSh','slasH'].map(n=>n+' | 1').join('\n'));
	assert.equal(els.summary.textContent,'30 matching sets');
	const attack=availableAt(DATA.servants[0].cards,1).filter(c=>c.category==='Attack');
	const max=DATA.rules.DeckEditCommandMaxPerCategory;
	const chosen=attack.slice(0,Math.floor(max/4)+1);
	const lines=chosen.flatMap(c=>[c.name,c.name.toLowerCase(),c.name.toUpperCase(),c.name].slice(0,4).map(n=>n+' | 1')).slice(0,max+1);
	calculate('20',lines.join('\n'));
	assert.equal(els.summary.textContent,((1<<(max+1))-2)+' matching sets');
});
test('category limit is enforced from bundled rules',()=>{
	resetLibraryToSaber();
	const max=DATA.rules.DeckEditCommandMaxPerCategory;
	const attack=availableAt(DATA.servants[0].cards,1).filter(c=>c.category==='Attack').slice(0,max+1);
	assert.equal(attack.length,max+1,'need max+1 distinct Attack cards at level 1');
	calculate('20',attack.map(c=>c.name+' | '+c.costByLevel['1']).join('\n'));
	assert.equal(els.summary.textContent,((1<<attack.length)-2)+' matching sets');
});
test('invalid caps rejected',()=>{
	for(const cap of ['0','13','1.5','-1','1e1']){
		calculate('5','A | 1',cap);
		assert.equal(els.copy.disabled,true);
		assert.match(els.status.textContent,/What-if maximum/);
	}
});
test('browser badInput on blank optional cap rejected',()=>{
	els['max-cards'].validity.badInput=true;
	try{
		calculate('5','A | 1','');
		assert.equal(els.copy.disabled,true);
		assert.match(els.status.textContent,/What-if maximum/);
	}finally{els['max-cards'].validity.badInput=false;}
});
test('browser badInput on budget rejected',()=>{
	const previous=els.budget.validity.badInput;
	els.budget.validity.badInput=true;
	try{
		calculate('5','A | 1');
		assert.equal(els.copy.disabled,true);
		assert.match(els.status.textContent,/AP per turn/);
	}finally{els.budget.validity.badInput=previous;}
});
test('invalid budgets rejected',()=>{
	for(const b of ['1.5','100001','-1','']){
		calculate(b,'A | 1');
		assert.equal(els.copy.disabled,true);
		assert.match(els.status.textContent,/AP per turn/);
	}
});
test('invalid card input rejected',()=>{
	for(const c of ['A','A | -1','A | 1.5',' | 1','A | 1 | 2']){
		calculate('5',c);
		assert.equal(els.copy.disabled,true);
		assert.match(els.status.textContent,/Slot/);
	}
});
test('no affordable combinations',()=>{
	calculate('0','A | 1');
	assert.equal(els.summary.textContent,'0 matching sets');
	assert.match(els.results.children[0].textContent,/No nonempty/);
});
test('reset restores default Saber sample and clears cap',()=>{
	calculate('2','A | 1','1');
	els.example.dispatch('click');
	assert.equal(els.budget.value,'5');
	assert.equal(els['max-cards'].value,'');
	assert.equal(els['sort-order'].value,'low');
	assert.equal(els.cards.value,DEFAULT_CARDS);
	assert.equal(els.summary.textContent,'15 matching sets');
	assert.equal(els['slot-count'].textContent,'4 / 12 slots');
});
test('editing invalidates stale results',()=>{
	calculate('5',DEFAULT_CARDS);
	els.cards.dispatch('input');
	assert.equal(els.copy.disabled,true);
	assert.equal(els.results.children.length,0);
	assert.equal(els.summary.textContent,'Parameters changed. Calculate to refresh the ledger.');
});
test('each parameter invalidates results',()=>{
	for(const field of ['budget','turns','max-cards','cards']){
		calculate('3','A | 1');
		els[field].dispatch('input');
		assert.equal(els.copy.disabled,true);
		assert.equal(els.results.children.length,0);
	}
});
test('empty and oversized hands rejected',()=>{
	for(const cards of ['','  \n  ',Array.from({length:13},(_,i)=>'Card '+i+' | 0').join('\n')]){
		calculate('0',cards);
		assert.equal(els.copy.disabled,true);
		assert.match(els.status.textContent,/1 to 12/);
	}
});
test('maximum hand and cap include every zero-cost subset',()=>{
	const cards=Array.from({length:12},(_,i)=>'Card '+i+' | 0').join('\n');
	els['sort-order'].value='low';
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
	let expected=0;
	function visit(index,sum,size){
		if(sum>budget||size>cap)return;
		if(index===costs.length){if(size)expected++;return;}
		visit(index+1,sum,size);
		visit(index+1,sum+costs[index],size+1);
	}
	visit(0,0,0);
	calculate(String(budget),costs.map((n,i)=>'Card '+i+' | '+n).join('\n'),String(cap));
	assert.equal(els.results.children.length,expected);
});
test('sort order changes without losing sets',()=>{
	els['sort-order'].value='high';
	calculate('3','A | 1\nB | 2');
	assert.match(allText(els.results.children[0]),/A 1 AP[\s\S]*B 2 AP/);
	els['sort-order'].value='few';
	els['sort-order'].dispatch('change');
	assert.match(allText(els.results.children[0]),/A 1 AP/);
	els.example.dispatch('click');
	assert.equal(els.summary.textContent,'15 matching sets');
});
test('efficiency sort ranks cards per AP',()=>{
	els['sort-order'].value='efficient';
	calculate('5','A | 2\nB | 2\nC | 0');
	assert.match(allText(els.results.children[0]),/^C/);
	assert.match(allText(els.results.children[1]),/A[\s\S]*C/);
	assert.match(allText(els.results.children[2]),/B[\s\S]*C/);
	assert.match(allText(els.results.children[3]),/A[\s\S]*B[\s\S]*C/);
	els.example.dispatch('click');
});
test('results render card pills and a segment per card',()=>{
	calculate('5','A | 1\nB | 2');
	const entry=els.results.children[2],meter=entry.children[1];
	assert.equal(meter.children.length,2);
	assert.equal(meter.children[0].style.width,'20%');
	assert.equal(meter.children[1].style.width,'40%');
	assert.equal(meter.children[0].title,'A · 1 AP');
	assert.match(allText(entry.children[0]),/A 1 AP[\s\S]*B 2 AP/);
});
test('zero-cost cards get a visible meter marker',()=>{
	calculate('5','Free | 0\nCost | 2');
	const zero=els.results.children.find(entry=>entry.children[1].children.some(segment=>segment.classList.contains('zero')));
	assert.ok(zero,'expected a zero-cost segment');
	const segment=zero.children[1].children.find(s=>s.classList.contains('zero'));
	assert.equal(segment.style.width,'0%');
});
test('full-budget sets are marked with text, not color alone',()=>{
	calculate('3','A | 1\nB | 2');
	const full=els.results.children.find(entry=>entry.classList.contains('full'));
	assert.ok(full,'expected a full-budget entry');
	assert.match(allText(full),/Full budget/);
});
test('slot numbers appear only for duplicate names in a set',()=>{
	calculate('2','A | 1\nA | 1');
	assert.doesNotMatch(allText(els.results.children[0]),/\[slot/);
	assert.match(allText(els.results.children[2]),/\[slot 1\][\s\S]*\[slot 2\]/);
});
test('inline validation flags malformed card lines',()=>{
	els.cards.value='Slash | 1\nBroken line\nCost | x\n'+Array.from({length:10},(_,i)=>'C'+i+' | 0').join('\n');
	els.cards.dispatch('input');
	assert.equal(els['cards-error'].hidden,false);
	assert.match(els['cards-error'].textContent,/Line 2/);
	assert.match(els['cards-error'].textContent,/⚠/);
	assert.match(els['cards-error'].textContent,/Line 3/);
	assert.match(els['cards-error'].textContent,/Too many slots/);
	assert.equal(els.cards.getAttribute('aria-invalid'),'true');
	els.cards.value='Slash | 1';
	els.cards.dispatch('input');
	assert.equal(els['cards-error'].hidden,true);
	assert.equal(els.cards.getAttribute('aria-invalid'),null);
});
test('Add feedback swaps the label and keeps the accessible name',()=>{
	prepareDefault();
	const button=findAddButton(findCard('Slash'));
	button.dispatch('click');
	assert.equal(button.textContent,'Added ✓');
	assert.equal(button.classList.contains('added'),true);
	assert.equal(button.getAttribute('aria-label'),'Add Slash to card slots');
});
test('static design: disclosure, live summary, and responsive a11y rules',()=>{
	assert.match(html,/<details[^>]*>[\s\S]*?<summary>How this works<\/summary>/i);
	assert.doesNotMatch(html,/class="number"/);
	assert.match(tagById('summary'),/aria-live=["']polite["']/);
	assert.match(html,/@media\(min-width:741px\)\{\.layout>\.panel:first-child\{position:sticky/);
	assert.match(html,/@media\(pointer:coarse\)\{\.card-add\{min-height:44px/);
	assert.match(html,/@media\(prefers-reduced-motion:reduce\)/);
	assert.match(html,/-webkit-line-clamp:2/);
	assert.match(tagById('cards'),/aria-describedby=["'][^"']*\bcards-error\b/);
	assert.match(html,/\.results\{[^}]*grid-template-columns:minmax\(0,1fr\)/);
	assert.match(html,/\.pill-name\{[^}]*overflow-wrap:anywhere/);
	assert.match(html,/\.panel-actions\{[^}]*position:sticky/);
	assert.match(html,/<details class="field saved-plans"><summary>Saved plans<\/summary>/);
	assert.doesNotMatch(html,/<details[^>]*\bopen\b/,'details should be closed by default');
	assert.match(html,/\.meter\{[^}]*height:8px/);
	assert.match(html,/\.meter\{[^}]*gap:3px/);
	assert.match(html,/\.card-add\{[^}]*background:transparent/);
});
test('stepper buttons adjust parameter values',()=>{
	prepareDefault();
	els.budget.value='5';els['budget-inc'].dispatch('click');
	assert.equal(els.budget.value,'6');
	els['budget-dec'].dispatch('click');els['budget-dec'].dispatch('click');
	assert.equal(els.budget.value,'4');
	els.turns.value='1';els['turns-inc'].dispatch('click');
	assert.equal(els.turns.value,'2');
	els['turns-dec'].dispatch('click');
	assert.equal(els.turns.value,'1');
	els.example.dispatch('click');
	els.turns.value='13';els.calculate.dispatch('click');
	assert.equal(els.summary.textContent,'15 matching sets');
	els.example.dispatch('click');
	assert.equal(els.budget.value,'5');
	assert.equal(els.turns.value,'1');
});
test('URL hash restores budgets above 20',()=>{
	const share=createSandbox();
	share.win.location.hash='#budget=500&cards='+encodeURIComponent('A | 1');
	vm.runInContext(dataScript,share.sandbox,{filename:'card-data.js'});
	for(const code of inlineScripts)vm.runInContext(code,share.sandbox,{filename:'card-ledger-v2.html (large budget)'});
	assert.equal(share.els.budget.value,'500');
	assert.equal(share.els.summary.textContent,'1 matching set');
});
test('starter draw tags explain themselves',()=>{
	prepareDefault();
	const tag=[...descendants(els.results)].find(node=>String(node.className).split(/\s+/).includes('starter-tag'));
	assert.ok(tag,'expected a starter tag');
	assert.match(tag.title,/starter deck/i);
	assert.match(els['starter-deck'].textContent,/tagged "Starter draw"/);
	assert.equal(els.metrics.children[0].textContent,'5 AP per turn');
	assert.equal(els['starter-note'].hidden,false);
	assert.match(els['starter-note'].textContent,/starter deck/i);
});
test('library cards omit the keyword when there is none',()=>{
	resetLibraryToSaber();
	const card=findCard('Attack Boost');
	assert.ok(card,'Attack Boost should be rendered');
	assert.equal(allText(card).includes('No keyword'),false);
});
test('library cards pair a category marker with the label',()=>{
	resetLibraryToSaber();
	const card=findCard('Slash');
	const marker=descendants(card).find(node=>String(node.className).split(/\s+/).includes('cat-marker'));
	assert.ok(marker,'expected a category marker');
	assert.match(String(marker.className),/cat-Attack/);
	assert.match(allText(card),/Attack/);
});
test('servant theme attribute follows the servant select',()=>{
	changeServant('archer-emiya');
	assert.equal(document.documentElement.getAttribute('data-servant'),'archer-emiya');
	changeServant('caster-tamamo');
	assert.equal(document.documentElement.getAttribute('data-servant'),'caster-tamamo');
	changeServant(DATA.servants[0].id);
	assert.equal(document.documentElement.getAttribute('data-servant'),DATA.servants[0].id);
});
// Shareable state
test('calculate writes shareable state to the URL hash',()=>{
	prepareDefault();
	assert.match(win.location.hash,/budget=5(?:&|$)/);
	assert.match(win.location.hash,/turns=1(?:&|$)/);
	assert.match(win.location.hash,/sort=low(?:&|$)/);
	assert.match(win.location.hash,/servant=saber-nero(?:&|$)/);
	assert.ok(win.location.hash.includes('cards='+encodeURIComponent(DEFAULT_CARDS)),'hash should encode card slots');
});
test('page restores state from the URL hash',()=>{
	const share=createSandbox();
	share.win.location.hash='#budget=2&turns=2&cap=&sort=efficient&cards='+encodeURIComponent('A | 1\nB | 1');
	vm.runInContext(dataScript,share.sandbox,{filename:'card-data.js'});
	for(const code of inlineScripts)vm.runInContext(code,share.sandbox,{filename:'card-ledger-v2.html (hash state)'});
	assert.equal(share.els.budget.value,'2');
	assert.equal(share.els.turns.value,'2');
	assert.equal(share.els['max-cards'].value,'');
	assert.equal(share.els['sort-order'].value,'efficient');
	assert.equal(share.els.cards.value,'A | 1\nB | 1');
	assert.equal(share.els.summary.textContent,'3 matching sets');
});
test('shareable URL restores servant selection and starter flags',()=>{
	const share=createSandbox();
	share.win.location.hash='#budget=10&turns=1&cap=&sort=low&cards='+encodeURIComponent('Sword Slice | 1')+'&servant=archer-emiya';
	vm.runInContext(dataScript,share.sandbox,{filename:'card-data.js'});
	for(const code of inlineScripts)vm.runInContext(code,share.sandbox,{filename:'card-ledger-v2.html (servant hash state)'});
	assert.equal(share.els['servant-select'].value,'archer-emiya');
	assert.equal(share.document.documentElement.getAttribute('data-servant'),'archer-emiya','restoring a servant must also apply its theme');
	assert.match(share.els['starter-deck'].textContent,/Sword Slice/);
	assert.match(allText(share.els.results.children[0]),/Starter draw/);
	assert.match(allText(share.els.metrics),/1 starter draw/);
});
test('URL hash ignores unknown or malformed values',()=>{
	const share=createSandbox();
	share.win.location.hash='#budget=7&cap=oops&sort=weird&turns=bogus&servant=missing-servant';
	vm.runInContext(dataScript,share.sandbox,{filename:'card-data.js'});
	for(const code of inlineScripts)vm.runInContext(code,share.sandbox,{filename:'card-ledger-v2.html (partial hash)'});
	assert.equal(share.els.budget.value,'7');
	assert.equal(share.els['max-cards'].value,'');
	assert.equal(share.els['sort-order'].value,'low');
	assert.equal(share.els.cards.value,DEFAULT_CARDS);
	assert.equal(share.els['servant-select'].value,'saber-nero');
});
test('URL hash ignores out-of-range values',()=>{
	const share=createSandbox();
	share.win.location.hash='#budget=999999&turns=0&cap=99&sort=high';
	vm.runInContext(dataScript,share.sandbox,{filename:'card-data.js'});
	for(const code of inlineScripts)vm.runInContext(code,share.sandbox,{filename:'card-ledger-v2.html (out-of-range hash)'});
	assert.equal(share.els.budget.value,'5');
	assert.equal(share.els.turns.value,'1');
	assert.equal(share.els['max-cards'].value,'');
	assert.equal(share.els['sort-order'].value,'high');
	assert.equal(share.els.summary.textContent,'15 matching sets');
});
test('URL hash ignores malformed card lines',()=>{
	const share=createSandbox();
	share.win.location.hash='#cards='+encodeURIComponent('A | 1\ninvalid');
	vm.runInContext(dataScript,share.sandbox,{filename:'card-data.js'});
	for(const code of inlineScripts)vm.runInContext(code,share.sandbox,{filename:'card-ledger-v2.html (malformed cards hash)'});
	assert.equal(share.els.cards.value,DEFAULT_CARDS);
	assert.equal(share.els.summary.textContent,'15 matching sets');
});
test('URL hash restores turns above the hand limit',()=>{
	const share=createSandbox();
	share.win.location.hash='#turns=50';
	vm.runInContext(dataScript,share.sandbox,{filename:'card-data.js'});
	for(const code of inlineScripts)vm.runInContext(code,share.sandbox,{filename:'card-ledger-v2.html (many turns)'});
	assert.equal(share.els.turns.value,'50');
	assert.equal(share.els.summary.textContent,'15 matching sets');
});
test('saved plans persist, load, and delete',()=>{
	win.localStorage.clear();
	prepareDefault();
	els['preset-name'].value='My plan';
	els['preset-save'].dispatch('click');
	assert.match(els['preset-status'].textContent,/Saved "My plan"/);
	assert.equal(els['preset-status'].className,'hint');
	const stored=JSON.parse(win.localStorage.getItem('ap-planner-presets-v1'));
	assert.equal(stored['My plan'].budget,'5');
	assert.equal(stored['My plan'].turns,'1');
	assert.equal(stored['My plan'].cards,DEFAULT_CARDS);
	assert.equal(stored['My plan'].servant,'saber-nero');
	assert.equal(els['preset-select'].children.length,1);
	els.budget.value='1';els.turns.value='3';els['max-cards'].value='1';els.cards.value='A | 1';els['sort-order'].value='high';
	els['preset-select'].value='My plan';
	els['preset-load'].dispatch('click');
	assert.equal(els.budget.value,'5');
	assert.equal(els.turns.value,'1');
	assert.equal(els['max-cards'].value,'');
	assert.equal(els.cards.value,DEFAULT_CARDS);
	assert.equal(els['sort-order'].value,'low');
	assert.match(els['preset-status'].textContent,/Loaded "My plan"/);
	els['preset-delete'].dispatch('click');
	assert.equal(win.localStorage.getItem('ap-planner-presets-v1'),'{}');
	assert.equal(els['preset-select'].children.length,0);
	assert.match(els['preset-status'].textContent,/Deleted "My plan"/);
});
test('saved plans preserve servant selection and starter flags',()=>{
	win.localStorage.clear();
	prepareDefault();
	els.budget.value='10';els.cards.value='Sword Slice | 1';
	changeServant('archer-emiya');
	assert.match(allText(els.results.children[0]),/Starter draw/);
	els['preset-name'].value='Archer plan';
	els['preset-save'].dispatch('click');
	const stored=JSON.parse(win.localStorage.getItem('ap-planner-presets-v1'));
	assert.equal(stored['Archer plan'].servant,'archer-emiya');
	changeServant('saber-nero');
	assert.doesNotMatch(allText(els.results.children[0]),/Starter draw/);
	els.budget.value='1';els.cards.value='Slash | 1';
	els['preset-select'].value='Archer plan';
	els['preset-load'].dispatch('click');
	assert.equal(els['servant-select'].value,'archer-emiya');
	assert.match(els['starter-deck'].textContent,/Sword Slice/);
	assert.match(allText(els.results.children[0]),/Starter draw/);
	resetLibraryToSaber();
	win.localStorage.clear();
});
test('saving a plan requires a name',()=>{
	win.localStorage.clear();
	els['preset-name'].value='  ';
	els['preset-save'].dispatch('click');
	assert.match(els['preset-status'].textContent,/Enter a plan name/);
	assert.equal(els['preset-status'].className,'hint error');
});
test('blocked localStorage does not break initialization',()=>{
	const blocked=createSandbox();
	Object.defineProperty(blocked.win,'localStorage',{get(){throw new Error('blocked')}});
	assert.doesNotThrow(()=>{
		vm.runInContext(dataScript,blocked.sandbox,{filename:'card-data.js'});
		for(const code of inlineScripts)vm.runInContext(code,blocked.sandbox,{filename:'card-ledger-v2.html (blocked storage)'});
	});
	blocked.els['preset-name'].value='X';
	blocked.els['preset-save'].dispatch('click');
	assert.match(blocked.els['preset-status'].textContent,/Could not save/);
});
test('removing a result slot edits the card slots',()=>{
	prepareDefault();
	const remove=descendants(els.results.children[0]).find(node=>/^Remove /.test(String((node.getAttribute&&node.getAttribute('aria-label'))||'')));
	assert.ok(remove,'expected a remove control');
	remove.dispatch('click');
	assert.equal(els.cards.value.split(/\r?\n/).length,3);
	assert.equal(els['slot-count'].textContent,'3 / 12 slots');
	assert.equal(els.summary.textContent,'7 matching sets');
});
test('editing a result slot cost updates the card slots',()=>{
	prepareDefault();
	const entry=els.results.children[0];
	const edit=descendants(entry).find(node=>/^Edit cost /.test(String((node.getAttribute&&node.getAttribute('aria-label'))||'')));
	assert.ok(edit,'expected a cost edit control');
	edit.dispatch('click');
	const input=descendants(entry).find(node=>String(node.tagName).toUpperCase()==='INPUT');
	assert.ok(input,'expected an inline cost input');
	assert.match(String(input.getAttribute('aria-label')),/press Enter to apply/);
	input.value='0';
	input.dispatch('blur');
	assert.match(els.cards.value,/^Slash \| 1$/m,'blur should not commit the edit');
	edit.dispatch('click');
	const retry=descendants(entry).find(node=>String(node.tagName).toUpperCase()==='INPUT');
	retry.value='0';
	retry.dispatch('keydown',{key:'Enter',preventDefault(){}});
	assert.match(els.cards.value,/^Slash \| 0$/m);
});
test('dropping multiline text is rejected',()=>{
	prepareDefault();
	const before=els.cards.value;
	const store={'text/plain':'Slash | 1\nHard Strike | 2'};
	const transfer={getData:type=>store[type]||'',dropEffect:''};
	els.cards.dispatch('drop',{dataTransfer:transfer,preventDefault(){}});
	assert.equal(els.cards.value,before);
	assert.match(els['library-status'].textContent,/single card line/);
});
test('dragging a library card adds a slot',()=>{
	prepareDefault();
	const card=findCard('Slash');
	assert.equal(card.getAttribute('draggable'),'true');
	const store={};
	const transfer={setData:(type,value)=>{store[type]=value},getData:type=>store[type]||'',effectAllowed:'',dropEffect:''};
	card.dispatch('dragstart',{dataTransfer:transfer});
	assert.equal(store['text/plain'],'Slash | 1');
	const preventDefault=()=>{};
	els.cards.dispatch('dragover',{dataTransfer:transfer,preventDefault});
	els.cards.dispatch('drop',{dataTransfer:transfer,preventDefault});
	assert.equal(els.cards.value.split(/\r?\n/).slice(-1)[0],'Slash | 1');
	assert.equal(els['slot-count'].textContent,'5 / 12 slots');
});
test('card names render as text',()=>{
	calculate('1','<img src=x onerror=alert(1)> | 1');
	assert.equal(allText(els.results.children[0].children[0].children[0]),'<img src=x onerror=alert(1)> 1 AP ×');
});
test('slot count tracks input edits and reset',()=>{
	els.cards.value='A | 1\n\n  \nB | 2';
	els.cards.dispatch('input');
	assert.equal(els['slot-count'].textContent,'2 / 12 slots');
	els.example.dispatch('click');
	assert.equal(els['slot-count'].textContent,'4 / 12 slots');
	els.cards.value=Array.from({length:12},(_,i)=>'Card '+i+' | 0').join('\n');
	els.cards.dispatch('input');
	assert.equal(els['slot-count'].textContent,'12 / 12 slots');
});

// Library filtering / rendering
test('library search narrows case-insensitively and clears cleanly',()=>{
	const saber=DATA.servants[0];
	const level1=availableAt(saber.cards,1);
	resetLibraryToSaber();
	const unique=level1.find(c=>level1.filter(other=>other.name.toLowerCase().includes(c.name.toLowerCase())).length===1);
	assert.ok(unique,'expected at least one unique Saber level 1 card name');
	const query=unique.name.toUpperCase();
	const expected=expectedVisible(saber,1,'all','all',query);
	assert.ok(expected.length>=1&&expected.length<level1.length);
	typeSearch(query);
	assertLibraryMatches(saber,1,expected);
	els['library-status'].textContent='stale';
	typeSearch('zzzz-no-such-card');
	assert.equal(countAddButtons(els.library),0);
	assert.equal(els['library-summary'].textContent,'Showing 0 of 42 available at level 1 (46 total)');
	assert.equal(els['library-status'].textContent,'');
	typeSearch('');
	assertLibraryMatches(saber,1,level1);
});
test('library category filter shows only exact category',()=>{
	const saber=DATA.servants[0];
	const level1=availableAt(saber.cards,1);
	const counts={};
	for(const c of level1)counts[c.category]=(counts[c.category]||0)+1;
	const category=Object.keys(counts).find(k=>counts[k]>0&&counts[k]<level1.length);
	assert.ok(category,'expected at least one partial category filter');
	resetLibraryToSaber();
	changeCategory(category);
	const expected=expectedVisible(saber,1,category,'all','');
	assert.ok(expected.length>0&&expected.length<level1.length);
	assertLibraryMatches(saber,1,expected);
	for(const item of els.library.children)assert.ok(allText(item).includes(category));
	changeCategory('all');
	assertLibraryMatches(saber,1,level1);
});
test('library keyword filter supports exact keyword including None',()=>{
	const saber=DATA.servants[0];
	const level1=availableAt(saber.cards,1);
	const counts={};
	for(const c of level1)counts[c.keyword]=(counts[c.keyword]||0)+1;
	const keyword=(counts['None']>0&&counts['None']<level1.length)?'None':Object.keys(counts).find(k=>counts[k]>0&&counts[k]<level1.length);
	assert.ok(keyword,'expected at least one partial keyword filter');
	resetLibraryToSaber();
	changeKeyword(keyword);
	const expected=expectedVisible(saber,1,'all',keyword,'');
	assert.ok(expected.length>0&&expected.length<level1.length);
	assertLibraryMatches(saber,1,expected);
	if(keyword!=='None'){
		const label=new RegExp(keyword.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'));
		for(const item of els.library.children)assert.match(allText(item),label);
	}
	changeKeyword('all');
	assertLibraryMatches(saber,1,level1);
});
test('library search combines with category and keyword filters',()=>{
	const saber=DATA.servants[0];
	const level1=availableAt(saber.cards,1);
	const category=level1[0].category;
	const keyword=level1[0].keyword;
	const query=level1[0].name.charAt(0).toLowerCase();
	resetLibraryToSaber();
	changeCategory(category);
	changeKeyword(keyword);
	typeSearch(query);
	const expected=expectedVisible(saber,1,category,keyword,query);
	assert.ok(expected.length>0);
	assertLibraryMatches(saber,1,expected);
});
test('library searches and filters find shared and starter cards',()=>{
	const saber=DATA.servants[0],archer=DATA.servants[1],caster=DATA.servants[2];
	resetLibraryToSaber();
	changeCategory('Defense');
	changeKeyword('None');
	typeSearch('tactical');
	assertLibraryMatches(saber,1,expectedVisible(saber,1,'Defense','None','tactical'));
	assert.ok(findCard('Tactical Guard'));
	assertCardCost('Tactical Guard',1);
	changeCategory('all');
	changeKeyword('all');
	typeSearch('Guard Supply');
	assertLibraryMatches(saber,1,expectedVisible(saber,1,'all','all','Guard Supply'));
	assert.ok(findCard('Guard Supply'));
	assertCardCost('Guard Supply',1);
	els['category-filter'].value='Defense';
	els['keyword-filter'].value='None';
	typeSearch('guard supply');
	assertLibraryMatches(saber,1,expectedVisible(saber,1,'Defense','None','guard supply'));
	for(const [id,servant,available,total] of [['archer-emiya',archer,41,44],['caster-tamamo',caster,41,43]]){
		changeServant(id);
		changeLevel(1);
		assert.equal(els['library-summary'].textContent,librarySummaryText(available,available,total,1));
		typeSearch('Guard & Blast');
		assert.equal(els['library-summary'].textContent,librarySummaryText(1,available,total,1));
		assert.ok(findCard('Guard & Blast'),id+' should render Guard & Blast');
		assertCardCost('Guard & Blast',1);
		changeCategory('Defense');
		changeKeyword('None');
		assert.ok(findCard('Guard & Blast'),id+' Guard & Blast should match Defense/None filters');
		changeCategory('all');
		changeKeyword('all');
		typeSearch('');
		assert.ok(findCard('Tactical Guard'));
		assert.ok(findCard('Guard Supply'));
	}
});
test('library search event filters cards and clears status',()=>{
	const saber=DATA.servants[0];
	resetLibraryToSaber();
	els['library-status'].textContent='stale';
	els['library-status'].className='hint error';
	els['card-search'].value='Tactical Guard';
	els['card-search'].dispatch('search');
	assertLibraryMatches(saber,1,expectedVisible(saber,1,'all','all','Tactical Guard'));
	assert.ok(findCard('Tactical Guard'));
	assert.equal(els['library-status'].textContent,'');
	assert.equal(els['library-status'].className,'hint');
	els['library-status'].textContent='stale';
	els['library-status'].className='hint error';
	els['card-search'].value='Guard Supply';
	els['card-search'].dispatch('search');
	assertLibraryMatches(saber,1,expectedVisible(saber,1,'all','all','Guard Supply'));
	assert.ok(findCard('Guard Supply'));
	assert.equal(els['library-status'].textContent,'');
	assert.equal(els['library-status'].className,'hint');
});
test('servant change resets filters/search and updates library and starter deck',()=>{
	const saber=DATA.servants[0],archer=DATA.servants[1],caster=DATA.servants[2];
	resetLibraryToSaber();
	changeCategory(availableAt(saber.cards,1)[0].category);
	changeKeyword('None');
	typeSearch('slash');
	els['library-status'].textContent='stale message';
	changeServant('caster-tamamo');
	assert.equal(els['category-filter'].value,'all');
	assert.equal(els['keyword-filter'].value,'all');
	assert.equal(els['card-search'].value,'');
	assert.equal(els['library-status'].textContent,'');
	assertLibraryMatches(caster,1,availableAt(caster.cards,1));
	assert.match(els['starter-deck'].textContent,/Starter deck \(13 cards, 13 AP\):/);
	changeServant('archer-emiya');
	assert.equal(els['category-filter'].value,'all');
	assert.equal(els['keyword-filter'].value,'all');
	assert.equal(els['card-search'].value,'');
	assertLibraryMatches(archer,1,availableAt(archer.cards,1));
	assert.match(els['starter-deck'].textContent,/Starter deck \(13 cards, 14 AP\):/);
	changeServant('saber-nero');
	assertLibraryMatches(saber,1,availableAt(saber.cards,1));
	assert.match(els['starter-deck'].textContent,/Slash ×4 \(1 AP\)/);
});
test('library status clears on filter, search, level, and servant changes',()=>{
	resetLibraryToSaber();
	els['library-status'].textContent='Added X (1 AP) to card slots.';
	changeCategory('all');
	assert.equal(els['library-status'].textContent,'');
	els['library-status'].textContent='Added X (1 AP) to card slots.';
	changeKeyword('all');
	assert.equal(els['library-status'].textContent,'');
	els['library-status'].textContent='Added X (1 AP) to card slots.';
	typeSearch('');
	assert.equal(els['library-status'].textContent,'');
	els['library-status'].textContent='Added X (1 AP) to card slots.';
	changeLevel('1');
	assert.equal(els['library-status'].textContent,'');
	els['library-status'].textContent='Added X (1 AP) to card slots.';
	changeServant('saber-nero');
	assert.equal(els['library-status'].textContent,'');
});

// Level-dependent availability / costs
test('Saber level change updates availability (Aestus Domus Aurea only at level 6)',()=>{
	const saber=DATA.servants[0];
	resetLibraryToSaber();
	assert.equal(isCardRendered('Aestus Domus Aurea'),false);
	changeLevel(6);
	assert.equal(els['library-summary'].textContent,'46 available at level 6 (46 total)');
	assert.equal(els.library.children.length,46);
	assert.ok(findCard('Aestus Domus Aurea'));
	assert.match(allText(findCard('Aestus Domus Aurea')),/\b\d+ AP\b/);
	changeLevel(1);
	assert.equal(isCardRendered('Aestus Domus Aurea'),false);
	assertLibraryMatches(saber,1,availableAt(saber.cards,1));
});
test('level change keeps category, keyword, and search filters',()=>{
	const saber=DATA.servants[0];
	resetLibraryToSaber();
	changeCategory(availableAt(saber.cards,1)[0].category);
	changeKeyword('all');
	typeSearch('s');
	changeLevel(6);
	assert.equal(els['category-filter'].value,availableAt(saber.cards,1)[0].category);
	assert.equal(els['keyword-filter'].value,'all');
	assert.equal(els['card-search'].value,'s');
	const expected=expectedVisible(saber,6,availableAt(saber.cards,1)[0].category,'all','s');
	assertLibraryMatches(saber,6,expected);
	assert.match(els['library-summary'].textContent,/of 46 available at level 6 \(46 total\)$/);
});
test('level 6 counts include shared cards for all servants',()=>{
	const cases=[['saber-nero',46],['archer-emiya',44],['caster-tamamo',43]];
	const shared=['Tactical Guard','Instant Guard','Attack Boost','Conserve Mana','Quick Draw','Guard Supply','Guard & Blast'];
	for(const [id,count] of cases){
		changeServant(id);
		changeLevel(6);
		assert.equal(els['library-summary'].textContent,librarySummaryText(count,count,count,6));
		assert.equal(els.library.children.length,count);
		for(const name of shared)assert.ok(findCard(name),id+' level 6 should include '+name);
	}
});
test('Caster level-dependent costs update in the library',()=>{
	const caster=DATA.servants[2];
	changeServant('caster-tamamo');
	changeLevel(1);
	assertLibraryMatches(caster,1,availableAt(caster.cards,1));
	assertCardCost('Flame Wheel',1);
	assertCardCost("Flame's Protection",1);
	assertCardCost('Curse: Frigid Heaven',1);
	changeLevel(2);
	assertCardCost('Curse: Frigid Heaven',0);
	changeLevel(6);
	assert.equal(els['library-summary'].textContent,'43 available at level 6 (43 total)');
	assertCardCost('Flame Wheel',0);
	assertCardCost("Flame's Protection",0);
	assertCardCost('Curse: Frigid Heaven',0);
});
test('Archer level 1 library and Doujigiri Yasutsuna cost',()=>{
	const archer=DATA.servants[1];
	changeServant('archer-emiya');
	changeLevel(1);
	assertLibraryMatches(archer,1,availableAt(archer.cards,1));
	assert.equal(els['library-summary'].textContent,'41 available at level 1 (44 total)');
	assertCardCost('Doujigiri Yasutsuna',3);
});

// Add button behavior
test('Add button appends card line, updates slot count/status, and invalidates results',()=>{
	prepareDefault();
	assert.equal(els.summary.textContent,'15 matching sets');
	assert.equal(els.copy.disabled,false);
	assert.equal(els.status.textContent,'Ledger updated.');
	clickAdd('Slash');
	const lines=els.cards.value.split(/\r?\n/);
	assert.equal(lines.length,5);
	assert.deepEqual(lines.slice(0,4),DEFAULT_CARDS.split('\n'));
	assert.equal(lines[4],'Slash | 1');
	assert.equal(els['slot-count'].textContent,'5 / 12 slots');
	assert.match(els['library-status'].textContent,/Added Slash \(1 AP\) to card slots\./);
	assert.equal(els.results.children.length,0);
	assert.equal(els.copy.disabled,true);
	assert.equal(els.summary.textContent,'Parameters changed. Calculate to refresh the ledger.');
	assert.equal(els.status.textContent,'');
});
test('Add button uses selected card cost and allows duplicate additions',()=>{
	prepareDefault();
	clickAdd('Hard Strike');
	assert.equal(els.cards.value.split(/\r?\n/).slice(-1)[0],'Hard Strike | 2');
	assert.equal(els['slot-count'].textContent,'5 / 12 slots');
	assert.match(els['library-status'].textContent,/Added Hard Strike \(2 AP\) to card slots\./);
	prepareDefault();
	clickAdd('Slash');
	clickAdd('Slash');
	const lines=els.cards.value.split(/\r?\n/);
	assert.equal(lines.length,6);
	assert.equal(lines[4],'Slash | 1');
	assert.equal(lines[5],'Slash | 1');
	assert.equal(lines.filter(line=>line==='Slash | 1').length,3);
	assert.equal(els['slot-count'].textContent,'6 / 12 slots');
	assert.match(els['library-status'].textContent,/Added Slash \(1 AP\) to card slots\./);
});
test('Add rejects when 12 slots are full without changing textarea',()=>{
	prepareDefault();
	const full=Array.from({length:12},()=>'Slash | 1').join('\n');
	els.budget.value='1';
	els['max-cards'].value='';
	els.cards.value=full;
	els.cards.dispatch('input');
	assert.equal(els['slot-count'].textContent,'12 / 12 slots');
	els.calculate.dispatch('click');
	assert.equal(els.summary.textContent,'12 matching sets');
	assert.equal(els.results.children.length,12);
	const before=els.cards.value;
	clickAdd('Slash');
	assert.equal(els.cards.value,before);
	assert.equal(els['slot-count'].textContent,'12 / 12 slots');
	assert.match(els['library-status'].textContent,/Hand is full/);
	assert.match(els['library-status'].textContent,/12/);
	assert.equal(els.library.children.length,42);
	assert.equal(els.results.children.length,12);
	assert.equal(els.summary.textContent,'12 matching sets');
	assert.equal(els.copy.disabled,false);
});
test('Reset example clears stale full-hand library status',()=>{
	prepareDefault();
	els.cards.value=Array.from({length:12},()=>'Slash | 1').join('\n');
	els.cards.dispatch('input');
	els.budget.value='1';
	els['max-cards'].value='';
	els.calculate.dispatch('click');
	clickAdd('Slash');
	assert.match(els['library-status'].textContent,/Hand is full/);
	assert.match(els['library-status'].className,/\berror\b/);
	els.example.dispatch('click');
	assert.equal(els['library-status'].textContent,'');
	assert.equal(els['library-status'].className,'hint');
	assert.equal(els['slot-count'].textContent,'4 / 12 slots');
	assert.equal(els.summary.textContent,'15 matching sets');
	assert.equal(els.cards.value,DEFAULT_CARDS);
});
test('Add rejects a pasted 13-line hand and reports count and limit',()=>{
	prepareDefault();
	const thirteen=Array.from({length:13},()=>'Slash | 1').join('\n');
	els.cards.value=thirteen;
	els.cards.dispatch('input');
	assert.equal(els['slot-count'].textContent,'13 / 12 slots');
	const before=els.cards.value;
	clickAdd('Slash');
	assert.equal(els.cards.value,before);
	assert.equal(els['slot-count'].textContent,'13 / 12 slots');
	assert.match(els['library-status'].textContent,/Hand is full \(13 nonempty slots; limit 12\)/);
	assert.match(els['library-status'].textContent,/13/);
	assert.match(els['library-status'].textContent,/12/);
	assert.match(els['library-status'].className,/\berror\b/);
	assert.equal(els.library.children.length,42);
});
test('manual textarea input clears stale library status and resets class',()=>{
	prepareDefault();
	els['library-status'].textContent='Hand is full (12 of 12 slots).';
	els['library-status'].className='hint error';
	els.cards.dispatch('input');
	assert.equal(els['library-status'].textContent,'');
	assert.equal(els['library-status'].className,'hint');
});
test('full-hand error sets error class and successful add resets it',()=>{
	prepareDefault();
	els.cards.value=Array.from({length:12},()=>'Slash | 1').join('\n');
	els.cards.dispatch('input');
	clickAdd('Slash');
	assert.match(els['library-status'].textContent,/Hand is full/);
	assert.match(els['library-status'].className,/\berror\b/);
	els.cards.value=Array.from({length:11},()=>'Slash | 1').join('\n');
	clickAdd('Slash');
	assert.match(els['library-status'].textContent,/Added Slash \(1 AP\) to card slots\./);
	assert.equal(els['library-status'].className,'hint');
	assert.doesNotMatch(els['library-status'].className,/\berror\b/);
	assert.equal(els['slot-count'].textContent,'12 / 12 slots');
});
test('Add on empty or whitespace textarea appends a clean line',()=>{
	prepareDefault();
	els.cards.value='';
	els.cards.dispatch('input');
	clickAdd('Slash');
	assert.equal(els.cards.value,'Slash | 1');
	assert.equal(els['slot-count'].textContent,'1 / 12 slots');
	assert.match(els['library-status'].textContent,/Added Slash \(1 AP\) to card slots\./);
	els.cards.value=' \n\t \n';
	els.cards.dispatch('input');
	clickAdd('Slash');
	assert.equal(els.cards.value,'Slash | 1');
	assert.equal(els['slot-count'].textContent,'1 / 12 slots');
});
test('budget 0 with a zero-cost card yields one matching set',()=>{
	calculate('0','Free | 0');
	assert.equal(els.summary.textContent,'1 matching set');
	assert.equal(els.results.children.length,1);
	assert.equal(allText(els.results.children[0].children[0].children[0]),'Free 0 AP ×');
});
test('cost above MAX_SAFE_INTEGER is rejected',()=>{
	calculate('5','A | 9007199254740992');
	assert.equal(els.copy.disabled,true);
	assert.match(els.status.textContent,/Slot 1/);
	assert.match(els.status.textContent,/too large/);
});
test('empty or unknown servant/level values fall back safely',()=>{
	const saber=DATA.servants[0];
	resetLibraryToSaber();
	for(const value of ['','Unknown']){
		els['servant-select'].value=value;
		els['servant-select'].dispatch('change');
		assertLibraryMatches(saber,1,availableAt(saber.cards,1));
		assert.match(els['starter-deck'].textContent,/Starter deck \(13 cards, 12 AP\):/);
	}
	for(const value of ['','0','9','x']){
		els['level-select'].value=value;
		els['level-select'].dispatch('change');
		assertLibraryMatches(saber,1,availableAt(saber.cards,1));
	}
});

// XSS safety
test('library rendering, search, and filters treat HTML-like text as data',()=>{
	const saber=DATA.servants[0];
	const original=saber.cards;
	const malicious='<img src=x onerror=alert(1)>';
	const maliciousCard={name:malicious,costByLevel:{'1':1,'2':1,'3':1,'4':1,'5':1,'6':1},category:'Attack',keyword:'None'};
	try{
		saber.cards=original.concat([maliciousCard]);
		els['servant-select'].value='saber-nero';
		els['servant-select'].dispatch('change');
		assert.equal(els.library.children.length,43);
		assert.equal(els['library-summary'].textContent,'43 available at level 1 (47 total)');
		els['card-search'].value=malicious;
		els['card-search'].dispatch('input');
		assert.equal(els.library.children.length,1);
		assert.equal(els['library-summary'].textContent,'Showing 1 of 43 available at level 1 (47 total)');
		const item=els.library.children[0];
		assert.ok(allText(item).includes(malicious));
		const btn=findAddButton(item);
		assert.ok(btn);
		const label=String((btn.getAttribute&&btn.getAttribute('aria-label'))||btn['aria-label']||'');
		assert.ok(label.includes(malicious));
		assert.equal(descendants(item).some(d=>String(d.tagName).toUpperCase()==='IMG'),false);
		els['card-search'].value='<script>alert(1)</script>';
		els['card-search'].dispatch('input');
		assert.equal(countAddButtons(els.library),0);
		assert.equal(els['library-summary'].textContent,'Showing 0 of 43 available at level 1 (47 total)');
		els['card-search'].value='';
		els['card-search'].dispatch('input');
		els['category-filter'].value='<svg onload=alert(1)>';
		els['category-filter'].dispatch('change');
		assert.equal(els['library-summary'].textContent,'43 available at level 1 (47 total)');
		assert.equal(els.library.children.length,43);
		els['keyword-filter'].value='<b>None</b>';
		els['keyword-filter'].dispatch('change');
		assert.equal(els['library-summary'].textContent,'43 available at level 1 (47 total)');
		assert.equal(descendants(els.library).some(d=>['IMG','SVG','SCRIPT'].includes(String(d.tagName).toUpperCase())),false);
	}finally{
		saber.cards=original;
		changeServant('saber-nero');
		changeLevel('1');
	}
});

// Offline copy report
(async()=>{
	calculate('2','A | 1\nB | 1','1');
	await els.copy.dispatch('click');
	test('offline copy includes what-if cap and updated caveat',()=>{
		assert.ok(els.results.previous,'copy fallback textarea should be inserted before results');
		const report=els.results.previous.value;
		assert.match(report,/Budget: 2 AP/);
		assert.match(report,/What-if cap: 1/);
		assert.match(report,/2 matching sets/);
		assert.match(report,/A \[slot 1\]/);
		assert.match(report,/Entered costs and subset rules only/i);
		assert.match(report,/HandMax/i);
		assert.match(report,/\b12\b/);
		assert.match(report,/SameCommandMax is 4/);
		assert.match(report,/DeckEditCommandMaxPerCategory is 8/);
		assert.match(report,/stage-specific AP/i);
		assert.match(report,/combo effects/i);
		assert.doesNotMatch(report,/unverified/i);
		assert.match(els.status.textContent,/selected/i);
	});
	test('offline copy box is readOnly and labelled',()=>{
		assert.equal(els.results.previous.readOnly,true);
		const label=String((els.results.previous.getAttribute&&els.results.previous.getAttribute('aria-label'))||els.results.previous['aria-label']||'');
		assert.match(label,/Results to copy/i);
	});
	els.budget.dispatch('input');
	test('copy fallback box cleared with stale results',()=>{
		assert.equal(els.results.previous,undefined);
	});
	calculate('2','A | 1\nB | 1','1');
	await els.copy.dispatch('click');
	assert.ok(els.results.previous,'expected fallback copy box before testing clipboard success');
	let copiedText='';
	const previousSecure=win.isSecureContext;
	const hadClipboard=hasOwn(nav,'clipboard');
	const previousClipboard=nav.clipboard;
	try{
		win.isSecureContext=true;
		nav.clipboard={writeText:async text=>{copiedText=String(text);}};
		await els.copy.dispatch('click');
		test('clipboard success removes stale fallback box and reports copied',()=>{
			assert.equal(els.results.previous,undefined);
			assert.equal(els.status.textContent,'Results copied.');
			assert.match(copiedText,/What-if cap: 1/);
			assert.match(copiedText,/2 matching sets/);
		});
	}finally{
		win.isSecureContext=previousSecure;
		if(hadClipboard)nav.clipboard=previousClipboard;
		else delete nav.clipboard;
	}
	test('clipboard state restored after success-path test',()=>{
		assert.equal(win.isSecureContext,false);
		assert.equal(hasOwn(nav,'clipboard'),false);
	});
	console.log(count+' tests passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
