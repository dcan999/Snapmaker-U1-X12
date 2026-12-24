(()=>{
const style=document.createElement('style');
style.textContent=`
#rxOpen{background:#233243;color:#c6d4e4;border:1px solid #46566a;border-radius:6px;font:600 13px sans-serif;padding:0 7px;width:auto;min-width:0;height:36px;min-height:36px;flex:none;touch-action:manipulation}
.can-dock-header:has(#rxOpen){gap:5px;padding-inline:6px}
.can-dock-header:has(#rxOpen) h2{font-size:16px;line-height:1.05}
.can-dock-header:has(#rxOpen) .u1x12-xyz-launch{font-size:13px;padding-inline:6px;min-width:0}
#rxDialog [hidden]{display:none!important} #rxDialog section{position:sticky;bottom:0} #rxDialog button{touch-action:manipulation}
#rxDialog{box-sizing:border-box;margin:auto;padding:12px;width:min(470px,98vw);height:min(304px,98vh);max-height:98vh;max-width:98vw;overflow:auto;background:#101c2b;color:white;border:1px solid #516477;border-radius:12px;font:16px/1.22 sans-serif}
#rxDialog::backdrop{background:#060b14eb}
#rxDialog *{box-sizing:border-box}
#rxDialog header,#rxDialog section,#rxDialog label{display:flex;gap:7px;align-items:center;justify-content:space-between}
#rxDialog button{font:bold 16px sans-serif;min-height:43px;padding:6px 11px;border:none;border-radius:7px;background:#32485d;color:white}
#rxDialog button:disabled{opacity:.42}
#rxDialog label{justify-content:start;margin:9px 0;min-height:46px}
#rxDialog p{margin:6px 0;color:#ffd292}
#rxDialog input{width:26px;height:26px;flex-shrink:0}
#rxDialog #rxGo{width:100%;background:#0f7183}
#rxDialog #rxStop{width:100%;background:#b52c36;height:46px}
#rxDialog output{display:block;min-height:20px;margin:5px 0;overflow-wrap:anywhere}
`;document.head.append(style);
const modal=document.createElement('dialog');modal.id='rxDialog';document.body.append(modal);
let busy=false,client,stopping=false;
const find=id=>modal.querySelector('#rx'+id);
function open(){
 if(modal.open||busy||document.hidden)return;
 modal.innerHTML='<header><strong>Recover Docks</strong><button id="rxClose" disabled>Close</button></header><output id="rxState">Checking both docks. No motion.</output><div id="rxBody"></div><section><button id="rxStop">Cancel</button></section>';
 find('Close').onclick=()=>{if(!busy)modal.close()};
 find('Stop').onclick=stop;
 find('Close').disabled=false;
 find('Stop').hidden=true;
 find('State').textContent='Use after loss of dock position. This checks both docks before you choose whether to seek upward.';
 const box=find('Body');
 box.innerHTML='<p>All tools seated. Carriage empty at X/Y 0–3 mm. Clear both dock paths. Stay with the printer.</p><p>Do not use for a tool still on the carriage.</p><button id="rxGo">Start Recovery</button>';
 box.lastElementChild.onclick=()=>{
   if(busy||document.hidden)return;
   box.replaceChildren();find('Stop').hidden=false;find('Close').disabled=true;
   find('State').textContent='Checking both docks. No travel.';start()
 };
 modal.showModal();
}
window.x12Recovery=open;
async function send(body){
 const ac=new AbortController(),timer=setTimeout(()=>ac.abort(),1100);
 try{
 const r=await fetch('/api/u1x12/recovery-up',{method:'POST',headers:{'Content-Type':'application/json','X-U1X8-Action':'can-dock','X-U1X8-Client':client},body:JSON.stringify(body),signal:ac.signal});
 const data=await r.json();if(!r.ok||data.client!==client)throw Error(data.error||'Session lost');
 return data
 }finally{clearTimeout(timer)}
}
function stop(){
 if(!busy||stopping)return;
 stopping=true;find('Body').replaceChildren();find('State').textContent='Stop requested. Stay clear.';
 send({stop:true}).catch(()=>{})
}
modal.oncancel=e=>{if(busy){e.preventDefault();stop()}};
document.addEventListener('visibilitychange',()=>{if(document.hidden)stop()});
window.addEventListener('pagehide',stop);
async function start(){
 client=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
 busy=true;stopping=false;
 let accepted=false;
 try{
 let r=await send({preflight:true});
 while(r.phase==='active'){
 if(!stopping&&!accepted)find('State').textContent=r.stage;
 if(r.review&&!stopping&&!accepted&&!find('Go')){
  const box=find('Body');
  find('State').textContent='Verify both docks before starting';
  for(const n of [2,3]){
   const row=document.createElement('div');
   row.textContent='D'+n+(r.stalled.includes(n)?' · Must be level against both top stops. No move.':' · Within 100 mm of top. Seek up at 5 mm/s.');
   box.append(row)
  }
  const hint=document.createElement('p');
  hint.textContent='All tools seated. Empty carriage front left (X/Y 0–3 mm). Both paths clear. Keep hands out.';
  const go=document.createElement('button');go.id='rxGo';go.textContent='Confirmed · Recover both';
  go.onclick=()=>{
   if(accepted||stopping||!busy||document.hidden)return;
   accepted=true;box.replaceChildren();find('Stop').textContent='STOP';
   find('State').textContent='Rechecking drives. Stay clear.';
   send({visual:true}).catch(stop)
  };
  box.append(hint,go)
 }
 if(accepted&&!r.review&&!stopping)find('State').textContent=r.stage;
 await new Promise(resolve=>setTimeout(resolve,160));
 r=await send(stopping?{stop:true}:{poll:true})
 }
 find('State').textContent=(!accepted&&stopping&&/Stop requested[.] Inspect dock[.]$/.test(r.stage))?'Recovery cancelled. No motion performed.':(r.phase==='stopped'?'Both stopped · ':'Stopped or blocked · ')+r.stage
 }catch(e){
 stop();find('State').textContent='State unknown. Stay clear. Verify standstill before closing. '+e.message;
 await new Promise(resolve=>setTimeout(resolve,2500));find("Close").textContent="Close after stop";
 }
 busy=false;find('Close').disabled=false;find('Stop').remove();find('Body').replaceChildren()
}
})();
