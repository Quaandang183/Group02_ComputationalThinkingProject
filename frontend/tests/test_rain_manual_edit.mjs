import assert from 'node:assert/strict';
import { tripsService as service } from '../src/js/services/trips.service.js';
import { freeSlot } from '../src/js/services/manual-slots.js';
import { rainPanel } from '../src/js/features/trips/rain-options.js';

const store = () => {
  const m = new Map();
  return {setItem:(k,v)=>m.set(k,v),getItem:k=>m.get(k)??null,removeItem:k=>m.delete(k)};
};
globalThis.localStorage=store();
globalThis.sessionStorage=store();
localStorage.setItem('tripwise_use_mock_api','false');
localStorage.setItem('tripwise_api_base_url','http://test.invalid');
const days = [1,2,3].map(n=>({day_number:n,date:'2027-03-'+(14+n),
 items:[{item_id:'id'+n,place_id:'out'+n,place_name:'Hồ '+n,start_time:'09:00',end_time:'10:00'}]}));
const seed={trip_id:'T',status:'ACTIVE',revision:7,days};
const place={place_id:'cafe',place_name:'Bliss coffee',opening_hours:'08:00 - 21:00'};
let trip=structuredClone(seed), mode='ok', put=0, reads=0, forecasts=[];
const json=(x,status=200)=>new Response(JSON.stringify(x),{headers:{'content-type':'application/json'},status});
const sleep=globalThis.setTimeout;
globalThis.setTimeout=(fn,ms,...args)=>sleep(fn, [1500,3500].includes(ms)?0:ms,...args);
globalThis.fetch=async(url,opts)=>{
 if (url.endsWith('/rain-options'))return json({trip_id:'T',revision:7,days:forecasts});
 if (url.endsWith('/trips/T')) {reads++; return json(trip);}
 assert.ok(url.endsWith('/trips/T/manual-edit'));
 put++;
 const body=JSON.parse(opts.body);
 assert.equal(body.expected_revision,trip.revision);
 if(mode==='conflict')return json({detail:'Conflict'},409);
 if(mode==='timeout-before')throw new DOMException('timeout','AbortError');
 trip.revision++;
 trip.days=body.days.map((d,i)=>({...trip.days[i],items:d.items.map(x=>({item_id:'new',...x}))}));
 if(mode==='timeout-after')throw new DOMException('timeout','AbortError');
 if(mode==='lost')throw new Error('offline');
 if(mode==='bad-response')return json({saved:true,updated_trip:seed});
 return json({saved:true,updated_trip:trip});
};
for (mode of ['ok','lost','timeout-after','bad-response']) {
 trip=structuredClone(seed); reads=put=0;
 service.saveActiveTrip({...seed,trip_id:'other',days:[]});
 const r=await service.applyPlaceToTripDay('T',2,place);
 assert.equal(r.saved,true);
 assert.equal(put,1);
 assert.equal(reads,mode==='ok'?1:2);
 const saved=(await service.getTripDetail('T')).trip;
 assert.deepEqual(saved.days.map(d=>d.items.map(x=>x.place_id)),[['out1'],['out2','cafe'],['out3']]);
 await assert.rejects(service.applyPlaceToTripDay('T',2,place),/đã có/);
 assert.equal(put,1);
}
trip=structuredClone(seed); put=0;
await assert.rejects(service.applyPlaceToTripDay('T',5,place),/Ngày đã chọn/);
await assert.rejects(service.applyPlaceToTripDay('T',1,place,'id2'),/Điểm cần thay/);
await assert.rejects(service.applyPlaceToTripDay('T',2,place,'id2',6),/Lịch đã thay đổi/);
assert.equal(put,0);
mode='timeout-before';
await assert.rejects(service.applyPlaceToTripDay('T',2,place),e=>e.code==='SAVE_UNCONFIRMED');
assert.equal(put,1);
mode='conflict';
await assert.rejects(service.applyPlaceToTripDay('T',2,place),e=>e.status===409);
assert.equal(put,2);
const day={items:[],fixed_events:[{start_time:'11:00',end_time:'12:30'}],activity_windows:[{start_time:'11:00',end_time:'14:00'}]};
assert.equal(freeSlot(day,place).start_time,'12:50');
assert.throws(()=>freeSlot(day,{opening_hours:'17:00 - 19:00'}),/Không tìm/);
console.log('PASS: trip, day, item, revision, 409, lost/late reply, no duplicate PUT, windows and reload');

class Element {
  constructor(tag){this.tag=tag;this.style={};this.children=[];this.refs={};}
  querySelector(key){return this.refs[key]??=new Element(key);}
  querySelectorAll(tag){return this.children.flatMap(el=>[...(el.tag===tag?[el]:[]),...el.querySelectorAll(tag)]);}
  addEventListener(){}
  setAttribute(){}
  append(el){this.children.push(el);}
  replaceChildren(){this.children=[];}
  showModal(){this.open=true;}
  close(){this.open=false;}
}
const dialog=new Element(), box=new Element(), weather=new Element();
weather.parentElement=new Element();
globalThis.document={createElement:tag=>new Element(tag),getElementById:()=>dialog};
globalThis.location={href:''};
const ui=rainPanel(box,weather,()=>({trip:seed,day:days[1]}));
await ui.refresh(seed);
assert.equal(box.style.display,'none');
forecasts=days.map(d=>({...d,forecast:{date:d.date,available:true,rain_probability_percent:80},
  options:[{...d.items[0],alternative:place,samples:d.day_number===1?[]:[{time:'10:00',percent:80}]}]}));
mode='ok';put=0;
await ui.refresh(seed);
assert.ok(box.querySelector('#btnAiManualEdit').href.includes('day=2&date=2027-03-16'));
box.querySelector('#btnAiPillGreen').onclick();
assert.equal(dialog.open,true);
const content=dialog.querySelector('#rainBody');
assert.equal(content.querySelectorAll('section').length,3);
assert.match(content.querySelectorAll('h3')[0].textContent,/16\/03\/2027/);
assert.match(content.querySelectorAll('small')[1].textContent,/chưa có giờ/);
assert.equal(put,0);
await content.querySelectorAll('button')[0].onclick();
assert.equal(put,1);
assert.deepEqual(trip.days.map(d=>d.items[0].place_id),['out1','cafe','out3']);
assert.equal(trip.days[1].items[0].start_time,'09:00');
assert.match(location.href,/day=2/);
console.log('PASS: no forecast, three days, preview, unknown hour, selected day, explicit apply and same slot');
