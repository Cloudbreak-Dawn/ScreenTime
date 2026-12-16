
const DATA=__DATA__;
const CFG=__CONFIG__;
const PALETTE=__PALETTE__;
const LANGS=(window.__LANGS__||[{code:"zh",name:"简体中文"}]);
let LANG="zh", I18N={};
function T(s){return (LANG!=="zh"&&I18N&&I18N[s]!==undefined)?I18N[s]:s;}
function pickInitialLang(){
  const codes=LANGS.map(x=>x.code);
  const c=String((CFG&&CFG.ui_language)||"").trim();
  if(c&&codes.includes(c)) return c;
  const nav=(navigator.languages&&navigator.languages.length)?navigator.languages:[navigator.language||""];
  for(let i=0;i<nav.length;i++){
    const low=String(nav[i]||"").toLowerCase();
    if(!low) continue;
    for(let j=0;j<codes.length;j++){
      const cj=codes[j].toLowerCase();
      if(low===cj||low.startsWith(cj+"-")) return codes[j];
    }
  }
  return "zh";
}
function savedLanguage(){
  const c=String((CFG&&CFG.ui_language)||"").trim();
  return LANGS.some(x=>x.code===c)?c:pickInitialLang();
}
async function loadLanguage(code){
  if(!code||code==="zh"||!LANGS.some(x=>x.code===code)){LANG="zh";I18N={};return;}
  try{
    const r=await fetch("/i18n/"+encodeURIComponent(code)+".json");
    if(!r.ok) throw new Error("i18n");
    I18N=await r.json();
    LANG=code;
  }catch(e){LANG="zh";I18N={};}
}
function detailNoteText(){
  const names=[...new Set((CFG.apps||[]).filter(a=>a.detail).map(a=>a.name))].sort();
  if(!names.length) return T("可在设置里给应用开启「标题明细」");
  const shown=names.slice(0,3).join(" / ")+(names.length>3?T(" 等"):"");
  return shown+T(" 可展开标题明细");
}
function applyStaticI18n(){
  document.querySelectorAll("[data-i18n]").forEach(el=>{el.textContent=T(el.getAttribute("data-i18n"));});
  document.querySelectorAll("[data-i18n-title]").forEach(el=>{el.setAttribute("title",T(el.getAttribute("data-i18n-title")));});
  document.querySelectorAll("[data-i18n-aria-label]").forEach(el=>{el.setAttribute("aria-label",T(el.getAttribute("data-i18n-aria-label")));});
  document.documentElement.lang=LANG==="zh"?"zh-CN":LANG;
  const dn=document.getElementById("detailNote");
  if(dn) dn.textContent=detailNoteText();
}
function monthLabel(n){
  if(LANG==="zh") return n+T(" 月");
  try{ return new Intl.DateTimeFormat(LANG,{month:"short"}).format(new Date(2020,Number(n)-1,1)); }
  catch(e){ return String(n); }
}
function pWrap(s){ return LANG==="zh" ? "（"+s+"）" : " ("+s+")"; }
async function switchLanguage(code){
  await loadLanguage(code);
  applyStaticI18n();
  const mask=document.getElementById("mask");
  if(mask&&mask.classList.contains("on")){
    if(document.getElementById("wlSave")) renderWhitelist(); else renderSettings();
  }
  tabs(); render();
}
const TABS=[["today","今日"],["week","本周"],["month","本月"],["year","本年"]];
let active=DATA.defaultTab||"today", mode=DATA.settings.timeline_mode||"stack", selected=null;
let wlDraft=null;

function fmt(s){s=Math.round(s||0);if(s<60)return s+T(" 秒");const m=Math.round(s/60);
  if(m<60)return m+T(" 分钟");const h=Math.floor(m/60);return h+T(" 小时")+(m%60?" "+(m%60)+T(" 分"):"");}
function esc(s){return String(s||"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}
function colorOf(name){
  let h=0;for(const ch of name)h=(h*31+ch.charCodeAt(0))>>>0;
  return PALETTE[h%PALETTE.length];
}
function grad(c){return "linear-gradient(90deg,"+c+", "+c+"B3)";}

function selectTab(k){
  if(k===active)return;
  // 在「某天/某月」视图里点「今日」，回到今天而不是继续显示那个日期
  const qp=new URLSearchParams(location.search);
  if(k==="today"&&(qp.get("date")||qp.get("month")||qp.get("app"))){location.href="/";return;}
  active=k;selected=null;tabs();render();
  const on=document.querySelector('#tabs .tab.on'); if(on)on.focus();
}
function tabs(){
  const t=document.getElementById("tabs");
  t.innerHTML=TABS.map(([k,l])=>'<button type="button" class="tab'+(k===active?' on':'')+'" role="tab" aria-selected="'+(k===active?'true':'false')+'" data-k="'+k+'">'+T(l)+'</button>').join("");
  t.querySelectorAll(".tab").forEach(e=>{
    e.onclick=()=>selectTab(e.dataset.k);
    e.onkeydown=(ev)=>{
      const ks=[...t.querySelectorAll(".tab")].map(x=>x.dataset.k);
      let i=ks.indexOf(e.dataset.k);
      if(ev.key==="ArrowRight"){i=(i+1)%ks.length;}
      else if(ev.key==="ArrowLeft"){i=(i-1+ks.length)%ks.length;}
      else if(ev.key==="Home"){i=0;}
      else if(ev.key==="End"){i=ks.length-1;}
      else return;
      ev.preventDefault();
      selectTab(ks[i]);
    };
  });
  dayNav();
}
function shiftDay(s,delta){
  const [y,m,d]=String(s).split("-").map(Number);
  const t=new Date(y,m-1,d+delta);
  return t.getFullYear()+"-"+String(t.getMonth()+1).padStart(2,"0")+"-"+String(t.getDate()).padStart(2,"0");
}
function dayNav(){
  const nav=document.getElementById("dayNav");
  if(!nav)return;
  const today=(DATA.generated||"").slice(0,10);
  const shown=(DATA.periods.today||{}).label||today;
  if(active!=="today"||!today){nav.innerHTML="";nav.style.display="none";return;}
  nav.style.display="flex";
  const prev=shiftDay(shown,-1), next=shiftDay(shown,1);
  const href=d=>(d===today?"/":"/?date="+d);
  let h='<a href="'+href(prev)+T('" title="前一天 ')+prev+T('" aria-label="前一天 ')+prev+'">‹</a>';
  if(shown<today){
    h+='<a href="'+href(next)+T('" title="后一天 ')+next+T('" aria-label="后一天 ')+next+'">›</a>';
    h+=T('<a class="today" href="/" title="回到今天" aria-label="回到今天">今日</a>');
  }
  nav.innerHTML=h;
}
function cards(p){
  const d=DATA.periods;
  const cur=DATA.current;
  let c="";
  if(active==="today"){
    c+=T('<div class="card"><div class="k">今日使用</div><div class="v grad">')+fmt(p.total)+'</div><div class="s">'+p.label+'</div></div>'+
       T('<div class="card"><div class="k">应用数</div><div class="v">')+p.apps.length+T('</div><div class="s">有前台使用的应用</div></div>')+
       T('<div class="card"><div class="k">当前</div><div class="v" style="font-size:18px">')+esc(cur.app||"—")+'</div><div class="s">'+esc(cur.title||"")+' '+esc(cur.at||"")+'</div></div>'+
       T('<div class="card"><div class="k">本周合计</div><div class="v">')+fmt(d.week.total)+'</div><div class="s">'+esc(d.week.label)+'</div></div>';
  }else{
    const diff=(p.prev_total!==undefined&&p.prev_total>0)?((p.total-p.prev_total)/p.prev_total*100):null;
    c+='<div class="card"><div class="k">'+esc(p.label)+T(' 合计</div><div class="v grad">')+fmt(p.total)+'</div><div class="s">'+esc(p.label)+'</div></div>'+
       T('<div class="card"><div class="k">应用数</div><div class="v">')+p.apps.length+T('</div><div class="s">有前台使用的应用</div></div>');
    if(diff!==null)c+=T('<div class="card"><div class="k">环比上周</div><div class="v" style="color:')+(diff>=0?'var(--warn)':'#5AD8A6')+'">'+(diff>=0?'+':'')+diff.toFixed(1)+T('%</div><div class="s">上周 ')+fmt(p.prev_total)+'</div></div>';
    else c+=T('<div class="card"><div class="k">日均</div><div class="v">')+fmt(p.total/(active==="year"?365:30))+T('</div><div class="s">按周期估算</div></div>');
    c+=T('<div class="card"><div class="k">当前</div><div class="v" style="font-size:18px">')+esc(cur.app||"—")+'</div><div class="s">'+esc(cur.at||"")+'</div></div>';
  }
  return c;
}
function appList(apps){
  if(!apps.length)return T('<div class="empty">这个周期还没有数据</div>');
  const max=apps[0].sec||1;
  return apps.map(a=>{
    const c=colorOf(a.name), pct=Math.max(1.5,a.sec/max*100);
    const sel=selected===a.name?" sel":"";
    const dimRow=(selected&&selected!==a.name)?' style="opacity:.45"':'';
    let h='<div class="row'+sel+'"'+dimRow+' data-app="'+esc(a.name)+'">'+
      '<button type="button" class="nm" aria-expanded="'+(selected===a.name?'true':'false')+'">'+esc(a.name)+'<span class="tag">'+esc(a.cat||T("应用"))+'</span></button>'+
      '<span class="track"><span class="fill" style="width:'+pct+'%;background:'+c+'"></span></span>'+
      '<span class="val">'+fmt(a.sec)+'</span></div>';
    if(selected===a.name&&a.titles&&a.titles.length){
      h+='<div class="sub-list">'+a.titles.map(t=>
        '<button type="button" class="sub-item" data-open-title="'+esc(a.name)+'||'+esc(t[0]||"")+'" style="cursor:pointer">'+
        '<span>'+esc(t[0]||T("(未识别)"))+'</span><span>'+fmt(t[1])+'</span></button>').join("")+'</div>';
    }
    return h;
  }).join("");
}
function groupStats(p){
  const list=p&&p.groups;
  if(!list||!list.length) return "";
  const total=list.reduce((s,x)=>s+(x.sec||0),0)||1;
  const max=Math.max.apply(null,list.map(x=>x.sec||1).concat([1]));
  let lbl={today:T("今日"),week:T("本周"),month:T("本月"),year:T("本年")}[active]||"";
  const gen=DATA.generated||"";
  if(active==="today"&&p.label&&p.label!==gen.slice(0,10)) lbl=p.label;   // 查看某一天
  if(active==="month"&&p.label&&p.label!==gen.slice(0,7)) lbl=p.label;   // 查看某一月
  return '<div style="margin-top:16px;padding-top:12px;border-top:1px solid rgba(120,180,255,.12)">'+
    '<div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:9px">'+
      T('<div style="font-size:12px;color:#8FA3B8;font-weight:600;letter-spacing:.3px">分组统计 · ')+lbl+'</div>'+
      T('<div style="font-size:10.5px;color:#6E8397">合计 ')+fmt(total)+'</div>'+
    '</div>'+
    list.slice(0,8).map((g,i)=>{
      const w=Math.max(3,(g.sec||0)/max*100);
      const c=PALETTE[i%PALETTE.length];
      return '<div style="display:flex;align-items:center;gap:8px;margin:5px 0">'+
        '<div style="width:76px;font-size:11.5px;color:#A9C0D4;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="'+esc(g.name)+'">'+esc(g.name)+'</div>'+
        '<div style="flex:1;height:6px;border-radius:3px;background:rgba(120,180,255,.08);overflow:hidden">'+
          '<div style="width:'+w+'%;height:100%;border-radius:3px;background:'+c+'"></div></div>'+
        '<div style="width:74px;text-align:right;font-size:11px;color:#9FB3C8">'+fmt(g.sec||0)+'</div>'+
        '<div style="width:32px;text-align:right;font-size:10.5px;color:#6E8397">'+Math.round((g.sec||0)/total*100)+'%</div>'+
      '</div>';
    }).join("")+'</div>';
}
function timeline(p){
  const hours=p.hours||[];
  const max=Math.max(1,...hours.map(segs=>segs.reduce((s,x)=>s+x[1],0)));
  let html='<div class="timeline">';
  for(let h=0;h<24;h++){
    const segs=(hours[h]||[]);
    let inner="";
    let lbl="";
    if(mode==="hl"&&selected){
      const hit=segs.find(x=>x[0]===selected);
      if(hit&&hit[1]>=30){ lbl='<div class="hl-lbl">'+Math.round(hit[1]/60)+'m</div>'; }
    } else if(mode==="stack"){
      const tot=segs.reduce((x,y)=>x+y[1],0);
      if(tot>=60){ lbl='<div class="hl-lbl">'+Math.round(tot/60)+'m</div>'; }
    }
    segs.forEach(([app,sec],si)=>{
      const hh=Math.max(3,sec/max*195), c=colorOf(app);
      const dim=(mode==="hl"&&selected&&selected!==app)?" dim":"";
      const lit=(mode==="hl"&&selected===app)?" hl":((mode==="hl"&&selected)?dim:"");
      const radius=(si===0)?"6px 6px 0 0":"0";
      inner+='<div class="seg'+lit+'" style="height:'+hh.toFixed(1)+'px;border-radius:'+radius+';background:'+c+'" title="'+esc(app)+' '+fmt(sec)+'"></div>';
    });
    html+='<div class="col" data-h="'+h+'">'+lbl+inner+'</div>';
  }
  html+='</div><div class="hours">';
  for(let h=0;h<24;h++)html+='<span>'+(h%2===0?h:"")+'</span>';
  html+='</div>';
  const used={};
  hours.forEach(segs=>segs.forEach(([a,s])=>used[a]=(used[a]||0)+s));
  const top=Object.entries(used).sort((a,b)=>b[1]-a[1]).slice(0,6);
  html+=T('<div class="cap">横轴：<b>0–23 点</b>　纵轴：<b>该小时的使用时长</b>　·　每根柱子代表一个小时</div>');
  html+='<div class="legend">'+top.map(([a,s])=>'<span><i style="background:'+colorOf(a)+'"></i>'+esc(a)+'</span>').join("")+'</div>';
  return html;
}
function sessionsPanel(p){
  if(active!=="today"||!selected)return "";
  const list=(p.sessions||[]).filter(x=>x.app===selected);
  if(!list.length)return "";
  return '<div class="panel" style="margin-top:16px"><h2>'+esc(selected)+T(' 的会话（今天）</h2>')+
    list.map(x=>'<div class="sub-item"><span>'+esc(x.start)+' – '+esc(x.end)+(x.title?' · '+esc(x.title):'')+'</span><span>'+fmt(x.sec)+'</span></div>').join("")+
    '</div>';
}
function cols(labels,values,color,height,opts){
  opts=opts||{};
  const W=opts.w||1000,H=height||230,pad=30,bw=W/Math.max(labels.length,1);
  const max=Math.max.apply(null,values.concat([1]));
  const useMin=max<7200;
  const tick=function(v){return useMin?(Math.round(v/60)+T(" 分")):((v/3600).toFixed(1)+" h");};
  let s='<svg viewBox="0 0 '+W+' '+H+'"><defs><linearGradient id="g1" x1="0" y1="0" x2="0" y2="1">'+
    '<stop offset="0%" stop-color="'+color+'" stop-opacity=".95"/><stop offset="100%" stop-color="'+color+'" stop-opacity=".28"/>'+
    '</linearGradient></defs>';
  for(let i=0;i<=4;i++){const y=pad+(H-pad*2)*(i/4);
    s+='<line x1="'+pad+'" y1="'+y+'" x2="'+(W-6)+'" y2="'+y+'" stroke="rgba(120,180,255,.10)"/>';
    s+='<text class="axis" x="2" y="'+(y+3)+'">'+tick(max*(4-i)/4)+'</text>';}
  values.forEach((v,i)=>{const h2=(v/max)*(H-pad*2),x=pad+i*bw+bw*0.16,y=H-pad-h2;
    const dt=(opts.dates&&opts.dates[i])?String(opts.dates[i]):"";
    s+='<rect x="'+x+'" y="'+y+'" width="'+(bw*0.68)+'" height="'+Math.max(h2,0)+'" rx="5" fill="url(#g1)">'+
       '<title>'+(labels[i]!==undefined?esc(String(labels[i])):"")+'：'+fmt(v)+'</title></rect>';
    if(labels[i]!==undefined&&(labels.length<=12||i%3===0))
      s+='<text class="axis" x="'+(x+bw*0.34)+'" y="'+(H-pad+14)+'" text-anchor="middle">'+esc(labels[i])+'</text>';
    if(dt)
      s+='<rect data-d="'+esc(dt)+'" x="'+(pad+i*bw)+'" y="'+pad+'" width="'+bw+'" height="'+(H-pad*2)+'" fill="rgba(0,0,0,0)" style="cursor:pointer">'+
         '<title>'+esc(labels[i])+'：'+fmt(v)+T('　点击查看当天明细</title></rect>');});
  s+='</svg>';
  const _clk=(opts.dates&&opts.dates.some(x=>x))?T('　·　<b>点柱看当天明细</b>'):'';
  s+='<div class="cap">'+(opts.short
     ? T('悬停看数值')+_clk
     : T('横轴：<b>')+esc(opts.xLabel||T("日期"))+T('</b>　纵轴：<b>使用时长（')+(useMin?T("分钟"):T("小时"))+T('）</b>　·　鼠标悬停可看数值')+_clk)+'</div>';
  return s;
}
function heat(series,y,m){
  const first=new Date(y,m-1,1),days=new Date(y,m,0).getDate(),pad0=(first.getDay()+6)%7;
  const map={};series.forEach(([d,v])=>map[d]=v);
  const max=Math.max.apply(null,Object.values(map).concat([1]));
  const nm=[T("一"),T("二"),T("三"),T("四"),T("五"),T("六"),T("日")];
  let h='<div class="heat">'+nm.map(x=>'<div class="axis" style="text-align:center">'+x+'</div>').join("");
  for(let i=0;i<pad0;i++)h+='<div></div>';
  for(let d=1;d<=days;d++){const v=map[d]||0,a=v/max;
    h+='<button type="button" class="d" data-d="'+d+'" title="'+d+T('日 ')+fmt(v)+'" aria-label="'+d+T('日 ')+fmt(v)+'"'+
      (v?' style="background:linear-gradient(160deg, rgba(110,139,255,'+(0.18+a*0.72)+'), rgba(199,125,255,'+(0.10+a*0.55)+'));color:#E6EEFF;font-weight:600"':'')+'>'+d+'</button>';}
  return h+'</div>';
}
function renderFocus(){
  const f=DATA.focus;
  if(!document.getElementById("_bk")){
    const _h=document.createElement("a");
    _h.id="_bk"; _h.textContent=T("← 返回当前"); _h.href="/";
    _h.style.cssText="color:#9FB3C8;font-size:12px;text-decoration:none;padding:0 8px;align-self:center";
    document.querySelector("header .hbtns").prepend(_h);
  }
  document.getElementById("tabrow").style.display="none";
  document.getElementById("appsTitle").textContent=T("会话记录（最近 40 条）");
  document.getElementById("cards").innerHTML=
    '<div class="card"><div class="k">'+esc(f.app)+T(' · 合计</div><div class="v grad">')+fmt(f.total)+'</div><div class="s">'+esc(f.title||T("(未识别)"))+'</div></div>'+
    T('<div class="card"><div class="k">统计范围</div><div class="v" style="font-size:20px">')+esc(f.label)+'</div><div class="s">'+(f.range==="year"?T("按月"):f.range==="week"?T("本周"):T("本月"))+'</div></div>'+
    T('<div class="card"><div class="k">会话数</div><div class="v">')+f.sessions.length+T('</div><div class="s">最近记录（仅 7 天内）</div></div>');
  const base='/?app='+encodeURIComponent(f.app)+'&title='+encodeURIComponent(f.title||"")+'&range=';
  const rngs=[["week",T("本周")],["month",T("本月")],["year",T("本年")]];
  document.getElementById("cards").innerHTML+=T('<div class="card"><div class="k">统计范围</div><div class="s" style="font-size:13px;line-height:2">')+
    rngs.map(function(r){ return '<a href="'+base+r[0]+'" style="color:'+(r[0]===f.range?'#C9A5FF':'#9FB3C8')+';text-decoration:none;margin-right:14px;font-weight:'+(r[0]===f.range?'700':'400')+'">'+r[1]+'</a>'; }).join("")+
    '</div></div>';
  const rows=(f.sessions||[]).map(x=>'<div class="sub-item"><span>'+esc(x.start)+' → '+esc(x.end)+'</span><span>'+fmt(x.sec)+'</span></div>').join("");
  document.getElementById("apps").innerHTML=rows||T('<div class="empty">没有近期会话（可能已被压缩）</div>');
  const _max=Math.max.apply(null,f.series.concat([1]));
  const _mi=f.series.indexOf(_max);
  const _pl=(f.labels[_mi]||"");
  let _peak="—";
  if(f.series[_mi]){
    const _v=fmt(f.series[_mi]);
    if(f.range==="year") _peak=f.label+T(" 年 ")+monthLabel(_pl)+pWrap(_v);
    else if(f.range==="month") _peak=f.label+"-"+String(_pl).padStart(2,"0")+pWrap(_v);
    else _peak=_pl+pWrap(_v);
  }
  const _lab=(f.range==="year")?f.labels.map(x=>monthLabel(x)):f.labels;
  document.getElementById("chart").innerHTML=
    T('<div class="cap" style="margin:0 0 8px">统计范围：<b>')+esc(f.label)+T('</b>　合计：<b>')+fmt(f.total)+
    T('</b>　最高：<b>')+esc(_peak)+'</b></div>'+
    cols(_lab,f.series,"#A66BFF",240,{xLabel:(f.range==="year"?T("月份"):T("日期（日）"))});
  const ct=document.getElementById("chartTitle");
  if(ct)ct.textContent=esc(f.app)+" · "+esc(f.title||"")+T(" 趋势");
  document.getElementById("mode").style.display="none";
  document.getElementById("legend").innerHTML="";
}
function render(){
  if(DATA.focus){ renderFocus(); return; }
  const p=DATA.periods[active];
  document.getElementById("cards").innerHTML=cards(p);
  document.getElementById("apps").innerHTML=appList(p.apps)+groupStats(p);
  document.getElementById("apps").querySelectorAll(".row").forEach(r=>{
    r.querySelector(".nm").onclick=()=>{selected=(selected===r.dataset.app)?null:r.dataset.app;render();};
  });
  document.getElementById("apps").querySelectorAll("[data-open-title]").forEach(el=>{
    el.onclick=(e)=>{ e.stopPropagation();
      const [ap,tt]=(el.dataset.openTitle||"").split("||");
      location.href='/?app='+encodeURIComponent(ap)+'&title='+encodeURIComponent(tt)+'&range='+(active==="today"?"month":active);
    };
  });
  let ch="", ch3="";
  if(active==="today"||active==="week"){
    ch=(active==="today")?timeline(p):cols(p.labels,p.series,"#6E8BFF",230,{xLabel:T("日期（月-日）"),dates:p.dates});
  }else if(active==="month"){
    const [y,m]=p.label.split("-").map(Number);
    ch=heat(p.series,y,m)+T('<div class="cap">颜色越深表示当天用得越久 · 点日期可看当天明细</div>');
    ch3=cols(p.series.map(s=>String(s[0])), p.series.map(s=>s[1]), "#6E8BFF", 300,
             {xLabel:T("日期"), w:420, short:true, dates:p.series.map(s=>p.label+"-"+String(s[0]).padStart(2,"0"))});
  }else{
    ch=cols(p.series.map(s=>monthLabel(s[0])),p.series.map(s=>s[1]),"#6E8BFF",240,{xLabel:T("月份")});
  }
  const _titles={today:T("24 小时时间轴"),week:T("每天使用时长（点柱看当天）"),month:T("日历（点日期看当天）"),year:T("月度分布（点柱看当月）")};
  const _ct=document.getElementById("chartTitle");
  if(_ct){
    let _t=_titles[active]||"";
    if(active==="today"&&selected&&mode==="hl"){
      const _a=(p.apps||[]).find(x=>x.name===selected);
      if(_a)_t=selected+T(" · 今日 ")+fmt(_a.sec);
    }
    _ct.textContent=_t;
  }
  document.getElementById("chart").innerHTML=ch;
  // 本月视图第三栏：当月每日柱状图
  const _isMonth=(active==="month");
  document.getElementById("mainGrid").classList.toggle("grid3",_isMonth);
  document.getElementById("panel3").style.display=_isMonth?"":"none";
  const _c3=document.getElementById("chart3");
  _c3.innerHTML=ch3;
  if(_isMonth){
    _c3.querySelectorAll("[data-d]").forEach(el=>{
      el.onclick=()=>{location.href='/?date='+el.dataset.d;};
    });
  }
  if(active==="month"){
    const parts=(p.label||"").split("-").map(Number);
    document.querySelectorAll('#chart [data-d]').forEach(el=>{
      el.onclick=()=>{location.href='/?date='+parts[0]+'-'+String(parts[1]).padStart(2,'0')+'-'+String(el.dataset.d).padStart(2,'0');};
    });
  }
  if(active==="week"){
    document.querySelectorAll('#chart [data-d]').forEach(el=>{
      el.onclick=()=>{location.href='/?date='+el.dataset.d;};
    });
  }
  if(active==="year"){
    const rects=[...document.querySelectorAll('#chart svg rect')];
    rects.forEach((r,i)=>{ if(i<12){ r.style.cursor='pointer';
      r.onclick=()=>{location.href='/?month='+p.label+'-'+String(i+1).padStart(2,'0');}; }});
  }
  document.getElementById("mode").style.display=(active==="today")?"inline-flex":"none";
  document.getElementById("mode").querySelectorAll("button").forEach(b=>{
    b.classList.toggle("on",b.dataset.m===mode);
    b.setAttribute("aria-pressed", String(b.dataset.m===mode));
    b.onclick=()=>{mode=b.dataset.m;DATA.settings.timeline_mode=mode;render();};
  });
  const sp=sessionsPanel(p);
  const grid=document.querySelector(".grid");
  let extra=document.getElementById("sess");
  if(!extra){extra=document.createElement("div");extra.id="sess";grid.parentNode.appendChild(extra);}
  extra.innerHTML=sp;
}

/* ---------------- 设置 ---------------- */
let _lastFocus=null;
function openSettings(){
  _lastFocus=document.activeElement;
  wlDraft=JSON.parse(JSON.stringify(CFG));
  AUTO_GROUPS=new Set();
  document.getElementById("mask").classList.add("on");
  renderSettings();
}
function closeSettings(){document.getElementById("mask").classList.remove("on");
  if(_lastFocus&&_lastFocus.focus)_lastFocus.focus();
  if(LANG!==savedLanguage()){ switchLanguage(savedLanguage()); }}
function renderSettings(){
  const s=DATA.settings;
  const body=document.getElementById("settingsBody");
  body.innerHTML=
   T('<div class="sec"><h4>界面</h4>')+
    T('<div class="fld"><div><div class="lb">界面语言</div><div class="hint">切换后立即生效；点保存后下次打开仍用该语言</div></div>')+
     T('<select id="setLang" aria-label="界面语言">')+LANGS.map(l=>'<option value="'+esc(l.code)+'"'+(l.code===LANG?" selected":"")+'>'+esc(l.name)+'</option>').join("")+'</select></div></div>'+
   T('<div class="sec"><h4>记录</h4>')+
    T('<div class="fld"><div><div class="lb">采样间隔</div><div class="hint">越小越准，开销越大</div></div>')+
     T('<select id="setPoll" aria-label="采样间隔">')+[1,2,3,5].map(v=>'<option value="'+v+'"'+(v==s.poll?" selected":"")+'>'+v+T(' 秒</option>')).join("")+'</select></div>'+
    T('<div class="fld"><div><div class="lb">空闲判定</div><div class="hint">超过该时长无操作则暂停计时</div></div>')+
     T('<select id="setIdle" aria-label="空闲判定">')+[60,120,180,300].map(v=>'<option value="'+v+'"'+(v==s.idle?" selected":"")+'>'+(v/60)+T(' 分钟</option>')).join("")+'</select></div>'+
    T('<div class="fld"><div><div class="lb">保存间隔</div><div class="hint">写盘频率，30 秒足够</div></div>')+
     T('<select id="setCp" aria-label="保存间隔">')+[15,30,60,120].map(v=>'<option value="'+v+'"'+(v==s.checkpoint?" selected":"")+'>'+v+T(' 秒</option>')).join("")+'</select></div>'+
    T('<div class="fld"><div><div class="lb">记录窗口标题</div><div class="hint">用于微信对话框 / DSH 项目明细</div></div>')+
     T('<select id="setTitle" aria-label="记录窗口标题"><option value="1"')+(s.record_title?" selected":"")+T('>开启</option><option value="0"')+(!s.record_title?" selected":"")+T('>关闭</option></select></div>')+
    T('<div class="fld"><div><div class="lb">全屏豁免</div><div class="hint">全屏时即使长时间不动鼠标也继续计时（游戏/视频）</div></div>')+
     T('<select id="setFs" aria-label="全屏豁免"><option value="1"')+(s.fullscreen_exempt?" selected":"")+T('>开启</option><option value="0"')+(!s.fullscreen_exempt?" selected":"")+T('>关闭</option></select></div>')+
    T('<div class="fld"><div><div class="lb">空闲豁免上限</div><div class="hint">开了「空闲豁免」的视频 / 音乐软件，无操作超过该时长后暂停；可填小数（0.1 / 0.5 / 1 等）</div></div>')+
     '<div style="display:flex;align-items:center;gap:6px"><input id="setExemptH" type="number" min="0.1" max="24" step="0.1" value="'+(s.idle_exempt_hours||2)+T('" aria-label="空闲豁免上限（小时）" style="width:86px"><span style="font-size:12px;color:var(--dim)">小时</span></div></div>')+
   '</div>'+
   T('<div class="sec"><h4>白名单</h4><button type="button" class="nav" id="openWl" aria-label="选择要记录的应用"><span>选择要记录的应用</span><span class="arr" aria-hidden="true">›</span></button>')+
    T('<div class="hint">默认记录游戏/社交/办公/浏览器/影音/工具；点击进入可逐项勾选</div></div>')+
   T('<div class="sec"><h4>压缩</h4>')+
    T('<div class="fld"><div><div class="lb">压缩方案</div><div class="hint">A 最小 · B 加标题 · C 加时段 · D 全部</div></div>')+
     T('<select id="setComp" aria-label="压缩方案">')+["A","B","C","D"].map(v=>'<option value="'+v+'"'+(v==s.compression?" selected":"")+'>'+v+'</option>').join("")+'</select></div>'+
    T('<div class="fld"><div><div class="lb">方案说明</div><div class="hint">各方案保留什么、占用多大、举例</div></div>')+
     T('<button class="btn ghost" id="openComp" style="padding:5px 12px;font-size:12px">查看说明</button></div>')+
    T('<div class="fld"><div><div class="lb">详细保留</div><div class="hint">超过该天数自动压缩</div></div>')+
     T('<select id="setRetain" aria-label="详细保留天数">')+[3,7,14,30].map(v=>'<option value="'+v+'"'+(v==s.retain_days?" selected":"")+'>'+v+T(' 天</option>')).join("")+'</select></div></div>'+
   T('<div class="sec"><h4>示例数据</h4>')+
    T('<div class="fld"><div><div class="lb">示例数据预览</div><div class="hint">')+
    (DATA.sample?T('当前显示示例数据，真实数据已临时隐藏'):T('生成一套预设数据，用来预览看板效果'))+'</div></div>'+
    '<button class="btn '+(DATA.sample?'danger':'ghost')+'" id="demoBtn">'+(DATA.sample?T('清除示例数据'):T('生成示例数据'))+'</button></div></div>'+
   T('<div class="sec"><h4>清除数据</h4>')+
    T('<div class="fld"><div><div class="lb">删除范围</div><div class="hint">只删汇总，详细由压缩自动处理</div></div>')+
     T('<select id="setClear" aria-label="删除范围"><option value="">选择范围</option><option value="6m">6 个月前</option><option value="1y">1 年前</option><option value="2y">2 年前</option><option value="3y">3 年前</option><option value="all">清除全部数据</option></select></div>')+
    T('<div class="fld"><div></div><button class="btn danger" id="doClear">执行</button></div></div>')+
   '<div class="sec foot">'+
    T('<button class="btn ghost" id="cancel">取消</button><button class="btn" id="save">保存</button></div>');

  document.getElementById("cancel").onclick=closeSettings;
  document.getElementById("openWl").onclick=()=>{WL_TAB="added";SCAN=null;ALLP=null;UNMATCHED=null;RENAMES={};loadWhitelist(false);};
  const _oc=document.getElementById("openComp");
  if(_oc)_oc.onclick=openCompInfo;
  document.getElementById("save").onclick=saveSettings;
  document.getElementById("doClear").onclick=doClear;
  const _db=document.getElementById("demoBtn");
  if(_db)_db.onclick=async()=>{
    const r=await fetch("/api/demo",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});
    if(r.ok){closeSettings();setTimeout(()=>location.reload(),200);}else alert(T("操作失败"));
  };
  const _sl=document.getElementById("setLang");
  if(_sl)_sl.onchange=async()=>{ await switchLanguage(_sl.value); };
}
let SCAN=null, ALLP=null, UNMATCHED=null, RENAMES={}, WL_TAB="added", AUTO_GROUPS=new Set();
async function ensureScan(force){
  if(!SCAN||force){
    try{ SCAN=await (await fetch("/api/scan"+(force?"?force=1":""))).json(); }
    catch(e){ SCAN={detected:{},installed_count:0,total:0,scanned_at:T("扫描失败")}; }
  }
}
async function ensureAll(force){
  if(!ALLP||force){
    try{ ALLP=await (await fetch("/api/all"+(force?"?force=1":""))).json(); }
    catch(e){ ALLP={programs:[],count:0,scanned_at:T("扫描失败")}; }
  }
}
async function ensureUnmatched(force){
  if(!UNMATCHED||force){
    try{ UNMATCHED=await (await fetch("/api/unmatched"+(force?"?t="+Date.now():""))).json(); }
    catch(e){ UNMATCHED={items:[],count:0}; }
  }
}
function isCustomApp(a){ return a.custom===true || a.detail===false; }
function unmatchedVisible(){
  const list=(UNMATCHED&&UNMATCHED.items)||[];
  const en=((wlDraft&&wlDraft.apps)||[]).filter(a=>a.enabled!==false);
  return list.filter(x=>{
    const low=((x.path||"")+" "+(x.exe||"")).toLowerCase();
    return !en.some(a=>(a.match||[]).some(m=>m&&low.includes(String(m).toLowerCase())));
  });
}
function addToWhitelistFromUnmatched(it){
  const key=String(it.exe||it.path||"").toLowerCase();
  const name=String(it.exe||"").replace(/\.exe$/i,"") || T("自定义程序");
  let cus=wlDraft.apps.find(a=>a.name===name);
  if(cus){
    cus.enabled=true;
    cus.cat="";            // 重新加入不保留上次的分组记忆 → 回「未分组」
    cus.custom=true;
    cus.match=cus.match||[];
    if(key&&!cus.match.includes(key)) cus.match.push(key);
  } else {
    wlDraft.apps.push({name:name, cat:"", enabled:true, detail:false, custom:true, match:[key]});
  }
}
/* ---------- 右键菜单 ---------- */
let _ctx=null;
function closeCtx(){ if(_ctx){ _ctx.remove(); _ctx=null; } }
function showCtx(ev, items){
  closeCtx();
  const d=document.createElement("div");
  d.style.cssText="position:fixed;z-index:9999;min-width:140px;padding:5px;border-radius:10px;"+
    "background:linear-gradient(160deg,#16232f,#0d151d);border:1px solid rgba(120,180,255,.22);"+
    "box-shadow:0 16px 40px -18px rgba(0,0,0,.9);font-size:12.5px;color:#D6E4F3";
  d.innerHTML=items.map((it,i)=>'<div data-ci="'+i+'" style="padding:6px 10px;border-radius:7px;cursor:pointer'+
    (it.danger?';color:#FF9AA2':'')+'">'+esc(it.label)+'</div>').join("");
  document.body.appendChild(d);
  const r=d.getBoundingClientRect();
  d.style.left=Math.min(ev.clientX, window.innerWidth-r.width-8)+"px";
  d.style.top=Math.min(ev.clientY, window.innerHeight-r.height-8)+"px";
  d.querySelectorAll("[data-ci]").forEach(el=>{
    el.onmouseenter=()=>el.style.background="rgba(120,180,255,.14)";
    el.onmouseleave=()=>el.style.background="transparent";
    el.onclick=(e)=>{ e.stopPropagation(); const it=items[+el.dataset.ci]; closeCtx(); if(it&&it.fn) it.fn(); };
  });
  _ctx=d;
}
document.addEventListener("click", closeCtx);
document.addEventListener("keydown", e=>{
  if(e.key!=="Escape") return;
  closeCtx();
  const cm=document.getElementById("compMask");
  if(cm&&cm.classList.contains("on")){cm.classList.remove("on");return;}
  const mk=document.getElementById("mask");
  if(mk&&mk.classList.contains("on")) closeSettings();
});
function renameApp(oldName){
  const app=wlDraft.apps.find(a=>a.name===oldName);
  if(!app) return;
  const nn=prompt(T("重命名「")+oldName+T("」\n\n只改显示名，匹配规则不变。\n保存时会把历史记录里的旧名字一起改过来。"), oldName);
  if(nn===null) return;
  const t=nn.trim();
  if(!t||t===oldName) return;
  if(wlDraft.apps.some(a=>a.name===t)){ alert(T("已经有同名应用「")+t+T("」了")); return; }
  app.name=t;
  let from=oldName;
  for(const k in RENAMES){ if(RENAMES[k]===oldName){ from=k; delete RENAMES[k]; break; } }
  RENAMES[from]=t;
  renderWhitelist();
}
function renameGroup(oldName){
  const nn=prompt(T("重命名分组「")+oldName+T("」\n\n组内软件会一起归到新分组名。"), oldName);
  if(nn===null) return;
  const t=nn.trim();
  if(!t||t===oldName) return;
  if((wlDraft.groups||[]).includes(t)){ alert(T("分组「")+t+T("」已存在")); return; }
  wlDraft.groups=(wlDraft.groups||[]).map(g=>g===oldName?t:g);
  (wlDraft.apps||[]).forEach(a=>{ if((a.cat||"")===oldName) a.cat=t; });
  renderWhitelist();
}
function draftGroupSec(cat){
  // 按「草稿里的分组映射 + 今日应用时长」估算，改完分组立刻能看到数字变化
  const apps=(DATA.periods&&DATA.periods.today&&DATA.periods.today.apps)||[];
  let sum=0;
  apps.forEach(x=>{
    const a=(wlDraft.apps||[]).find(z=>z.name===x.name);
    if(((a&&a.cat)||"")===cat) sum+=(x.sec||0);
  });
  return sum;
}
function setAppEnabled(name,on){
  const app=wlDraft.apps.find(a=>a.name===name);
  if(app){
    app.enabled=on;
    if(!on && isCustomApp(app)) app.cat="";   // 取消勾选后不保留分组记忆
    renderWhitelist();
  }
}
/* ---------- 分组 ---------- */
function ensureGroups(){
  if(!Array.isArray(wlDraft.groups)) wlDraft.groups=[];
  const cats=[...new Set((wlDraft.apps||[]).map(a=>a.cat||"").filter(Boolean))];
  cats.forEach(c=>{ if(!wlDraft.groups.includes(c)){ wlDraft.groups.push(c); AUTO_GROUPS.add(c); } });
  wlDraft.groups=wlDraft.groups.filter(g=>typeof g==="string"&&g.trim());
  // 自动补出来的空分组（例如新加的自定义软件被拖走后留下的「自定义」）不保存
  wlDraft.groups=wlDraft.groups.filter(g=>!AUTO_GROUPS.has(g)||(wlDraft.apps||[]).some(a=>(a.cat||"")===g));
}
function addGroup(){
  const n=prompt(T("新建分组名称（例如：工作、娱乐、学习）"),"");
  if(n===null) return;
  const t=n.trim();
  if(!t) return;
  if(wlDraft.groups.includes(t)){ alert(T("分组「")+t+T("」已存在")); return; }
  wlDraft.groups.push(t);
  renderWhitelist();
}
function deleteGroup(name){
  if(!confirm(T("删除分组「")+name+T("」？\n里面的软件会移到「未分组」，不会被删掉。"))) return;
  (wlDraft.apps||[]).forEach(a=>{ if((a.cat||"")===name) a.cat=""; });
  wlDraft.groups=(wlDraft.groups||[]).filter(g=>g!==name);
  renderWhitelist();
}
function moveToGroup(appName,group){
  const app=wlDraft.apps.find(a=>a.name===appName);
  if(!app) return;
  app.cat=group||"";
  renderWhitelist();
}
function bindGroupDnD(body){
  body.querySelectorAll("[data-drag]").forEach(el=>{
    el.setAttribute("draggable","true");
    el.ondragstart=(e)=>{
      e.dataTransfer.setData("text/plain", el.dataset.drag);
      e.dataTransfer.effectAllowed="move";
      el.style.opacity=".45";
    };
    el.ondragend=()=>{ el.style.opacity=""; };
  });
  body.querySelectorAll("[data-group]").forEach(zone=>{
    zone.ondragover=(e)=>{
      e.preventDefault();
      e.dataTransfer.dropEffect="move";
      zone.style.background="rgba(120,180,255,.10)";
    };
    zone.ondragleave=()=>{ zone.style.background=""; };
    zone.ondrop=(e)=>{
      e.preventDefault();
      zone.style.background="";
      const name=e.dataTransfer.getData("text/plain");
      if(name) moveToGroup(name, zone.dataset.group);
    };
  });
}
async function loadWhitelist(force){
  const body=document.getElementById("settingsBody");
  body.innerHTML=T('<div class="back" id="wlBack">‹ 返回设置</div><div class="empty" style="padding:40px 0">正在扫描本机软件…</div>');
  document.getElementById("wlBack").onclick=renderSettings;
  await ensureScan(force); await ensureAll(force);
  renderWhitelist();
}
function matchCatalog(p){
  const exe=(p.exe||"").toLowerCase();
  const nm=(p.name||"").toLowerCase();
  const pth=(p.path||"").toLowerCase();
  const hay=exe+" "+nm+" "+pth;
  return wlDraft.apps.find(a=>!isCustomApp(a)&&(a.match||[]).some(m=>{
    const ml=(m||"").toLowerCase();
    if(!ml) return false;
    if(ml.endsWith(".exe")){
      const bn=ml.split("\\").pop();
      return (exe&&exe===bn) || hay.includes(bn);
    }
    return hay.includes(ml) || ml.includes(nm);
  }));
}
function progState(p){
  const cat=matchCatalog(p);
  if(cat) return cat.enabled!==false;
  const cus=wlDraft.apps.find(a=>a.name===p.name);
  return cus? cus.enabled!==false : false;
}
function toggleIdleExempt(name){
  const app=wlDraft.apps.find(a=>a.name===name);
  if(app){ app.idle_exempt=!app.idle_exempt; renderWhitelist(); }
}
function toggleProgram(p,on){
  const cat=matchCatalog(p);
  if(cat){ cat.enabled=on; return; }
  let cus=wlDraft.apps.find(a=>a.name===p.name);
  if(on){
    if(cus){ cus.enabled=true; cus.cat=""; cus.custom=true; }
    else wlDraft.apps.push({name:p.name, cat:"", enabled:true, detail:false, custom:true,
                            match:[((p.exe||p.name)||"").toLowerCase()]});
  } else if(cus){
    cus.enabled=false;
    if(isCustomApp(cus)) cus.cat="";
  }
}
function renderWhitelist(){
  const body=document.getElementById("settingsBody");
  const det=(SCAN&&SCAN.detected)||{};
  const all=(ALLP&&ALLP.programs)||[];
  let h=T('<div class="back" id="wlBack">‹ 返回设置</div>')+
    '<div class="wltabs">'+
    '<div class="wltab'+(WL_TAB==="added"?" on":"")+T('" data-t="added">已加入')+
      ' <b style="color:#7FE6D6">'+(wlDraft.apps||[]).filter(a=>a.enabled!==false).length+'</b></div>'+
    '<div class="wltab'+(WL_TAB==="preset"?" on":"")+T('" data-t="preset">预设</div>')+
    '<div class="wltab'+(WL_TAB==="all"?" on":"")+T('" data-t="all">全部</div>')+
    '<div class="wltab'+(WL_TAB==="unmatched"?" on":"")+T('" data-t="unmatched">未统计')+
      ((UNMATCHED&&unmatchedVisible().length)?' <b style="color:#F6BD16">'+unmatchedVisible().length+'</b>':'')+
    '</div>'+
    '</div>';
  if(WL_TAB==="added"){
    ensureGroups();
    const added=(wlDraft.apps||[]).filter(a=>a.enabled!==false);
    const groups=wlDraft.groups||[];
    const bucket={};
    added.forEach(a=>{
      const c=(a.cat&&groups.includes(a.cat))?a.cat:"";
      (bucket[c]=bucket[c]||[]).push(a);
    });
    const row=(a)=>'<label data-added="'+esc(a.name)+'" data-drag="'+esc(a.name)+'" style="cursor:grab">'+
        '<input type="checkbox" checked data-en="'+esc(a.name)+'">'+esc(a.name)+
        (a.detail?T(' <span style="font-size:9px;color:#7FE6D6">明细</span>'):'')+
        (a.idle_exempt?T(' <span style="font-size:9px;color:#F6BD16">空闲豁免</span>'):'')+'</label>';
    h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px">'+
       T('<div class="hint">已加入 <b style="color:#C9A5FF">')+added.length+T('</b> 个 · <b>拖动</b>可换分组 · <b>右键</b>重命名 / 空闲豁免 / 移除 · 改完点底部<b>保存</b></div>')+
       T('<button class="btn ghost" id="wlNewGroup" style="padding:4px 10px;font-size:11.5px">＋ 新建分组</button></div>');
    if(!added.length){
      h+=T('<div class="hint">还没有加入任何软件。去「预设」或「全部」里勾选，或在「未统计」里一键加入。</div>');
    } else {
      groups.forEach(cat=>{
        const list=bucket[cat]||[];
        const gsec=draftGroupSec(cat);
        h+='<div class="wl-group" data-group="'+esc(cat)+'" style="border-radius:9px;transition:background-color .15s ease">'+
           '<div class="wl-head" data-ghead="'+esc(cat)+'" style="cursor:context-menu">'+esc(cat)+
           '<span class="count">'+list.length+T(' 个')+(gsec>=1?T(' · 今日 ')+fmt(gsec):'')+'</span></div><div class="wl-items">'+
           (list.length?list.map(row).join("")
             :T('<span style="font-size:11px;color:#6E8397">（空，把软件拖到这里）</span>'))+
           '</div></div>';
      });
      const rest=bucket[""]||[];
      const rsec=draftGroupSec("");
      h+='<div class="wl-group" data-group="" style="border-radius:9px;transition:background-color .15s ease;border:1px dashed rgba(120,180,255,.18)">'+
         T('<div class="wl-head" style="cursor:default">未分组')+
         '<span class="count">'+rest.length+T(' 个')+(rsec>=1?T(' · 今日 ')+fmt(rsec):'')+T(' · 拖到上面可归组</span></div><div class="wl-items">')+
         (rest.length?rest.map(row).join("")
           :T('<span style="font-size:11px;color:#6E8397">没有未分组的软件</span>'))+
         '</div></div>';
    }
  } else if(WL_TAB==="preset"){
    const presetApps=(wlDraft.apps||[]).filter(a=>!isCustomApp(a));
    const pInst=presetApps.filter(a=>det[a.name]!==false).length, pTotal=presetApps.length;
    h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:10px">'+
       T('<div class="hint">预设规则（固定目录） · 本机已装 <b style="color:#C9A5FF">')+pInst+'</b>/'+pTotal+
       (SCAN&&SCAN.scanned_at?' · '+esc(SCAN.scanned_at):'')+'</div>'+
       T('<div style="display:flex;gap:8px"><button class="btn ghost" id="wlRescan" style="padding:4px 10px;font-size:11.5px">重新检测</button>')+
       T('<button class="btn ghost" id="wlPickInstalled" style="padding:4px 10px;font-size:11.5px">全选已安装</button></div></div>');
    const g={};
    presetApps.forEach(a=>{const c=a.cat||T("未分组");(g[c]=g[c]||[]).push(a);});
    Object.entries(g).forEach(([cat,list])=>{
      const shown=list.filter(a=>det[a.name]!==false);
      if(!shown.length) return;
      const on=shown.filter(a=>a.enabled!==false).length;
      h+='<div class="wl-group"><div class="wl-head"><input type="checkbox" data-cat="'+esc(cat)+'" '+(on===shown.length?"checked":"")+'>'+
         esc(cat)+T('<span class="count">已装 ')+shown.length+'/'+list.length+T(' · 启用 ')+on+'</span></div><div class="wl-items">'+
         shown.map(a=>'<label><input type="checkbox" data-name="'+esc(a.name)+'" '+(a.enabled!==false?"checked":"")+'>'+esc(a.name)+'</label>').join("")+
         '</div></div>';
    });
  } else if(WL_TAB==="all"){
    const letters=[...new Set(all.map(p=>p.letter))];
    h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:4px">'+
       T('<div class="hint">本机探查到 <b style="color:#C9A5FF">')+(ALLP?ALLP.count:0)+T('</b> 个程序 · ')+
       (ALLP&&ALLP.scanned_at?esc(ALLP.scanned_at):'')+T(' · 勾选即加入白名单</div>')+
       T('<button class="btn ghost" id="wlAllRescan" style="padding:4px 10px;font-size:11.5px">重新扫描</button></div>');
    h+='<div class="wl-wrap"><div style="flex:1">';
    let cur="";
    all.forEach(p=>{
      if(p.letter!==cur){ cur=p.letter; h+='<div class="wl-sec" id="sec-'+esc(cur)+'">'+esc(cur)+'</div>'; }
      const on=progState(p);
      h+='<label style="display:inline-flex;align-items:center;gap:7px;font-size:12px;color:#A9C0D4;margin:3px 14px 3px 0;white-space:nowrap;overflow:hidden">'+
         '<input type="checkbox" data-prog="'+esc(p.name)+'" '+(on?"checked":"")+'>'+esc(p.name)+
         (p.in_catalog?T('<span style="font-size:9px;color:#7FE6D6">预设</span>'):'')+'</label>';
    });
    h+='</div><div class="wl-idx">'+letters.map(L=>'<span data-jump="'+esc(L)+'">'+esc(L)+'</span>').join("")+'</div></div>';
  } else {
    const list=unmatchedVisible();
    h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px">'+
       T('<div class="hint">有前台使用、但<b>没进白名单</b>的程序 · 点「加入」会把这部分时长计入看板，加完记得点底部保存</div>')+
       '<div style="display:flex;gap:8px">'+
       T('<button class="btn ghost" id="wlUnRefresh" style="padding:4px 10px;font-size:11.5px">刷新</button>')+
       T('<button class="btn ghost" id="wlUnClear" style="padding:4px 10px;font-size:11.5px">清空</button></div></div>');
    if(!UNMATCHED){
      h+=T('<div class="hint">加载中…</div>');
    } else if(!list.length){
      h+=T('<div class="hint">暂时没有漏记的程序。以后哪个软件在用却没被统计，就会出现在这里。</div>')+
         T('<div class="hint" style="margin-top:6px;opacity:.7">判断依据：前台窗口对应的 exe 不在白名单 match 里，累计 2 秒以上才记。</div>');
    } else {
      h+='<div style="display:flex;flex-direction:column;gap:5px">'+list.map(x=>
        '<div style="display:flex;align-items:center;gap:10px;padding:6px 9px;border-radius:8px;background:rgba(120,180,255,.05)">'+
          '<div style="flex:1;min-width:0">'+
            '<div style="font-size:12.5px;color:#DCEBFF">'+esc(x.exe)+'</div>'+
            '<div style="font-size:10.5px;color:#6E829A;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="'+esc(x.path||"")+'">'+esc(x.path||"")+'</div>'+
          '</div>'+
          '<div style="font-size:11.5px;color:#9FB3C8;white-space:nowrap">'+fmt(x.seconds)+'</div>'+
          '<button class="btn ghost" data-addun="'+esc(x.exe)+T('" style="padding:3px 10px;font-size:11px">加入</button>')+
        '</div>').join("")+'</div>';
    }
  }
  h+=T('<div class="wl-foot"><button class="btn ghost" id="wlCancel">取消</button><button class="btn" id="wlSave">保存</button></div>');
  body.innerHTML=h;
  document.getElementById("wlBack").onclick=renderSettings;
  document.getElementById("wlSave").onclick=saveSettings;
  document.getElementById("wlCancel").onclick=closeSettings;
  body.querySelectorAll("[data-t]").forEach(t=>t.onclick=async()=>{
    WL_TAB=t.dataset.t;
    if(WL_TAB==="unmatched"&&!UNMATCHED){ await ensureUnmatched(false); }
    renderWhitelist();
  });
  if(WL_TAB==="added"){
    body.querySelectorAll("[data-en]").forEach(cb=>{
      cb.onchange=()=>setAppEnabled(cb.dataset.en, cb.checked);
    });
    body.querySelectorAll("[data-added]").forEach(el=>{
      el.oncontextmenu=(e)=>{
        e.preventDefault();
        const nm=el.dataset.added;
        const app=wlDraft.apps.find(a=>a.name===nm);
        showCtx(e,[
          {label:T("重命名"), fn:()=>renameApp(nm)},
          {label:(app&&app.idle_exempt?T("取消空闲豁免"):T("空闲豁免")), fn:()=>toggleIdleExempt(nm)},
          {label:T("移出白名单"), danger:true, fn:()=>setAppEnabled(nm,false)}
        ]);
      };
    });
    const ng=document.getElementById("wlNewGroup");
    if(ng) ng.onclick=addGroup;
    body.querySelectorAll("[data-ghead]").forEach(el=>{
      el.oncontextmenu=(e)=>{
        e.preventDefault();
        const g=el.dataset.ghead;
        showCtx(e,[
          {label:T("重命名分组"), fn:()=>renameGroup(g)},
          {label:T("删除分组「")+g+"」", danger:true, fn:()=>deleteGroup(g)}
        ]);
      };
    });
    bindGroupDnD(body);
  } else if(WL_TAB==="preset"){
    document.getElementById("wlRescan").onclick=async()=>{SCAN=null;ALLP=null;loadWhitelist(true);};
    document.getElementById("wlPickInstalled").onclick=()=>{
      wlDraft.apps.forEach(a=>{ if(!isCustomApp(a)&&det[a.name]) a.enabled=true; });
      renderWhitelist();
    };
    body.querySelectorAll("[data-cat]").forEach(cb=>{
      cb.onchange=()=>{
        const cat=cb.dataset.cat;
        wlDraft.apps.filter(a=>!isCustomApp(a)&&(a.cat||T("未分组"))===cat&&det[a.name]!==false).forEach(a=>a.enabled=cb.checked);
        renderWhitelist();
      };
    });
    body.querySelectorAll("[data-name]").forEach(cb=>{
      cb.onchange=()=>{
        const a=wlDraft.apps.find(x=>x.name===cb.dataset.name);
        if(a)a.enabled=cb.checked;
      };
    });
    body.querySelectorAll("label[data-name]").forEach(el=>{
      el.oncontextmenu=(e)=>{
        e.preventDefault();
        const nm=el.dataset.name;
        const app=wlDraft.apps.find(a=>a.name===nm);
        showCtx(e,[
          {label:T("重命名"), fn:()=>renameApp(nm)},
          {label:(app&&app.idle_exempt?T("取消空闲豁免"):T("空闲豁免")), fn:()=>toggleIdleExempt(nm)},
          {label:T("移出白名单"), danger:true, fn:()=>setAppEnabled(nm,false)}
        ]);
      };
    });
  } else if(WL_TAB==="all"){
    document.getElementById("wlAllRescan").onclick=async()=>{ALLP=null;await ensureAll(true);renderWhitelist();};
    body.querySelectorAll("[data-prog]").forEach(cb=>{
      cb.onchange=()=>{
        const p=all.find(x=>x.name===cb.dataset.prog);
        if(p) toggleProgram(p, cb.checked);
      };
    });
    body.querySelectorAll("label").forEach(el=>{
      const cb=el.querySelector("[data-prog]");
      if(!cb) return;
      el.oncontextmenu=(e)=>{
        e.preventDefault();
        const nm=cb.dataset.prog;
        const inDraft=wlDraft.apps.some(a=>a.name===nm);
        const items=[];
        if(inDraft) items.push({label:T("重命名"), fn:()=>renameApp(nm)});
        items.push(cb.checked
          ? {label:T("移出白名单"), danger:true, fn:()=>{const p=all.find(x=>x.name===nm); if(p){toggleProgram(p,false);renderWhitelist();}}}
          : {label:T("加入白名单"), fn:()=>{const p=all.find(x=>x.name===nm); if(p){toggleProgram(p,true);renderWhitelist();}}});
        showCtx(e, items);
      };
    });
    body.querySelectorAll("[data-jump]").forEach(el=>{
      el.onclick=()=>{ const t=document.getElementById("sec-"+el.dataset.jump); if(t) t.scrollIntoView({block:"start"}); };
    });
  } else {
    const rf=document.getElementById("wlUnRefresh");
    if(rf) rf.onclick=async()=>{UNMATCHED=null;await ensureUnmatched(true);renderWhitelist();};
    const cl=document.getElementById("wlUnClear");
    if(cl) cl.onclick=async()=>{
      if(!confirm(T("清空「未统计」诊断记录？（不影响正式统计数据）")))return;
      await fetch("/api/unmatched",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});
      UNMATCHED=null;await ensureUnmatched(true);renderWhitelist();
    };
    body.querySelectorAll("[data-addun]").forEach(b=>{
      b.onclick=()=>{
        const exe=b.dataset.addun;
        const it=((UNMATCHED&&UNMATCHED.items)||[]).find(x=>x&&x.exe===exe)||{exe:exe,path:exe};
        addToWhitelistFromUnmatched(it);
        b.textContent=T("已加入 ✓"); b.disabled=true;
      };
    });
  }
}
async function saveSettings(){
  // 设置页调用时读表单；白名单页调用时表单不在 DOM 里，保留 CFG 原值
  const v=id=>{const el=document.getElementById(id); return el?el.value:null;};
  const vPoll=v("setPoll"), vIdle=v("setIdle"), vCp=v("setCp"), vTitle=v("setTitle");
  const vComp=v("setComp"), vRetain=v("setRetain"), vFs=v("setFs");
  if(vPoll!==null) CFG.poll_seconds=+vPoll;
  if(vIdle!==null) CFG.idle_seconds=+vIdle;
  if(vCp!==null) CFG.checkpoint_seconds=+vCp;
  if(vTitle!==null) CFG.record_title=vTitle==="1";
  if(vComp!==null) CFG.compression=vComp;
  if(vRetain!==null) CFG.detail_retain_days=+vRetain;
  if(vFs!==null) CFG.fullscreen_exempt=vFs==="1";
  const vExH=v("setExemptH");
  if(vExH!==null){
    const h=parseFloat(vExH);
    if(!isNaN(h)&&h>0) CFG.idle_exempt_hours=Math.min(24,Math.max(0.1,Math.round(h*100)/100));
  }
  CFG.timeline_mode=mode;
  CFG.ui_language=LANG;
  CFG.apps=wlDraft.apps;
  CFG.groups=wlDraft.groups||[];
  const payload=Object.assign({}, CFG, {
    renames: Object.entries(RENAMES).map(([from,to])=>({from:from,to:to}))
  });
  const r=await fetch("/api/config",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
  if(r.ok){closeSettings();setTimeout(()=>location.reload(),400);}else{alert(T("保存失败"));}
}
async function doClear(){
  const scope=document.getElementById("setClear").value;
  if(!scope){alert(T("请选择删除范围"));return;}
  const names={ "6m":T("6 个月前"),"1y":T("1 年前"),"2y":T("2 年前"),"3y":T("3 年前"),"all":T("全部数据") };
  if(!confirm(T("确认删除：「")+names[scope]+T("」的汇总数据？此操作不可撤销。")))return;
  const r=await fetch("/api/clear",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({scope,confirm:"DELETE"})});
  if(r.ok){const j=await r.json();alert(T("已删除 ")+j.deleted+T(" 行"));setTimeout(()=>location.reload(),300);}
  else alert(T("删除失败"));
}

const COMP_INFO=[
 {k:"A",name:"最小",brief:"只记「每天每个应用用了多久」",
  rows:[["保留","日 + 应用"],["一年体积","约 0.5–1 MB"],["看不到","哪个小时用的、跟谁聊的"]],
  ex:"2026-12-05\n浏览器 2 小时 13 分\n聊天工具 48 分钟\n代码编辑器 1 小时 05 分"},
 {k:"B",name:"加标题",brief:"多了对话框 / 项目这一层",
  rows:[["保留","日 + 应用 + 标题"],["一年体积","约 1.5–2 MB"],["看不到","具体几点到几点在用"]],
  ex:"2026-12-05\n聊天工具·同事 A 80 分钟\n聊天工具·项目群 45 分钟\n代码编辑器·main.py 120 分钟"},
 {k:"C",name:"加时段",brief:"能看时间轴，但没有标题",
  rows:[["保留","日 + 应用 + 小时"],["一年体积","约 6–10 MB"],["看不到","对话框 / 项目明细"]],
  ex:"2026-12-05\n浏览器 08 点 28 分钟\n聊天工具 12 点 40 分钟\n浏览器 14 点 44 分钟"},
 {k:"D",name:"全部",brief:"时段 + 标题都要（默认）",
  rows:[["保留","日 + 应用 + 小时 + 标题"],["一年体积","约 12–20 MB"],["看不到","只剩单次会话的秒级起止"]],
  ex:"2026-12-05\n聊天工具 08 点·同事 A 28 分钟\n聊天工具 12 点·项目群 40 分钟\n代码编辑器 09 点·main.py 55 分钟"}
];
function openCompInfo(){
  const cur=DATA.settings.compression||"D";
  document.getElementById("compBody").innerHTML=COMP_INFO.map(c=>
    '<div class="comp-item'+(c.k===cur?' def':'')+'">'+
      '<div class="comp-head"><b>'+c.k+' · '+esc(T(c.name))+'</b>'+
      (c.k===cur?T('<span class="comp-badge">当前</span>'):'')+
      '<span class="brief">'+esc(T(c.brief))+'</span></div>'+
      c.rows.map(r=>'<div class="comp-row"><span class="k">'+esc(T(r[0]))+'</span>'+esc(T(r[1]))+'</div>').join("")+
      '<div class="comp-ex">'+esc(T(c.ex))+'</div>'+
    '</div>').join("");
  document.getElementById("compMask").classList.add("on");
}
document.getElementById("compClose").onclick=()=>document.getElementById("compMask").classList.remove("on");
document.getElementById("compMask").onclick=e=>{if(e.target.id==="compMask")e.currentTarget.classList.remove("on");};
document.getElementById("gear").onclick=openSettings;
document.getElementById("mask").onclick=e=>{if(e.target.id==="mask")closeSettings();};
document.getElementById("refresh").onclick=()=>location.reload();
const _qp=new URLSearchParams(location.search);
if(_qp.get("date")||_qp.get("month")){
  const _bk=document.createElement("a");
  _bk.textContent="← 返回当前";
  _bk.dataset.i18n="← 返回当前";
  _bk.href="/";
  _bk.style.cssText="color:#9FB3C8;font-size:12px;text-decoration:none;padding:0 8px;align-self:center";
  document.querySelector("header .hbtns").prepend(_bk);
}
if(DATA.sample){
  const _b=document.createElement("div");
  _b.textContent="示例数据预览中 · 真实数据已隐藏，清除示例后自动恢复";
  _b.dataset.i18n="示例数据预览中 · 真实数据已隐藏，清除示例后自动恢复";
  _b.style.cssText="margin:0 0 14px;padding:8px 14px;border-radius:10px;font-size:12px;color:#D9C9FF;background:linear-gradient(90deg,rgba(110,139,255,.18),rgba(199,125,255,.12));border:1px solid rgba(150,150,255,.25)";
  const _w=document.querySelector(".wrap");
  _w.insertBefore(_b, document.getElementById("tabrow"));
}
(async()=>{
  await loadLanguage(pickInitialLang());
  applyStaticI18n();
  tabs();render();
})();
