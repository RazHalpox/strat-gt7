// Calculs de course partagés par les écrans Pilote et Complet :
// rythme réel, prévision du tour d'arrivée (course à la durée), conso à viser pour tenir jusqu'à un tour donné.
(function(){
const fin=x=>typeof x==="number"&&isFinite(x);
const num=v=>v===""||v==null?NaN:typeof v==="number"?v:parseFloat(String(v).replace(",","."));

// lecture d'une donnée enregistrée, relue seulement quand elle change (ces calculs tournent jusqu'à 60 fois par seconde)
const memo={};function stored(k,make){let v=null;try{v=localStorage.getItem(k)}catch(e){}
  const c=memo[k];if(c&&c.v===v)return c.o;let o=null;try{o=make(JSON.parse(v||"null"))}catch(e){}memo[k]={v,o};return o}
// réglages de la page Stratégie (durée, stand…)
function strat(){return stored("gt7-endu-v1",o=>{const S=o&&o.S;if(!S)return null;
    const P={mode:S.mode||"time",T:num(S.duree)*60,laps:Math.floor(num(S.laps)),tank:num(S.tank),rate:num(S.rate),
      pitMode:S.pitMode||"rate",pitFull:num(S.pitFull),pitTyre:num(S.pitTyre)};
    P.stopTime=add=>P.pitMode==="rate"?(fin(P.pitTyre)?P.pitTyre:0)+(P.rate>0?add/P.rate:0):(add>0?P.pitFull:P.pitTyre)||0;
    return P})}
// plan de course affiché (en lecture seule : ne pas modifier l'objet renvoyé)
function plan(){return stored("gt7-plan",o=>o)}

// tours représentatifs du rythme : ni tour 1, ni tour avec arrêt, ni tour de sortie des stands, ni tour raté (> 107 %)
function cleanPace(laps){
  const pits=new Set(laps.filter(l=>l.pit).map(l=>l.n));
  const c=laps.filter(l=>l.ms>0&&l.n>1&&!l.pit&&!pits.has(l.n-1));
  if(!c.length)return[];
  const ms=c.map(l=>l.ms).sort((a,b)=>a-b),med=ms[Math.floor(ms.length/2)];
  return c.filter(l=>l.ms<=med*1.07)}
// rythme actuel en secondes : moyenne des 5 derniers tours représentatifs
function pace(laps,n=5){const c=cleanPace(laps).slice(-n);return c.length?c.reduce((a,l)=>a+l.ms,0)/c.length/1000:NaN}

/* Temps de course déjà écoulé au début du tour « lap » : somme des tours bouclés. Appli ouverte en cours de route (ou réception
   coupée) : les tours qu'elle n'a pas vus sont comptés au rythme actuel, arrêts du plan compris, sinon l'arrivée prévue
   et le Plan B croiraient qu'il reste beaucoup plus de temps. Aucun tour vu en entier : le rythme vient du meilleur tour
   envoyé par le jeu (L.best_ms), en général 1 à 2 % plus rapide que la moyenne. */
function elapsed(laps,lap,L){
  const seen=new Set();let t=0;laps.forEach(l=>{if(l.n<lap){seen.add(l.n);if(l.ms>0)t+=l.ms/1000}});
  let pc=pace(laps);if(!fin(pc)&&L&&L.best_ms>0)pc=L.best_ms*1.015/1000;if(!fin(pc))return t;
  const loss=stopLoss();for(let n=1;n<lap;n++)if(!seen.has(n))t+=pc+(loss[n]||0);
  return t}
// temps perdu à chaque arrêt du plan, rangé par tour où l'on rentre
function stopLoss(){const P=strat(),p=plan(),rows=p&&p.rows||[],loss={};if(!P)return loss;
  for(let i=0;i<rows.length-1;i++){const nx=rows[i+1];if(nx.stop&&!nx.stop.done)loss[rows[i].to]=P.stopTime(nx.stop.full?nx.stop.add||0:0)}
  return loss}

// arrêt prévu à la fin du tour « lap » mais déjà fait un tour plus tôt : il n'est plus à faire
function doneEarly(rows,lap,laps){return(laps||[]).some(l=>l.n===lap-1&&l.pit)&&!rows.slice(0,-1).some(r=>r.to===lap-1)}
// arrêt prévu il y a 1 à 3 tours et toujours pas fait : son rang (−1 sinon). Il faut avoir suivi ces tours en entier,
// pour ne pas réclamer un arrêt fait pendant une coupure de réception.
function lateStop(rows,lap,laps){
  for(let i=rows.length-2;i>=0;i--){const to=rows[i].to;if(to>=lap)continue;if(lap-to>3)break;
    let seen=true;for(let n=Math.max(1,to-1);n<lap;n++){const l=(laps||[]).find(x=>x.n===n);if(!l||l.pit||!fin(l.fuel)){seen=false;break}}
    return seen?i:-1}
  return-1}

/* Prochain arrêt du plan : on rentre à la fin du dernier tour d'un relais.
   null : pas de plan · {done:true} : plus d'arrêt · sinon le relais suivant (n = son rang, last = c'est le dernier,
   late = tour où l'arrêt était prévu, s'il est en retard). */
function nextStop(lap,total,laps){const p=plan(),rows=p&&p.rows;if(!rows||!fin(lap))return null;
  const late=total>0&&lap>=total?-1:lateStop(rows,lap,laps);
  if(late>=0){const nx=rows[late+1],from=Math.min(nx.to,lap+1);
    return{inLaps:0,endLap:lap,late:rows[late].to,n:late+1,g:nx.g,stop:nx.stop,from,laps:nx.to-from+1,last:late+1===rows.length-1}}
  for(let i=0;i<rows.length-1;i++){const r=rows[i],nx=rows[i+1];
    if(total>0&&r.to>=total)break; // plan d'une course plus longue : cet arrêt tombe après l'arrivée
    if(r.to>=lap&&!(r.to===lap&&doneEarly(rows,lap,laps)))
      return{inLaps:r.to-lap,endLap:r.to,n:i+1,g:nx.g,stop:nx.stop,from:nx.from,laps:nx.laps||nx.to-nx.from+1,last:i+1===rows.length-1}}
  return{done:true}}

/* Tour d'arrivée d'une course à la durée : le premier passage sur la ligne après la fin du chrono.
   On part du temps déjà écoulé, on ajoute le rythme actuel et le temps des arrêts encore prévus.
   Renvoie {finalLap, over, under} : over = secondes entre la fin du chrono et l'arrivée (petit = un tour de plus possible
   si tu vas plus vite), under = avance sur le chrono au tour d'avant (petit = un tour de moins possible si tu ralentis). */
function predict(L,laps){
  const P=strat();if(!P||P.mode!=="time"||!(P.T>0)||L.total_laps>0||!fin(L.lap)||L.lap<1)return null;
  const pc=pace(laps);if(!fin(pc))return null;
  const loss=stopLoss(),cur=Math.max(0,(L.cur_ms||0)/1000);
  const rows=(plan()||{}).rows||[],late=lateStop(rows,L.lap,laps);
  if(late>=0)loss[L.lap]=loss[rows[late].to]||0;else if(loss[L.lap]&&doneEarly(rows,L.lap,laps))delete loss[L.lap];
  let t=elapsed(laps,L.lap,L)+cur+Math.max(0,pc-cur),n=L.lap,prev=t-pc;
  if(loss[n])t+=loss[n];
  let guard=0;while(t<P.T&&guard++<400){prev=t;n++;t+=pc;if(loss[n])t+=loss[n]}
  return{finalLap:n,over:t-P.T,under:P.T-prev,pace:pc}}

// dernier tour de la course : nombre de tours (course aux tours), sinon la prévision, sinon la fin du plan
function finishLap(L,laps){
  if(L.total_laps>0)return L.total_laps;
  const pr=predict(L,laps);if(pr)return pr.finalLap;
  const p=plan();return p&&p.rows&&p.rows.length?p.rows[p.rows.length-1].to:NaN}

/* Course terminée ?
   - course aux tours : le compteur dépasse le nombre de tours ;
   - course à la durée : la somme des tours bouclés atteint la durée de la course (réglée dans Stratégie),
     et un nouveau tour a commencé (le tour de décélération, où le jeu conduit tout seul).
   Renvoie {lap} = dernier tour de course, ou null. La course suivante repart du tour 1 : tout redémarre. */
function finished(L,laps){
  if(!L||!fin(L.lap)||L.lap<1)return null;
  if(L.total_laps>0)return L.lap>L.total_laps?{lap:L.total_laps}:null;
  const P=strat();
  if(!P||P.mode!=="time"||!(P.T>0)||!laps||!laps.length||laps[0].n>1)return null; // il faut toute la course depuis le tour 1
  let t=0;for(const l of laps){if(l.ms>0)t+=l.ms/1000;if(t>=P.T-1)return L.lap>l.n?{lap:l.n}:null}
  return null}

// conso maximale (L/tour) pour tenir lapsTo tours avec l'essence actuelle
function target(fuel,lapsTo){return fin(fuel)&&lapsTo>0?fuel/lapsTo:NaN}

/* Essence : tient-on jusqu'à l'arrêt prévu, ou jusqu'à l'arrivée ? Une seule règle pour le texte et la voix, sur Pilote et Complet.
   nx = prochain arrêt du plan ({inLaps,endLap}, {done:true} au dernier relais, null sans plan) ; rem = part du tour en cours à faire.
   enough : de quoi finir la course (plus aucune alerte) · short : ne tiendra pas · crit : ne fera pas un tour complet de plus. */
function fuelState(L,laps,cons,nx,rem){
  const left=cons>0&&fin(L.fuel)?L.fuel/cons:NaN,r=fin(rem)?rem:1,stop=!!(nx&&!nx.done),fl=finishLap(L,laps||[]);
  const toEnd=fin(fl)?fl-L.lap+r:NaN,lapsTo=stop?nx.inLaps+r:nx?toEnd:NaN,ok=fin(left);
  const enough=ok&&fin(toEnd)&&left>=toEnd-0.05,short=ok&&!enough&&fin(lapsTo)&&left<lapsTo-0.05;
  const crit=ok&&!enough&&left<r+1.05&&(!stop||short||nx.inLaps===0);
  return{left,lapsTo,enough,short,crit,toStop:stop,endLap:stop?nx.endLap:fl,tgt:target(L.fuel,lapsTo),
    miss:short?Math.ceil((lapsTo-left)*cons):0}}

window.Race={strat,plan,pace,cleanPace,elapsed,nextStop,predict,finishLap,target,finished,fuelState};
})();
