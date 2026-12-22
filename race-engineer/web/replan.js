// Plan B : recalcule la fin de la course depuis la situation réelle (tour, essence, gommes déjà utilisées).
// Même méthode que la page Stratégie (mêmes réglages : temps au tour, vie des gommes, stand, règles),
// mais en partant du tour où tu rentres au lieu du départ. Le calcul prend quelques millisecondes.
(function(){
const CNR={S:"Soft",M:"Medium",H:"Hard"},KS=["S","M","H"];
const fin=x=>typeof x==="number"&&isFinite(x);
const num=v=>v===""||v==null?NaN:typeof v==="number"?v:parseFloat(String(v).replace(",","."));
function parseLap(s){s=String(s??"").trim().replace(",",".");const m=s.match(/^(\d+):(\d{1,2}(?:\.\d+)?)$/);return m?+m[1]*60+ +m[2]:num(s)}
function readS(){try{const o=JSON.parse(localStorage.getItem("gt7-endu-v1")||"null");return o&&o.S||null}catch(e){return null}}
function readPlan(){try{return JSON.parse(localStorage.getItem("gt7-plan")||"null")}catch(e){return null}}

// réglages de la page Stratégie ; c = conso réelle (L/tour) si on l'a, sinon celle des réglages
function params(c){
  const S=readS();if(!S)return null;
  const P={mode:S.mode||"time",T:num(S.duree)*60,L:Math.floor(num(S.laps)),tank:num(S.tank),rate:num(S.rate),
    pitMode:S.pitMode||"rate",pitFull:num(S.pitFull),pitTyre:num(S.pitTyre),nReq:+S.nReq||1};
  const c0=S.consMode==="avg"?num(S.cAvg):(num(S.mDeb)-num(S.mFin))/num(S.mTours);
  P.c=c>0?c:c0;
  P.comps=KS.map(k=>{const x=S[k]||{};return{k,lap:parseLap(x.lap),life:Math.floor(num(x.life)),req:!!x.req&&!x.no,no:!!x.no}});
  P.nReq=Math.max(1,Math.min(P.nReq,P.comps.filter(g=>!g.no).length)); // gomme interdite : on ne peut pas en exiger 3
  P.fuelCap=x=>P.c>0?Math.max(0,Math.floor(x/P.c+1e-9)):999;
  P.stopTime=add=>P.pitMode==="rate"?P.pitTyre+add/P.rate:(add>0?P.pitFull:P.pitTyre);
  const ok=P.c>0&&P.tank>0&&P.pitTyre>0&&(P.pitMode!=="rate"||P.rate>0)&&(P.pitMode!=="fixed"||P.pitFull>0)&&
    P.comps.some(g=>!g.no)&&P.comps.every(g=>g.no||g.lap>0&&g.life>=1)&&(P.mode==="laps"?P.L>0:P.T>0);
  return ok?P:null;
}

// suites de k relais qui respectent les règles, en tenant compte des gommes déjà utilisées
function sequences(k,P,used,first){const out=[],C=P.comps;
  for(let a=0;a<=k;a++)for(let b=0;a+b<=k;b++){const n=[a,b,k-a-b];
    if(C.some((g,j)=>g.req&&!used.has(g.k)&&n[j]<1||g.no&&n[j]>0))continue; // imposée manquante ou interdite
    const kinds=new Set(used);C.forEach((g,j)=>{if(n[j]>0)kinds.add(g.k)});if(kinds.size<P.nReq)continue;
    const flat=[];C.forEach((g,j)=>{for(let x=0;x<n[j];x++)flat.push(g)});flat.sort((p,q)=>p.lap-q.lap);
    const seen=new Set();flat.forEach((f,fi)=>{if(seen.has(f.k)||(first&&f.k!==first))return;seen.add(f.k);
      const rest=flat.slice();rest.splice(fi,1);out.push([f,...rest])})}
  return out}

// répartit n tours (1 mini par relais, les gommes rapides d'abord) puis compte le temps, arrêts compris
function simulate(seq,caps,n,X,P){
  const k=seq.length,s=caps.map(()=>1);let rem=n-k;
  const order=seq.map((g,i)=>i).sort((a,b)=>seq[a].lap-seq[b].lap||caps[b]-caps[a]);
  for(const i of order){const a=Math.min(caps[i]-s[i],rem);s[i]+=a;rem-=a;if(!rem)break}
  if(P.pitMode==="fixed"&&k>1&&k<7)spareFuelStops(seq,caps,s,X,P);
  let fuel=X.fuel,drive=0,pits=0,lapNo=X.fromLap;const rows=[];
  for(let i=0;i<k;i++){let stop=null;
    if(i>0||X.firstStop){const need=s[i]*P.c-fuel,add=need>1e-9?Math.min(need,P.tank-Math.max(0,fuel)):0,t=P.stopTime(add);
      fuel+=add;pits+=t;stop={add,full:add>0,t}}
    rows.push({g:seq[i].k,laps:s[i],from:lapNo,to:lapNo+s[i]-1,stop});
    lapNo+=s[i];drive+=s[i]*seq[i].lap;fuel-=s[i]*P.c}
  return{seq,rows,drive,pits,time:drive+pits,laps:n}}

// temps d'arrêt fixes : on déplace des tours d'un relais à l'autre quand ça évite un arrêt complet (même règle que Stratégie)
function spareFuelStops(seq,caps,s,X,P){const k=seq.length;
  const cost=()=>{let f=X.fuel,t=0;for(let i=0;i<k;i++){if(i>0||X.firstStop){const need=s[i]*P.c-f,add=need>1e-9?Math.min(need,P.tank-Math.max(0,f)):0;f+=add;t+=P.stopTime(add)}t+=s[i]*seq[i].lap;f-=s[i]*P.c}return t};
  let best=cost();
  for(let turn=0;turn<12;turn++){let mv=null;
    for(let i=0;i<k;i++)for(let j=0;j<k;j++){if(i===j)continue;
      for(let m=1;m<s[i]&&s[j]+m<=caps[j];m++){s[i]-=m;s[j]+=m;const t=cost();s[i]+=m;s[j]-=m;if(t<best-1e-6){best=t;mv=[i,j,m]}}}
    if(!mv)return;s[mv[0]]-=mv[2];s[mv[1]]+=mv[2]}}
// heure à laquelle commence le dernier tour (arrêt compris s'il y en a un juste avant)
const lastStart=r=>{const x=r.rows[r.rows.length-1];return r.time-r.seq[r.seq.length-1].lap-(x.laps===1&&x.stop?x.stop.t:0)};

function bestForSeq(seq,X,P){
  const caps=seq.map((g,i)=>Math.min(i===0&&!X.firstStop?P.fuelCap(X.fuel):P.fuelCap(P.tank),g.life));
  if(caps.some(c=>c<1))return null;
  const k=seq.length,sum=caps.reduce((a,b)=>a+b,0);
  if(P.mode==="laps"){const n=X.lapsLeft;return n>=k&&n<=sum?simulate(seq,caps,n,X,P):null}
  // course à la durée : on compte jusqu'au premier passage sur la ligne après la fin du chrono
  const lo=firstAfter(seq,caps,sum,X,P);if(lo===null||k>X.last)return null; // plus de relais que de tours possibles
  let r=simulate(seq,caps,lo,X,P);
  // un tour de plus si le dernier commence encore avant la fin du chrono (sinon un arrêt inutile paraîtrait meilleur)
  for(let n=lo+1;n<=Math.min(sum,X.last);n++){const q=simulate(seq,caps,n,X,P);if(lastStart(q)>=X.timeLeft)break;r=q}
  return r}
// plus petit nombre de tours qui dépasse la fin du chrono avec ces relais (null : ils ne vont pas jusqu'au bout)
function firstAfter(seq,caps,sum,X,P){
  const key=seq.map(g=>g.k).join("");if(X.memo.has(key))return X.memo.get(key);
  let lo=null;
  if(simulate(seq,caps,sum,X,P).time>=X.timeLeft){let hi=sum;lo=seq.length;
    while(lo<hi){const m=Math.floor((lo+hi)/2);if(simulate(seq,caps,m,X,P).time>=X.timeLeft)hi=m;else lo=m+1}}
  X.memo.set(key,lo);return lo}
// tours restants d'une course à la durée : le premier qu'aucune stratégie ne peut boucler avant la fin du chrono.
// Sans cette limite, en fin de course, le « meilleur » plan était celui qui s'arrêtait à chaque tour après le drapeau.
function lastLap(X,P){let before=0,first=null;
  for(let k=1;k<=12;k++){if(first!==null&&k>first+3)break;
    for(const seq of sequences(k,P,X.used,X.first)){const caps=seq.map((g,i)=>Math.min(i===0&&!X.firstStop?P.fuelCap(X.fuel):P.fuelCap(P.tank),g.life));if(caps.some(c=>c<1))continue;
      const sum=caps.reduce((a,b)=>a+b,0),lo=firstAfter(seq,caps,sum,X,P);
      if(lo===null)before=Math.max(before,sum);else{if(first===null)first=k;if(lo>k)before=Math.max(before,lo-1)}}}
  return first===null?0:Math.max(before+1,first)}
const better=(a,b,P)=>!b||(P.mode==="laps"?a.time<b.time:a.laps>b.laps||a.laps===b.laps&&a.time<b.time);

/* X : { fromLap (1er tour du nouveau relais), fuel (L au début de ce tour, avant l'arrêt si firstStop),
         elapsed (s de course écoulées à ce moment), used (Set des gommes déjà roulées), firstStop, first (gomme imposée ou null),
         totalLaps (course aux tours) }
   renvoie la meilleure option pour chaque gomme de départ, la meilleure en premier */
function options(X,P){
  if(P.mode==="laps"){X.lapsLeft=(X.totalLaps>0?X.totalLaps:P.L)-X.fromLap+1;if(!(X.lapsLeft>=1))return[]}
  else{X.timeLeft=P.T-X.elapsed;if(!(X.timeLeft>0))X.timeLeft=1;X.memo=new Map();X.last=lastLap(X,P)}
  const res=[];
  for(const g of (X.first?[X.first]:KS)){let best=null,firstK=null;
    for(let k=1;k<=12;k++){if(firstK!==null&&k>firstK+3)break;
      for(const seq of sequences(k,P,X.used,g)){const r=bestForSeq(seq,X,P);if(r&&better(r,best,P)){best=r}}
      if(best&&firstK===null)firstK=k}
    if(best)res.push(best)}
  res.sort((a,b)=>better(a,b,P)?-1:better(b,a,P)?1:0);
  return res}

/* relais déjà roulés jusqu'au tour « end », d'après les arrêts vraiment faits : un arrêt prévu mais en retard n'a pas eu lieu.
   La gomme vient du plan, comme les relais d'avant le premier tour vu (appli ouverte en cours de course). */
function driven(rows,laps,end){if(!rows.length||end<1)return[];
  const at=n=>rows[Learn.rowAt(rows,n)]||rows[rows.length-1],first=laps.length?laps[0].n:end+1,st=[];
  if(first<=1)st.push([1,at(1)]);else rows.forEach(r=>{if(r.from<=Math.min(first,end))st.push([r.from,r])});
  laps.forEach(l=>{if(l.pit&&l.n<end)st.push([l.n+1,at(l.n+1)])});
  return st.map(([from,r],i)=>{const to=i+1<st.length?st[i+1][0]-1:end;return{g:r.g,from,to,laps:to-from+1,stop:i?r.stop||null:null}}).filter(r=>r.laps>0)}

// le plan complet : les relais déjà roulés + les nouveaux
function buildPlan(opt,X,atLap){const p=readPlan()||{rows:[]};
  const past=driven(p.rows||[],window.__S&&window.__S.laps||[],X.fromLap-1);
  const rows=past.concat(opt.rows.map((r,i)=>({g:r.g,from:r.from,to:r.to,laps:r.laps,
    stop:r.stop?{add:Math.round(r.stop.add*10)/10,full:r.stop.full}:(i===0&&past.length?{add:0,full:false,done:true}:null)})));
  // orig : le plan de départ (pour le remettre à la course suivante) ; k : la course où ce Plan B a été choisi
  const orig=p.replan&&p.replan.orig?p.replan.orig:{t:p.t,stops:p.stops,rows:p.rows||[]};
  return{t:Date.now(),stops:rows.length-1,rows,replan:{at:atLap,t:Date.now(),from:p.replan?p.replan.from||p.t:p.t,orig,k:raceKey()}}}
// identifiant de la course en cours : numéro et temps du premier tour bouclé
function raceKey(){const S=window.__S,l=S&&S.laps&&S.laps[0];return l?l.n+":"+l.ms:""}
function apply(opt,X,atLap){const plan=buildPlan(opt,X,atLap);try{localStorage.setItem("gt7-plan",JSON.stringify(plan))}catch(e){}return plan}

// gommes des relais déjà roulés avant le tour donné
function usedBefore(lap,laps){const p=readPlan();return new Set(driven(p&&p.rows||[],laps||[],lap-1).map(r=>r.g).filter(g=>KS.includes(g)))}

window.Replan={params,options,apply,buildPlan,usedBefore,readPlan,raceKey,CN:CNR};
})();
