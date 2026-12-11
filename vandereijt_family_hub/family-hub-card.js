/*
 * VANDEREIJT.COM Family Hub
 * for Home Assistant
 * v0.12.0
 */
const FH_VERSION="0.12.0";

if(typeof document!=="undefined"&&!document.getElementById("vandereijt-family-hub-font")){
  const l=document.createElement("link");
  l.id="vandereijt-family-hub-font";
  l.rel="stylesheet";
  l.href="https://fonts.googleapis.com/css2?family=Lato:wght@300;400;700;900&display=swap";
  document.head.appendChild(l);
}

class FamilyHubCard extends HTMLElement{
  constructor(){
    super();
    this.attachShadow({mode:"open"});
    this._hass=null;
    this._base=null;
    this._config=null;
    this._configUrl=null;
    this._events={};
    this._todos={};
    this._todoAll={};
    this._routineTodos={};
    this._listTodos={};
    this._meals=[];
    this._shopping=[];
    this._weekOffset=0;
    this._busy=false;
    this._modal=null;
    this._timer=null;
    this._clockTimer=null;
    this._idleTimer=null;
    this._versionTimer=null;
    this._updatePending="";
    this._configFetched=0;
    this._lastCalendarSourceRefresh=0;
    this._calendarRefreshing=false;
    this._memberFilter=null;
    this._familyPicker=false;
    this._wheelTimer=null;
    this._screen="home";
    this._profileId=null;
    this._lastInteraction=Date.now();
    this._screensaver=false;
    this._fullscreenApplied=false;
    this._fullscreenRoot=null;
    this.shadowRoot.addEventListener("pointerdown",()=>this._touch(),{passive:true});
    this.shadowRoot.addEventListener("keydown",e=>{
      this._touch();
      if(this._modal&&["INPUT","SELECT","TEXTAREA"].includes(e.target?.tagName))e.stopPropagation();
    });
    this.shadowRoot.addEventListener("keyup",e=>{
      if(this._modal&&["INPUT","SELECT","TEXTAREA"].includes(e.target?.tagName))e.stopPropagation();
    });
  }

  static getStubConfig(){return {config_url:"/local/family-hub/settings.json"};}

  setConfig(config){
    config=config||{};
    this._base={...config};
    this._configUrl=config.config_url||"/local/family-hub/settings.json";
    this._config={...this._defaults(),...config};
    this._restartTimers();
    this._loadRemote(true).then(()=>this._load());
    this._render();
  }

  set hass(hass){
    const first=!this._hass;
    this._hass=hass;
    if(first&&this._config)this._load();
    if(!this._modal&&!this._familyPicker)this._render();
  }

  connectedCallback(){
    this._restartTimers();
    this._restartVersionWatch();
    requestAnimationFrame(()=>this._syncFullscreenChrome());
  }
  disconnectedCallback(){
    clearInterval(this._timer);clearInterval(this._clockTimer);clearInterval(this._idleTimer);clearInterval(this._versionTimer);clearTimeout(this._wheelTimer);
    this._setFullscreenChrome(false);
  }
  getCardSize(){return 12;}

  _defaults(){return {
    title:"Familie",subtitle:"",weather:"",shopping_list:"",meals_todo:"",show_household_status:true,
    refresh_interval:120,calendar_refresh_minutes:5,max_tasks_per_member:4,background_url:"",background_overlay:82,font_scale:100,accent_color:"#2E6CA5",
    idle_minutes:5,idle_show_clock:true,fullscreen_mode:false,members:[],routines:[],smart_tasks:[],rewards:[],lists:[],departure_rules:[],
    home_entities:[],notification_entities:[],push_targets:[],push_reward_requests:true,photos:[],home_sections:["departures","today","tasks","routines","meals","notifications","house_status"],
    navigation:[
      {id:"home",label:"Vandaag",icon:"mdi:home",enabled:true},{id:"calendar",label:"Agenda",icon:"mdi:calendar-month",enabled:true},
      {id:"tasks",label:"Taken",icon:"mdi:check-circle-outline",enabled:true},{id:"routines",label:"Routines",icon:"mdi:progress-check",enabled:true},
      {id:"lists",label:"Lijsten",icon:"mdi:format-list-checks",enabled:true},{id:"meals",label:"Eten",icon:"mdi:silverware-fork-knife",enabled:true},
      {id:"rewards",label:"Punten",icon:"mdi:star-circle",enabled:true},{id:"profiles",label:"Gezin",icon:"mdi:account-group",enabled:true},
      {id:"house",label:"Huis",icon:"mdi:home-automation",enabled:true}
    ]
  };}

  _touch(){
    this._lastInteraction=Date.now();
    if(this._screensaver){this._screensaver=false;this._render();}
  }

  _restartTimers(){
    clearInterval(this._timer);clearInterval(this._clockTimer);clearInterval(this._idleTimer);
    if(!this._config)return;
    const sec=Math.max(30,Number(this._config.refresh_interval||120));
    this._timer=setInterval(()=>this._load(),sec*1000);
    this._clockTimer=setInterval(()=>{if(!this._modal&&!this._familyPicker)this._render()},30000);
    this._idleTimer=setInterval(()=>this._checkIdle(),10000);
  }

  _restartVersionWatch(){
    clearInterval(this._versionTimer);
    this._versionTimer=setInterval(()=>this._pollAppVersion(),30000);
    setTimeout(()=>this._pollAppVersion(),5000);
  }

  async _pollAppVersion(){
    if(!this._configUrl||this._updatePending)return;
    try{
      const sep=this._configUrl.includes("?")?"&":"?";
      const res=await fetch(this._configUrl+sep+"version_check="+Date.now(),{cache:"no-store"});
      if(!res.ok)return;
      const remote=await res.json();
      this._maybeReloadForVersion(remote?._app_version);
    }catch{}
  }

  _maybeReloadForVersion(version){
    version=String(version||"").trim();
    if(!version||version===FH_VERSION||this._updatePending)return false;
    let count=0;
    const key="family_hub_reload_"+version;
    try{count=Number(sessionStorage.getItem(key)||0)}catch{}
    if(count>=2){
      console.warn("[Family Hub] Nieuwe versie gevonden maar automatisch herladen is al geprobeerd:",version);
      return false;
    }
    this._updatePending=version;
    this._modal=null;
    this._screensaver=false;
    this._render();
    setTimeout(()=>{
      try{sessionStorage.setItem(key,String(count+1))}catch{}
      window.location.reload();
    },10000);
    return true;
  }

  _checkIdle(){
    if(this._modal){this._lastInteraction=Date.now();return;}
    const min=Number(this._config?.idle_minutes||0);
    if(!min)return;
    const idle=Date.now()-this._lastInteraction>=min*60000;
    if(idle!==this._screensaver){this._screensaver=idle;this._render();}
  }

  _findComposedAncestor(tagName){
    const wanted=String(tagName||"").toLowerCase();
    let node=this;
    for(let i=0;node&&i<40;i++){
      if(node.nodeType===1&&node.localName===wanted)return node;
      if(node.parentElement){node=node.parentElement;continue}
      const root=node.getRootNode?.();
      node=root?.host||null;
    }
    return null;
  }

  _installFullscreenStyle(){
    const root=this._findComposedAncestor("hui-root");
    const shadow=root?.shadowRoot;
    if(!shadow)return false;
    let style=shadow.querySelector("#vandereijt-family-hub-fullscreen-style");
    if(!style){
      style=document.createElement("style");
      style.id="vandereijt-family-hub-fullscreen-style";
      style.textContent=`
        .header{display:none!important}
        hui-view-container,
        hui-view-container.has-tab-bar{
          padding-top:var(--safe-area-inset-top,0px)!important;
          min-height:100vh!important;
        }
      `;
      shadow.appendChild(style);
    }
    this._fullscreenRoot=root;
    return true;
  }

  _removeFullscreenStyle(){
    const roots=[this._fullscreenRoot,this._findComposedAncestor("hui-root")].filter(Boolean);
    for(const root of new Set(roots))root.shadowRoot?.querySelector("#vandereijt-family-hub-fullscreen-style")?.remove();
    this._fullscreenRoot=null;
  }

  _setFullscreenChrome(enable){
    enable=Boolean(enable);
    if(enable){
      if(!this._fullscreenApplied){
        window.dispatchEvent(new CustomEvent("hass-kiosk-mode",{detail:{enable:true}}));
        this._fullscreenApplied=true;
      }
      if(!this._installFullscreenStyle())setTimeout(()=>{if(this.isConnected&&this._config?.fullscreen_mode)this._installFullscreenStyle()},250);
    }else{
      this._removeFullscreenStyle();
      if(this._fullscreenApplied){
        window.dispatchEvent(new CustomEvent("hass-kiosk-mode",{detail:{enable:false}}));
        this._fullscreenApplied=false;
      }
    }
  }

  _syncFullscreenChrome(){
    this._setFullscreenChrome(Boolean(this.isConnected&&this._config?.fullscreen_mode));
  }

  _openHomeAssistant(){
    this._setFullscreenChrome(false);
    window.location.assign("/lovelace");
  }

  async _loadRemote(force){
    if(!this._configUrl)return;
    if(!force&&Date.now()-this._configFetched<60000)return;
    try{
      const sep=this._configUrl.includes("?")?"&":"?";
      const res=await fetch(this._configUrl+sep+"_="+Date.now(),{cache:"no-store"});
      if(!res.ok)throw new Error("HTTP "+res.status);
      const remote=await res.json();
      if(this._maybeReloadForVersion(remote?._app_version))return;
      const overrides={...(this._base||{})};delete overrides.type;delete overrides.config_url;
      this._config={...this._defaults(),...overrides,...remote};
      this._displaySource={...this._config};
      this._applyDisplayDevice?.();
      this._configFetched=Date.now();
      this._restartTimers();
      requestAnimationFrame(()=>this._syncFullscreenChrome());
      const enabled=(this._config.navigation||[]).filter(x=>x.enabled!==false).map(x=>x.id);
      if(!enabled.includes(this._screen)&&this._screen!=="profile")this._screen=enabled[0]||"home";
    }catch(err){console.error("[Family Hub] configuratie laden mislukt",err);}
  }

  async _call(domain,service,data={},target={},returnResponse=true){
    return this._hass.callWS({type:"call_service",domain,service,service_data:data,target,return_response:returnResponse});
  }
  _payload(result,id){
    const roots=[result,result?.response,result?.service_response,result?.response_data,result?.response?.service_response,result?.response?.response_data].filter(Boolean);
    for(const r of roots){if(r?.[id])return r[id];if(r?.response?.[id])return r.response[id];}
    return null;
  }
  async _refreshCalendarSources(force=false){
    if(!this._hass||!this._config)return false;
    const minutes=Math.max(1,Number(this._config.calendar_refresh_minutes||5));
    const now=Date.now();
    if(!force&&this._lastCalendarSourceRefresh&&now-this._lastCalendarSourceRefresh<minutes*60000)return false;
    const ids=[...new Set((this._config.members||[]).map(m=>m.calendar).filter(Boolean))];
    if(!ids.length){this._lastCalendarSourceRefresh=now;return false}
    try{
      await this._call("homeassistant","update_entity",{}, {entity_id:ids}, false);
      this._lastCalendarSourceRefresh=Date.now();
      return true;
    }catch(err){
      console.warn("[Family Hub] agenda-bronnen vernieuwen mislukt",err);
      if(force)throw err;
      return false;
    }
  }

  async _manualCalendarRefresh(){
    if(this._calendarRefreshing||this._busy)return;
    this._calendarRefreshing=true;
    this._render();
    try{
      await this._refreshCalendarSources(true);
      await this._load();
    }catch(err){
      console.error("[Family Hub] agenda handmatig vernieuwen mislukt",err);
    }finally{
      this._calendarRefreshing=false;
      this._render();
    }
  }

  async _calendar(id,start,end){
    const r=await this._call("calendar","get_events",{start_date_time:start.toISOString(),end_date_time:end.toISOString()},{entity_id:id},true);
    return this._payload(r,id)?.events||[];
  }
  async _todo(id,status=["needs_action"]){
    const r=await this._call("todo","get_items",{status},{entity_id:id},true);
    return this._payload(r,id)?.items||[];
  }

  _week(){
    const now=new Date(),start=new Date(now),day=(now.getDay()+6)%7;
    start.setDate(now.getDate()-day+(this._weekOffset*7));start.setHours(0,0,0,0);
    const end=new Date(start);end.setDate(end.getDate()+7);return{start,end};
  }
  _days(){const {start}=this._week();return Array.from({length:7},(_,i)=>{const d=new Date(start);d.setDate(start.getDate()+i);return d});}
  _sameDay(a,b){return a.getFullYear()===b.getFullYear()&&a.getMonth()===b.getMonth()&&a.getDate()===b.getDate();}
  _dateValue(v){if(!v)return new Date(0);if(/^\d{4}-\d{2}-\d{2}$/.test(v)){const [y,m,d]=v.split("-").map(Number);return new Date(y,m-1,d)}return new Date(v);}
  _dateISO(d){return d.getFullYear()+"-"+String(d.getMonth()+1).padStart(2,"0")+"-"+String(d.getDate()).padStart(2,"0");}
  _allDay(ev){return /^\d{4}-\d{2}-\d{2}$/.test(ev?.start||"");}
  _eventOnDay(ev,day){const s=this._dateValue(ev.start),e=ev.end?this._dateValue(ev.end):new Date(s.getTime()+60000),ds=new Date(day);ds.setHours(0,0,0,0);const de=new Date(ds);de.setDate(ds.getDate()+1);return s<de&&e>ds;}
  _time(ev){return this._allDay(ev)?"Hele dag":this._dateValue(ev.start).toLocaleTimeString("nl-NL",{hour:"2-digit",minute:"2-digit"});}
  _esc(v){return String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
  _fontSizeVars(){
    const scale=Math.max(80,Math.min(140,Number(this._config?.font_scale||100)))/100;
    const sizes=[7,8,9,10,11,12,13,14,15,16,17,18,20,21,22,24,26,28,30,60,88];
    return `--fh-font-scale:${scale};`+sizes.map(n=>`--fh-fs-${n}:${Math.max(1,Math.round(n*scale))}px`).join(";");
  }
  _member(id){return (this._config.members||[]).find(m=>m.id===id);}
  _memberByName(name){return (this._config.members||[]).find(m=>m.name===name);}

  _resetMemberFilter(){
    this._memberFilter=null;
  }

  _memberVisible(member){
    if(!member)return false;
    return !this._memberFilter||this._memberFilter.has(member.id);
  }

  _toggleMemberFilter(memberId){
    const ids=(this._config.members||[]).map(m=>m.id).filter(Boolean);
    if(!this._memberFilter)this._memberFilter=new Set(ids);
    if(this._memberFilter.has(memberId))this._memberFilter.delete(memberId);
    else this._memberFilter.add(memberId);
    this._render();
  }

  _showAllMembers(){
    this._memberFilter=null;
    this._render();
  }

  _memberLegend(){
    const members=this._config.members||[];
    if(!members.length)return "";
    const allOn=!this._memberFilter||members.every(m=>this._memberFilter.has(m.id));
    return `<div class="member-filter" aria-label="Gezinsleden filter">
      <span class="member-filter-label">Wie?</span>
      <button class="member-filter-all ${allOn?"active":""}" data-member-all>Iedereen</button>
      ${members.map(m=>{
        const active=!this._memberFilter||this._memberFilter.has(m.id);
        return `<button class="member-filter-chip ${active?"active":"off"}" data-member-filter="${this._esc(m.id)}" aria-pressed="${active?"true":"false"}" style="--member:${this._esc(m.color||"#607d8b")}"><i></i><span>${this._esc(m.name)}</span></button>`;
      }).join("")}
    </div>`;
  }

  _legendForScreen(){
    return ["home","calendar","tasks","routines","rewards","profiles"].includes(this._screen);
  }

  _routineMemberIds(r){
    const ids=Array.isArray(r?.member_ids)&&r.member_ids.length?r.member_ids:(r?.member_id?[r.member_id]:[]);
    return [...new Set(ids.filter(Boolean))];
  }
  _routineMembers(r){return this._routineMemberIds(r).map(id=>this._member(id)).filter(Boolean);}
  _routineItems(r,m){
    if(!m)return [];
    const today=this._dateISO(new Date());
    const fromMember=(this._todoAll[m.id]||[]).filter(item=>{
      const meta=this._meta(item);
      return meta?.kind==="routine_step"&&meta?.routine_id===r.id&&meta?.member_id===m.id&&meta?.date===today;
    });
    if(fromMember.length)return fromMember;
    return (this._routineTodos[r.id]||[]).filter(item=>{
      const meta=this._meta(item);
      return (!meta?.member_id||meta?.member_id===m.id)&&(!meta?.date||meta.date===today);
    });
  }

  _routinePhase(r,now=new Date()){
    if(!r.end_time)return "normal";
    const minutes=t=>String(t).split(":").reduce((n,x)=>n*60+Number(x),0),current=now.getHours()*60+now.getMinutes();
    return current<minutes(r.time||"07:00")?"upcoming":current<minutes(r.end_time)?"active":"past";
  }
  _todayRoutines(now=new Date()){
    const date=this._dateISO(now),rank={active:0,normal:1,upcoming:1,past:2};
    return (this._config.routines||[]).filter(r=>r.enabled!==false&&this._scheduledOn(r,date)).map(r=>({...r,steps:(r.steps||[]).filter(s=>(r.step_start_dates?.[s.id]||'')<=date)})).sort((a,b)=>rank[this._routinePhase(a,now)]-rank[this._routinePhase(b,now)]);
  }
  _scheduledOn(item,date){return item.schedule==="dates"?(item.dates||[]).includes(date):(item.days||[0,1,2,3,4,5,6]).map(Number).includes((new Date(date+"T12:00:00").getDay()+6)%7);}

  async _load(){
    if(!this._hass||!this._config||this._busy)return;
    this._busy=true;
    try{
      await this._loadRemote(false);
      await this._refreshCalendarSources(false);
      const {start,end}=this._week();
      const jobs=[];
      for(const m of this._config.members||[]){
        if(m.calendar)jobs.push(this._calendar(m.calendar,start,end).then(v=>this._events[m.id]=v).catch(()=>this._events[m.id]=[]));
        if(m.todo){
          jobs.push(this._todo(m.todo,["needs_action"]).then(v=>this._todos[m.id]=v).catch(()=>this._todos[m.id]=[]));
          jobs.push(this._todo(m.todo,["needs_action","completed"]).then(v=>this._todoAll[m.id]=v).catch(()=>this._todoAll[m.id]=[]));
        }
      }
      for(const r of this._config.routines||[]){
        if(r.todo_entity)jobs.push(this._todo(r.todo_entity,["needs_action","completed"]).then(v=>this._routineTodos[r.id]=v).catch(()=>this._routineTodos[r.id]=[]));
      }
      for(const l of this._config.lists||[]){
        if(l.todo_entity)jobs.push(this._todo(l.todo_entity,(l.show_completed||l.films?.length)?["needs_action","completed"]:["needs_action"]).then(v=>this._listTodos[l.id]=v).catch(()=>this._listTodos[l.id]=[]));
      }
      if(this._config.shopping_list)jobs.push(this._todo(this._config.shopping_list,["needs_action"]).then(v=>this._shopping=v).catch(()=>this._shopping=[]));
      if(this._config.meals_todo)jobs.push(this._todo(this._config.meals_todo,["needs_action"]).then(v=>this._meals=v).catch(()=>this._meals=[]));
      await Promise.all(jobs);
    }finally{this._busy=false;if(!this._modal&&!this._familyPicker)this._render();}
  }

  _scheduledForDay(day,memberId=null){
    const out=[],weekday=(day.getDay()+6)%7,date=this._dateISO(day);
    const makeTimed=(time,duration=30)=>{
      const start=new Date(date+"T"+(time||"07:00")+":00"),end=new Date(start);
      end.setMinutes(end.getMinutes()+Math.max(5,Number(duration||30)));
      return {start:start.toISOString(),end:end.toISOString()};
    };
    for(const r of (this._config.routines||[])){
      if(r.enabled===false||r.show_in_calendar===false||!this._scheduledOn(r,date))continue;
      for(const m of this._routineMembers(r)){
        if(memberId&&m.id!==memberId)continue;
        if(!memberId&&!this._memberVisible(m))continue;
        const when=makeTimed(r.time||"07:00",r.duration_minutes||30);
        out.push({member:m,event:{summary:r.title||"Routine",...when,_fhSynthetic:true,_fhKind:"routine",_fhId:r.id}});
      }
    }
    for(const t of (this._config.smart_tasks||[])){
      if(t.enabled===false||t.show_in_calendar===false||!this._scheduledOn(t,date))continue;
      for(const mid of (["all","choice"].includes(t.assignment)?(this._config.members||[]).map(m=>m.id):[t.member_id])){
      const m=this._member(mid);if(!m||memberId&&m.id!==memberId)continue;
      if(!memberId&&!this._memberVisible(m))continue;
      if(t.due_time){
        const when=makeTimed(t.due_time,30);
        out.push({member:m,event:{summary:t.title||"Taak",...when,_fhSynthetic:true,_fhKind:"task",_fhId:t.id}});
      }else{
        const end=new Date(day);end.setDate(end.getDate()+1);
        out.push({member:m,event:{summary:t.title||"Taak",start:date,end:this._dateISO(end),_fhSynthetic:true,_fhKind:"task",_fhId:t.id}});
      }
      }
    }
    return out;
  }
  _eventsForDay(day,memberId=null){
    const out=[],seen=new Set(),key=x=>x.member.id+"|"+String(x.event.summary||"").toLowerCase()+"|"+this._time(x.event);
    for(const m of this._config.members||[]){
      if(memberId&&m.id!==memberId)continue;
      if(!memberId&&!this._memberVisible(m))continue;
      for(const ev of this._events[m.id]||[])if(this._eventOnDay(ev,day)){const x={member:m,event:ev};out.push(x);seen.add(key(x))}
    }
    for(const x of this._scheduledForDay(day,memberId)){const k=key(x);if(!seen.has(k)){out.push(x);seen.add(k)}}
    return out.sort((a,b)=>this._dateValue(a.event.start)-this._dateValue(b.event.start));
  }

  _personState(m){return m?.person&&this._hass?.states?.[m.person]||null;}
  _avatar(m,size="normal"){
    const s=this._personState(m),pic=s?.attributes?.entity_picture;
    return `<span class="avatar ${size}" style="--member:${this._esc(m?.color||"#607d8b")}">${pic?`<img src="${this._esc(pic)}">`:`${this._esc((m?.name||"?").charAt(0).toUpperCase())}`}</span>`;
  }
  _points(m){const s=m?.points_entity&&this._hass?.states?.[m.points_entity];return Math.max(0,Number(s?.state||0)||0);}
  _friendly(entityId){const s=this._hass?.states?.[entityId];return s?.attributes?.friendly_name||entityId;}
  _stateText(entityId){const s=this._hass?.states?.[entityId];if(!s)return "—";const unit=s.attributes?.unit_of_measurement||"";return `${s.state}${unit?" "+unit:""}`;}
  _showMoreInfo(entityId){if(!entityId)return;this.dispatchEvent(new CustomEvent("hass-more-info",{detail:{entityId},bubbles:true,composed:true}));}
  _periodKey(cycle,date=new Date()){
    if(cycle==="daily")return this._dateISO(date);
    if(cycle==="weekly"){const d=new Date(date);d.setHours(0,0,0,0);d.setDate(d.getDate()-((d.getDay()+6)%7));return this._dateISO(d)}
    if(cycle==="monthly")return date.getFullYear()+"-"+String(date.getMonth()+1).padStart(2,"0");
    return "balance";
  }
  _dateInCycle(dateText,cycle){
    if(!dateText)return false;const d=this._dateValue(String(dateText).slice(0,10)),now=new Date();
    if(cycle==="daily")return this._dateISO(d)===this._dateISO(now);
    if(cycle==="weekly")return this._periodKey("weekly",d)===this._periodKey("weekly",now);
    if(cycle==="monthly")return this._periodKey("monthly",d)===this._periodKey("monthly",now);
    return true;
  }
  _periodPoints(member,cycle){
    if(!member)return 0;if(!cycle||cycle==="balance")return this._points(member);
    return (this._todoAll[member.id]||[]).reduce((sum,item)=>{
      if(item.status!=="completed")return sum;const meta=this._meta(item);
      if(!meta||meta.kind==="reward_claim"||!Number(meta.points||0)||!this._dateInCycle(meta.date||item.due||item.due_date||item.due_datetime,cycle))return sum;
      return sum+Number(meta.points||0);
    },0);
  }
  _rewardClaimInfo(reward,member){
    const cycle=reward.cycle||"balance",key=this._periodKey(cycle);
    const claims=(this._todoAll[member.id]||[]).filter(item=>{
      const meta=this._meta(item);
      if(meta?.kind!=="reward_claim"||meta.reward_id!==reward.id||meta.member_id!==member.id)return false;
      return cycle==="balance"||meta.period_key===key;
    });
    const pending=claims.find(item=>item.status!=="completed");
    if(pending)return {state:"pending",meta:this._meta(pending)||{},item:pending};
    const completed=cycle!=="balance"?claims.find(item=>item.status==="completed"):null;
    if(completed)return {state:"claimed",meta:this._meta(completed)||{},item:completed};
    return {state:"",meta:{},item:null};
  }
  _rewardClaimState(reward,member){return this._rewardClaimInfo(reward,member).state;}
  _rewardClaimed(reward,member){return this._rewardClaimState(reward,member)==="claimed";}
  _rewardReady(reward,member){
    const cycle=reward.cycle||"balance",cost=Number(reward.cost||0),score=cycle==="balance"?this._points(member):this._periodPoints(member,cycle),claim=this._rewardClaimInfo(reward,member),state=claim.state;
    return {cycle,cost,score,state,claim:claim.meta,ready:score>=cost&&state!=="claimed"&&state!=="pending"};
  }
  _memberRewards(member){
    return (this._config.rewards||[]).filter(r=>!r.member_id||r.member_id===member.id).map(r=>({reward:r,...this._rewardReady(r,member)})).filter(x=>x.ready||x.state==="pending");
  }
  _wheelOptions(reward){return (reward?.wheel_options||[]).filter(x=>String(x?.title||"").trim());}
  _wheelGradient(reward){
    const options=this._wheelOptions(reward),colors=["#2E6CA5","#8B5CF6","#43A66B","#E3A72F","#E6784F","#D94B4B","#06B6D4","#65758B"];
    if(!options.length)return "#E9EEF3";
    const step=100/options.length;
    return `conic-gradient(from -90deg,${options.map((_,i)=>`${colors[i%colors.length]} ${(i*step).toFixed(3)}% ${((i+1)*step).toFixed(3)}%`).join(",")})`;
  }
  _pickWheelOption(reward){
    const options=this._wheelOptions(reward);if(!options.length)return null;
    let n;
    try{const a=new Uint32Array(1);crypto.getRandomValues(a);n=a[0]%options.length}catch{n=Math.floor(Math.random()*options.length)}
    return {option:options[n],index:n};
  }
  _openWheel(reward,member){
    const info=this._rewardReady(reward,member),options=this._wheelOptions(reward);
    if(!info.ready||options.length<2)return;
    const targets=this._config.push_targets||[];
    if(this._config.push_reward_requests===false||!targets.length){
      alert("Er is nog geen ouderapparaat ingesteld voor goedkeuring. Kies dit in Family Hub → Instellingen → Pushberichten.");
      return;
    }
    this._modal={kind:"wheel",title:reward.title,reward,member,cost:info.cost,spinning:false,result:"",resultIndex:-1,rotation:0};
    this._render();
  }
  async _startWheelSpin(){
    const m=this._modal;if(!m||m.kind!=="wheel"||m.spinning||m.result)return;
    const reward=m.reward,member=m.member,pick=this._pickWheelOption(reward);if(!pick||!member?.todo)return;
    const requestId=(crypto?.randomUUID?.()||(`${Date.now().toString(36)}_${Math.random().toString(36).slice(2,9)}`)).replace(/[^a-zA-Z0-9_-]/g,"").slice(0,48);
    const meta={kind:"reward_claim",request_id:requestId,reward_id:reward.id,reward_title:reward.title,reward_type:"wheel",wheel_result:pick.option.title,wheel_index:pick.index,member_id:member.id,period_key:"balance",cycle:"balance",date:this._dateISO(new Date()),points:0,cost:Number(reward.cost||0)};
    m.spinning=true;m.result=pick.option.title;m.resultIndex=pick.index;
    const count=this._wheelOptions(reward).length,center=(pick.index+.5)*(360/count);
    m.rotation=5*360+(360-center);
    await this._hass.callService("todo","add_item",{item:"Radbeloning aanvragen: "+reward.title+" — "+pick.option.title,description:"FH_META:"+JSON.stringify(meta),due_date:this._dateISO(new Date())},{entity_id:member.todo});
    this._render();
    clearTimeout(this._wheelTimer);
    this._wheelTimer=setTimeout(async()=>{if(this._modal?.kind==="wheel"){this._modal.spinning=false;this._render();await this._load()}},4200);
  }
  _weather(){const s=this._config.weather&&this._hass?.states?.[this._config.weather];if(!s)return "";const temp=s.attributes?.temperature;return `<div class="weather"><ha-icon icon="mdi:weather-partly-cloudy"></ha-icon><span>${this._esc(temp==null?s.state:temp+"°")}</span></div>`;}

  _meta(item){
    const d=String(item?.description||"");
    if(!d.startsWith("FH_META:"))return null;
    try{return JSON.parse(d.slice(8))}catch{return null}
  }
  _mealMeta(item){
    const d=String(item?.description||"");
    if(!d.startsWith("FH_MEAL:"))return {ingredients:[]};
    try{return JSON.parse(d.slice(8))}catch{return {ingredients:[]}}
  }

  async _award(entity,points){
    points=Number(points||0);if(!entity||!points)return;
    const current=Math.max(0,Number(this._hass?.states?.[entity]?.state||0)||0);
    await this._hass.callService("input_number","set_value",{value:current+points},{entity_id:entity});
  }
  async _setPoints(entity,value){if(!entity)return;await this._hass.callService("input_number","set_value",{value:Math.max(0,Number(value)||0)},{entity_id:entity});}
  async _complete(entity,item){
    if(!entity||!item)return;
    const meta=this._meta(item);
    await this._hass.callService("todo","update_item",{item:item.uid||item.summary,status:"completed",...(["routine_step","smart_task","manual_task"].includes(meta?.kind)?{description:"FH_META:"+JSON.stringify({...meta,points:0,progress_version:1})}:{})},{entity_id:entity});
    if(!["routine_step","smart_task","manual_task"].includes(meta?.kind)&&meta?.points&&meta?.points_entity)await this._award(meta.points_entity,meta.points);
    await this._load();
  }
  async _toggleTodo(entity,item){
    if(!entity||!item)return;
    const meta=this._meta(item),completed=item.status==="completed",next=completed?"needs_action":"completed";
    if(["routine_step","smart_task","manual_task"].includes(meta?.kind)){
      const id=String(item.uid||item.summary),key=entity+'|'+id;this._taskMutations??=new Map();
      if(this._taskMutations.has(key))return this._taskMutations.get(key).promise;
      const before={status:item.status,description:item.description},description="FH_META:"+JSON.stringify({...meta,points:0,progress_version:1});
      const record={entity,id,status:next,description,active:true,epoch:this._todoEpoch=(this._todoEpoch||0)+1};
      this._taskMutations.set(key,record);this._taskHistory??=new Map();this._taskHistory.set(key,record);
      const apply=(status,text)=>{item.status=status;item.description=text;for(const rows of [...Object.values(this._todoAll||{}),...Object.values(this._todos||{}),...Object.values(this._routineTodos||{})])for(const row of rows||[])if(String(row.uid||row.summary)===id){row.status=status;row.description=text}};
      apply(next,description);this._render();
      record.promise=(async()=>{
        try{await this._hass.callService("todo","update_item",{item:item.uid||item.summary,status:next,description},{entity_id:entity});this._progressAt=0;this._queueHubUpdate?.('progress');}
        catch(error){record.status=before.status;record.description=before.description;apply(before.status,before.description);throw error;}
        finally{record.active=false;record.epoch=this._todoEpoch=(this._todoEpoch||0)+1;this._taskMutations.delete(key);this._render();}
      })();return record.promise;
    }
    await this._hass.callService("todo","update_item",{item:item.uid||item.summary,status:next},{entity_id:entity});
    if(!["routine_step","smart_task","manual_task"].includes(meta?.kind)&&meta?.points&&meta?.points_entity){
      const current=Math.max(0,Number(this._hass?.states?.[meta.points_entity]?.state||0)||0);
      await this._setPoints(meta.points_entity,completed?Math.max(0,current-Number(meta.points||0)):current+Number(meta.points||0));
    }
    await this._load();
  }
  async _addTodo(entity,summary,description="",dueDate="",dueTime=""){
    if(!entity||!summary)return;
    const data={item:summary};if(description)data.description=description;if(dueDate&&dueTime)data.due_datetime=`${dueDate} ${dueTime}:00`;else if(dueDate)data.due_date=dueDate;
    await this._hass.callService("todo","add_item",data,{entity_id:entity});await this._load();
  }
  async _addEvent(entity,summary,date,time,allDay){
    if(!entity||!summary||!date)return;const data={summary};
    if(allDay){data.start_date=date;const e=new Date(date+"T00:00:00");e.setDate(e.getDate()+1);data.end_date=this._dateISO(e)}
    else{const s=new Date(date+"T"+(time||"18:00")),e=new Date(s);e.setHours(e.getHours()+1);data.start_date_time=s.toISOString();data.end_date_time=e.toISOString()}
    await this._hass.callService("calendar","create_event",data,{entity_id:entity});await this._load();
  }
  async _redeem(reward,member){
    if(reward?.reward_type==="wheel"){this._openWheel(reward,member);return}
    const info=this._rewardReady(reward,member);
    if(!member?.todo||!info.ready)return;
    const targets=this._config.push_targets||[];
    if(this._config.push_reward_requests===false||!targets.length){
      alert("Er is nog geen ouderapparaat ingesteld voor goedkeuring. Kies dit in Family Hub → Instellingen → Meldingen.");
      return;
    }
    if(!confirm(`${member.name}: ‘${reward.title}’ aanvragen voor ${info.cost} punten?

Een ouder krijgt een pushbericht met Akkoord of Afwijzen.`))return;
    const requestId=(crypto?.randomUUID?.()||(`${Date.now().toString(36)}_${Math.random().toString(36).slice(2,9)}`)).replace(/[^a-zA-Z0-9_-]/g,"").slice(0,48);
    const meta={kind:"reward_claim",request_id:requestId,reward_id:reward.id,reward_title:reward.title,member_id:member.id,period_key:this._periodKey(info.cycle),cycle:info.cycle,date:this._dateISO(new Date()),points:0,cost:info.cost};
    await this._hass.callService("todo","add_item",{item:"Beloning aanvragen: "+reward.title,description:"FH_META:"+JSON.stringify(meta),due_date:this._dateISO(new Date())},{entity_id:member.todo});
    await this._load();
    setTimeout(()=>this._load(),1800);
  }

  _open(kind,opts={}){
    const members=this._config.members||[];
    if(kind==="event")this._modal={kind,title:"Nieuwe afspraak",date:opts.date||this._dateISO(new Date()),choices:members.filter(m=>m.calendar)};
    else if(kind==="task")this._modal={kind,title:"Nieuwe taak",choices:members.filter(m=>m.todo),memberId:opts.memberId||""};
    else if(kind==="list")this._modal={kind,title:"Item toevoegen",listId:opts.listId};
    else if(kind==="meal")this._modal={kind,title:"Maaltijd plannen",date:opts.date||this._dateISO(new Date())};
    else if(kind==="taskDetail"){const item=this._findTodoItem(opts.itemId);this._modal={kind,title:item?.summary||"Taak",entity:opts.entity,itemId:opts.itemId,memberId:opts.memberId||this._meta(item)?.member_id||""}}
    else if(kind==="eventDetail"){
      const member=this._member(opts.memberId),day=this._dateValue(opts.start),match=this._eventsForDay(day,opts.memberId).find(x=>String(x.event.start||"")===String(opts.start||"")&&String(x.event.summary||"")===String(opts.summary||""));
      this._modal={kind,title:match?.event?.summary||opts.summary||"Afspraak",memberId:opts.memberId,event:match?.event||{summary:opts.summary,start:opts.start},member};
    }
    this._render();
  }

  _modalHtml(){
    const m=this._modal;if(!m)return "";let body="",footer='<button id="fh-save" class="save">Opslaan</button>';
    if(m.kind==="event")body=`<label>Voor<select id="fh-who">${m.choices.map(x=>`<option value="${this._esc(x.calendar)}">${this._esc(x.name)}</option>`).join("")}</select></label><label>Afspraak<input id="fh-summary" type="text"></label><div class="modal-row"><label>Datum<input id="fh-date" type="date" value="${this._esc(m.date)}"></label><label>Tijd<input id="fh-time" type="time" value="18:00"></label></div><label class="check"><input id="fh-all" type="checkbox"> Hele dag</label>`;
    else if(m.kind==="task")body=`<label>Voor<select id="fh-who">${m.choices.map(x=>`<option value="${this._esc(x.todo)}" ${x.id===m.memberId?"selected":""}>${this._esc(x.name)}</option>`).join("")}</select></label><label>Taak<input id="fh-summary" type="text"></label><div class="modal-row"><label>Datum<input id="fh-date" type="date" value="${this._dateISO(new Date())}"></label></div>`;
    else if(m.kind==="list")body=`<label>Item<input id="fh-summary" type="text"></label>`;
    else if(m.kind==="meal")body=`<label>Maaltijd<input id="fh-summary" type="text" placeholder="Bijv. pasta pesto"></label><label>Datum<input id="fh-date" type="date" value="${this._esc(m.date)}"></label><label>Ingrediënten<textarea id="fh-ingredients" rows="7" placeholder="Pasta\nPesto\nTomaat"></textarea></label>`;
    else if(m.kind==="wheel"){
      const options=this._wheelOptions(m.reward),gradient=this._wheelGradient(m.reward);
      body=`<div class="wheel-modal-body">
        <div class="wheel-stage"><div class="wheel-pointer">▼</div><div class="reward-wheel ${m.spinning?"spinning":""}" style="background:${gradient};--wheel-spin:${Number(m.rotation||0)}deg"><div class="wheel-center">🎡</div></div></div>
        <div class="wheel-option-list">${options.map((x,i)=>`<span class="${m.resultIndex===i&&!m.spinning?"winner":""}"><i>${i+1}</i>${this._esc(x.title)}</span>`).join("")}</div>
        ${m.result&&!m.spinning?`<div class="wheel-result"><small>Het rad koos</small><strong>${this._esc(m.result)}</strong><span>De aanvraag is naar de ouder gestuurd voor goedkeuring.</span></div>`:`<div class="wheel-explain"><strong>${Number(m.cost||0)} ★</strong><span>${m.spinning?"Het rad draait…":"Druk op de knop en ontdek je beloning!"}</span></div>`}
      </div>`;
      footer=m.result&&!m.spinning?'<button id="fh-close-detail" class="save">Klaar</button>':`<button id="fh-wheel-spin" class="save wheel-spin-button" ${m.spinning?"disabled":""}>${m.spinning?"Draaien…":"Draai het rad 🎡"}</button>`;
    }
    else if(m.kind==="taskDetail"){
      const item=this._findTodoItem(m.itemId),meta=this._meta(item),member=this._member(m.memberId),done=item?.status==="completed";
      body=`<div class="detail-card"><div class="detail-icon">${done?"✓":"○"}</div><div><small>${member?this._esc(member.name):"Taak"}</small><h3>${this._esc(item?.summary||m.title)}</h3><p>${this._itemDate(item)?this._esc(this._itemDate(item)):"Geen datum"}${Number(meta?.points||0)?` · ${Number(meta.points)} punten`:""}</p></div></div>`;
      footer=`<button id="fh-task-toggle" class="save ${done?"secondary-action":""}">${done?"Weer openzetten":"Markeer als gedaan"}</button>${member?`<button id="fh-detail-profile" class="detail-secondary">Naar ${this._esc(member.name)}</button>`:""}`;
    }else if(m.kind==="eventDetail"){
      const ev=m.event||{},member=m.member,kind=ev._fhKind==="routine"?"Routine":ev._fhKind==="task"?"Terugkerende taak":"Afspraak";
      body=`<div class="detail-card event-detail"><div class="detail-icon">🗓</div><div><small>${this._esc(kind)} · ${member?this._esc(member.name):""}</small><h3>${this._esc(ev.summary||m.title)}</h3><p>${this._esc(this._time(ev))} · ${this._esc(this._dateValue(ev.start).toLocaleDateString("nl-NL",{weekday:"long",day:"numeric",month:"long"}))}</p></div></div>`;
      footer=member?`<button id="fh-detail-profile" class="save">Naar ${this._esc(member.name)}</button>`:'<button id="fh-close-detail" class="save">Sluiten</button>';
    }
    return `<div class="modal-wrap"><div class="modal ${m.kind==="wheel"?"reward-wheel-modal":""}"><div class="modal-head"><div><small>VANDEREIJT.COM FAMILY HUB</small><strong>${this._esc(m.title)}</strong></div><button id="fh-close" ${m.kind==="wheel"&&m.spinning?"disabled":""}>×</button></div>${body}<div class="modal-actions">${footer}</div></div></div>`;
  }

  _navigation(){
    const items=(this._config.navigation||[]).filter(x=>x.enabled!==false);
    const homeAssistant=this._config.fullscreen_mode?`<button class="ha-return" data-ha-overview title="Terug naar Home Assistant"><ha-icon icon="mdi:home-assistant"></ha-icon><span>Home Assistant</span></button>`:"";
    const members=this._config.members||[];
    const familyPicker=this._familyPicker?`<div class="family-quick-picker" aria-label="Kies een gezinslid">
      ${members.map((m,i)=>`<button type="button" data-family-member="${this._esc(m.id)}" style="--member:${this._esc(m.color||"#607d8b")};--delay:${i*35}ms">${this._avatar(m,"small")}<span>${this._esc(m.name)}</span></button>`).join("")}
      <button type="button" class="family-overview" data-family-overview style="--delay:${members.length*35}ms"><span class="family-overview-icon"><ha-icon icon="mdi:account-group"></ha-icon></span><span>Overzicht</span></button>
    </div>`:"";
    return `<div class="navigation-wrap">${this._legendForScreen()?this._memberLegend():""}${familyPicker}<nav class="bottom-nav">${items.map(n=>n.id==="profiles"
      ?`<button class="${this._screen==="profiles"||this._screen==="profile"?"active":""}" data-family-picker aria-expanded="${this._familyPicker?"true":"false"}"><ha-icon icon="${this._esc(n.icon||"mdi:account-group")}"></ha-icon><span>${this._esc(n.label||"Gezin")}</span></button>`
      :`<button class="${this._screen===n.id?"active":""}" data-screen="${this._esc(n.id)}"><ha-icon icon="${this._esc(n.icon||"mdi:circle")}"></ha-icon><span>${this._esc(n.label||n.id)}</span></button>`).join("")}${homeAssistant}</nav></div>`;
  }

  _header(){
    const now=new Date();
    return `<header class="hub-header"><div class="brand"><strong>VANDEREIJT.COM</strong><span>Family Hub</span><small>${this._esc(this._config.subtitle||"for Home Assistant")}</small></div><div class="clock"><div>${now.toLocaleDateString("nl-NL",{weekday:"long",day:"numeric",month:"long"})}</div><b>${now.toLocaleTimeString("nl-NL",{hour:"2-digit",minute:"2-digit"})}</b></div>${this._weather()}</header>`;
  }

  _section(title,content,extra="",target=""){const heading=target?`<button class="section-link" data-screen="${this._esc(target)}"><h2>${this._esc(title)}</h2><span>›</span></button>`:`<div><h2>${this._esc(title)}</h2></div>`;return `<section class="panel-block"><div class="block-head">${heading}${extra}</div>${content}</section>`;}
  _todayAgenda(){
    const ev=this._eventsForDay(new Date());
    const html=ev.length?ev.slice(0,8).map(x=>`<button class="agenda-row agenda-click" data-event-detail data-event-member="${this._esc(x.member.id)}" data-event-start="${this._esc(x.event.start||"")}" data-event-summary="${this._esc(x.event.summary||"")}" style="--member:${x.member.color}"><time>${this._esc(this._time(x.event))}</time><div><strong>${this._esc(x.event.summary||"Afspraak")}</strong><span>${this._esc(x.member.name)}${x.event._fhSynthetic?" · Family Hub":""}</span></div><b>›</b></button>`).join(""):'<div class="empty">Geen afspraken vandaag.</div>';
    return this._section("Vandaag",html,"","calendar");
  }
  _taskSection(){
    let rows="";
    for(const m of (this._config.members||[]).filter(m=>this._memberVisible(m))){
      const items=this._regularTodos(m).slice(0,4),routineGroups=this._routineTodoGroups(m);
      const routineHint=routineGroups.length?`<button class="routine-hint" data-screen="routines"><ha-icon icon="mdi:progress-check"></ha-icon><span>${routineGroups.length} routine${routineGroups.length===1?"":"s"} vandaag</span><b>›</b></button>`:"";
      rows+=`<div class="person-mini"><button class="person-title person-link" data-profile="${this._esc(m.id)}">${this._avatar(m,"tiny")}<strong>${this._esc(m.name)}</strong><span>${this._points(m)} ★</span><b>›</b></button>${items.length?items.map(it=>this._taskRow(m.todo,it,m.id)).join(""):""}${routineHint}${!items.length&&!routineGroups.length?'<div class="empty small">Geen taken vandaag</div>':""}</div>`;
    }
    return this._section("Taken",'<div class="hub-task-columns" data-layout="'+this._taskGridLayout()+'">'+rows+'</div>','<button class="mini" data-add-task>＋</button>',"tasks");
  }
  _itemDate(item){const meta=this._meta(item);return String(meta?.date||item?.due||item?.due_date||item?.due_datetime||"").slice(0,10)}
  _taskRow(entity,item,memberId=""){
    const meta=this._meta(item),points=Number(meta?.points||0),completed=item.status==="completed",id=item.uid||item.summary,mid=memberId||meta?.member_id||"";
    return `<div class="check-row ${completed?"completed":""}"><button class="task-toggle box" data-toggle-task-entity="${this._esc(entity)}" data-toggle-task-id="${this._esc(id)}" title="${completed?"Terugzetten":"Afronden"}">${completed?"✓":""}</button><button class="task-open" data-task-detail data-task-entity="${this._esc(entity)}" data-task-id="${this._esc(id)}" data-task-member="${this._esc(mid)}"><span>${this._esc(item.summary||"Taak")}</span>${completed?"<small>Afgerond · klik om te bekijken</small>":""}</button>${points?`<em>${completed?"":"+"}${points} ★</em>`:""}<span class="row-arrow">›</span></div>`;
  }
  _regularTodos(m){
    const today=this._dateISO(new Date()),all=this._todoAll[m.id]||this._todos[m.id]||[];
    const visible=[],generated=new Map();
    for(const item of all){
      const meta=this._meta(item);
      if(meta?.kind==="routine_step"||meta?.kind==="reward_claim"||meta?.kind==="bonus_request")continue;
      if(meta?.kind==="smart_task"){
        const task=(this._config.smart_tasks||[]).find(t=>t.id===meta.task_id);
        if(!task||task.enabled===false||meta.date!==today||meta.member_id!==m.id||!this._scheduledOn(task,today))continue;
        const assigned=["all","choice"].includes(task.assignment)||(task.member_ids?.length?task.member_ids:[task.member_id]).includes(m.id);
        if(!assigned)continue;
        const key=meta.task_id+':'+m.id+':'+today+(meta.round_id?':'+meta.round_id:''),previous=generated.get(key);
        // The server also treats a daily job as complete if any matching row is complete.
        if(!previous||item.status==="completed")generated.set(key,item);
      }else if(item.status!=="completed"||this._itemDate(item)===today)visible.push(item);
    }
    return [...visible,...generated.values()].sort((a,b)=>(a.status==="completed")-(b.status==="completed"));
  }
  _routineTodoGroups(m){
    const groups=new Map(),today=this._dateISO(new Date());
    for(const item of (this._todoAll[m.id]||[])){
      const meta=this._meta(item);
      if(meta?.kind!=="routine_step"||meta?.date!==today||meta.member_id&&meta.member_id!==m.id)continue;
      const configured=(this._config.routines||[]).find(r=>r.id===meta.routine_id);
      if(!configured||configured.enabled===false||!this._scheduledOn(configured,today)||!this._routineMemberIds(configured).includes(m.id))continue;
      const id=meta.routine_id||"routine",title=configured.title||meta.routine_title||"Routine";
      if(!groups.has(id))groups.set(id,{id,title,items:[]});
      groups.get(id).items.push(item);
    }
    return [...groups.values()].sort((a,b)=>{const rank={active:0,normal:1,upcoming:1,past:2},phase=id=>this._routinePhase((this._config.routines||[]).find(r=>r.id===id)||{});return rank[phase(a.id)]-rank[phase(b.id)]});
  }
  _routineTaskGroup(m,group){
    const done=group.items.filter(x=>x.status==="completed").length;
    return `<div class="routine-task-group"><button class="routine-task-head" data-screen="routines"><ha-icon icon="mdi:progress-check"></ha-icon><strong>${this._esc(group.title)}</strong><span>${done}/${group.items.length} klaar</span><b>›</b></button>${group.items.map(it=>this._taskRow(m.todo,it,m.id)).join("")}</div>`;
  }

  _routineSection(){
    const today=(new Date().getDay()+6)%7;
    const cards=[];
    for(const r of this._todayRoutines()){
      for(const m of this._routineMembers(r).filter(m=>this._memberVisible(m)))cards.push(this._routineCard(r,!r.end_time,m));
    }
    const html=cards.length?cards.join(""):'<div class="empty">Geen routines vandaag.</div>';
    return this._section("Routines",'<div class="hub-routine-columns" data-layout="'+this._routineGridLayout()+'">'+html+'</div>',"","routines").replace('class="panel-block"','class="panel-block routine-today-panel"');
  }
  _routineCard(r,compact=false,mOverride=null){
    const m=mOverride||this._routineMembers(r)[0]||null,items=this._routineItems(r,m);
    const total=(r.steps||[]).length||items.length,done=items.filter(x=>x.status==="completed").length,progress=total?Math.round(done/total*100):0;
    const entity=m?.todo||r.todo_entity||"";
    const top=compact?`<button class="routine-top routine-link" data-screen="routines">${m?this._avatar(m,"tiny"):""}<div><strong>${this._esc(r.title)}</strong><span>${this._esc(m?.name||"Gezin")} · ${this._esc((r.time||"")+(r.end_time?"–"+r.end_time:""))} · ${done}/${total}</span></div><b>${progress}%</b><i>›</i></button>`:`<div class="routine-top">${m?this._avatar(m,"tiny"):""}<div><strong>${this._esc(r.title)}</strong><span>${this._esc(m?.name||"Gezin")} · ${this._esc((r.time||"")+(r.end_time?"–"+r.end_time:""))} · ${done}/${total}</span></div><b>${progress}%</b></div>`;
    return `<article class="routine-card ${compact?"compact":""}" style="--member:${m?.color||this._config.accent_color}">${top}<div class="progress"><i style="width:${progress}%"></i></div>${compact?"":`<div class="routine-steps">${items.length?items.map(it=>this._taskRow(entity,it,m?.id||"")).join(""):'<div class="empty small">De stappen worden automatisch klaargezet.</div>'}</div>`}</article>`;
  }
  _mealSection(){
    const today=this._dateISO(new Date());const item=this._meals.find(x=>String(x.due||"").slice(0,10)===today);
    const html=item?`<button class="meal-today meal-link" data-screen="meals"><ha-icon icon="mdi:silverware-fork-knife"></ha-icon><div><small>Vanavond</small><strong>${this._esc(item.summary)}</strong></div><b>›</b></button>`:'<button class="empty-action" data-add-meal>＋ Maaltijd plannen</button>';
    return this._section("Eten",html,"","meals");
  }
  _notificationsSection(){
    const inactive=new Set(["off","closed","idle","home","0","unknown","unavailable","none",""]);
    const active=(this._config.notification_entities||[]).map(id=>this._hass?.states?.[id]).filter(s=>s&&!inactive.has(String(s.state).toLowerCase()));
    const html=active.length?active.slice(0,6).map(s=>`<button class="notice" data-more-info="${this._esc(s.entity_id)}"><ha-icon icon="${this._esc(s.attributes?.icon||"mdi:bell-outline")}"></ha-icon><div><strong>${this._esc(s.attributes?.friendly_name||s.entity_id)}</strong><span>${this._esc(s.state)}</span></div><b>›</b></button>`).join(""):'<div class="empty">Geen meldingen.</div>';
    return this._section("Meldingen",html,"","house");
  }
  _houseSection(){
    const ids=this._config.home_entities||[];
    const html=ids.length?`<div class="house-grid">${ids.slice(0,8).map(id=>{const s=this._hass?.states?.[id];return `<button class="house-tile" data-more-info="${this._esc(id)}"><ha-icon icon="${this._esc(s?.attributes?.icon||"mdi:home-outline")}"></ha-icon><span>${this._esc(s?.attributes?.friendly_name||id)}</span><strong>${this._esc(this._stateText(id))}</strong></button>`}).join("")}</div>`:'<div class="empty">Nog geen huis-entiteiten gekozen.</div>';
    return this._section("Huis",html,"","house");
  }
  _departuresSection(){
    const now=new Date();const cards=[];
    for(const {member,event} of this._eventsForDay(now)){
      if(this._allDay(event))continue;const start=this._dateValue(event.start),minutes=(start-now)/60000;if(minutes<0)continue;
      for(const rule of this._config.departure_rules||[]){
        if(!String(event.summary||"").toLowerCase().includes(String(rule.match||"").toLowerCase()))continue;
        if(minutes>Number(rule.lead_minutes||45))continue;
        const key=`fh_depart_${this._dateISO(now)}_${rule.id}_${event.summary}`;let state={};try{state=JSON.parse(localStorage.getItem(key)||"{}")}catch{}
        cards.push(`<article class="departure"><div class="departure-head"><ha-icon icon="${this._esc(rule.icon||"mdi:bag-personal")}"></ha-icon><div><small>${this._esc(member.name)} · over ${Math.max(0,Math.round(minutes))} min</small><strong>${this._esc(event.summary)}</strong></div></div><div class="departure-checks">${(rule.checklist||[]).map((x,i)=>`<button data-depart-key="${this._esc(key)}" data-depart-index="${i}" class="${state[i]?"checked":""}"><span>${state[i]?"✓":""}</span>${this._esc(x)}</button>`).join("")}</div></article>`);
      }
    }
    if(!cards.length)return "";
    return this._section("Klaar om te vertrekken?",cards.join(""));
  }

  _homeScreen(){
    const map={departures:()=>this._departuresSection(),today:()=>this._todayAgenda(),tasks:()=>this._taskSection(),routines:()=>this._routineSection(),meals:()=>this._mealSection(),notifications:()=>this._notificationsSection(),house_status:()=>this._houseSection()};
    const sections=[...(this._config.home_sections||[])],active=this._todayRoutines().some(r=>this._routinePhase(r)==="active"&&this._routineMembers(r).some(m=>this._memberVisible(m)));
    if(active&&sections.includes("routines")){sections.splice(sections.indexOf("routines"),1);sections.unshift("routines");}
    return `<div class="home-grid">${sections.map(id=>map[id]?.()||"").join("")}</div>`;
  }

  _calendarScreen(){
    const days=this._days(),today=new Date(),first=days[0],last=days[6];
    return `<section class="screen-card calendar-screen"><div class="screen-title"><div><small>GEZINSAGENDA</small><h1>${first.toLocaleDateString("nl-NL",{day:"numeric",month:"short"})} – ${last.toLocaleDateString("nl-NL",{day:"numeric",month:"short",year:"numeric"})}</h1></div><div><button data-calendar-refresh title="Agenda's nu vernieuwen">${this._calendarRefreshing?"↻…":"↻"}</button><button data-week-prev>‹</button><button data-week-today>Vandaag</button><button data-week-next>›</button></div></div><div class="week-head">${days.map(d=>`<button class="${this._sameDay(d,today)?"today":""}" data-add-event-date="${this._dateISO(d)}"><span>${d.toLocaleDateString("nl-NL",{weekday:"short"})}</span><b>${d.getDate()}</b></button>`).join("")}</div><div class="week-grid">${days.map(d=>{const ev=this._eventsForDay(d);return `<div class="day-col ${this._sameDay(d,today)?"today":""}">${ev.length?ev.map(x=>`<button class="event event-click ${x.event._fhSynthetic?"family-generated":""}" data-event-detail data-event-member="${this._esc(x.member.id)}" data-event-start="${this._esc(x.event.start||"")}" data-event-summary="${this._esc(x.event.summary||"")}" style="--member:${x.member.color}"><small>${this._esc(this._time(x.event))}</small><strong>${this._esc(x.event.summary||"Afspraak")}</strong><span>${this._esc(x.member.name)}</span>${x.event._fhSynthetic?`<em>${x.event._fhKind==="routine"?"Routine":"Taak"}</em>`:""}</button>`).join(""):`<button class="day-empty" data-add-event-date="${this._dateISO(d)}">＋<span>Afspraak</span></button>`}</div>`}).join("")}</div></section>`;
  }

  _tasksScreen(){
    return `<div class="screen-heading"><div><small>TAKEN</small><h1>Wat moet er gebeuren?</h1></div><button class="primary-btn" data-add-task>＋ Taak</button></div><div class="member-columns">${(this._config.members||[]).filter(m=>this._memberVisible(m)).map(m=>{const normal=this._regularTodos(m),groups=this._routineTodoGroups(m);return `<section class="member-column" style="--member:${m.color}"><div class="member-column-head"><button class="member-link" data-profile="${this._esc(m.id)}">${this._avatar(m)}<div><strong>${this._esc(m.name)}</strong><span>${this._points(m)} punten</span></div><b>›</b></button><button class="member-add" data-add-task-member="${this._esc(m.id)}">＋</button></div>${normal.map(it=>this._taskRow(m.todo,it,m.id)).join("")}${groups.map(g=>this._routineTaskGroup(m,g)).join("")}${!normal.length&&!groups.length?'<div class="empty">Alles gedaan 🎉</div>':""}</section>`}).join("")}</div>`;
  }

  _routinesScreen(){
    const cards=[];
    for(const r of this._todayRoutines()){
      for(const m of this._routineMembers(r).filter(m=>this._memberVisible(m)))cards.push(this._routineCard(r,false,m));
    }
    return `<div class="screen-heading"><div><small>ROUTINES</small><h1>Stap voor stap</h1></div></div><div class="routine-grid">${cards.length?cards.join(""):'<div class="empty big">Geen routines voor vandaag.</div>'}</div>`;
  }

  _listsScreen(){
    const lists=this._config.lists||[];return `<div class="screen-heading"><div><small>LIJSTJES</small><h1>Alles op een rij</h1></div></div><div class="list-grid">${lists.length?lists.map(l=>`<section class="list-card" style="--list:${l.color||this._config.accent_color}"><div class="list-head"><div><ha-icon icon="${this._esc(l.icon||"mdi:format-list-checks")}"></ha-icon><strong>${this._esc(l.title)}</strong></div><button data-add-list-item="${this._esc(l.id)}">＋</button></div>${(this._listTodos[l.id]||[]).length?(this._listTodos[l.id]||[]).map(it=>`<button class="list-row ${it.status==="completed"?"completed":""}" aria-pressed="${it.status==="completed"}" data-complete-list="${this._esc(l.id)}" data-complete-id="${this._esc(it.uid||it.summary)}"><span class="box">${it.status==="completed"?"✓":""}</span><span>${this._esc(it.summary)}</span></button>`).join(""):'<div class="empty">Lijst is leeg</div>'}</section>`).join(""):'<div class="empty big">Voeg lijstjes toe in de Family Hub App.</div>'}</div>`;
  }

  _mealsScreen(){
    const days=this._days();
    return `<div class="screen-heading"><div><small>MAALTIJDEN</small><h1>Wat eten we?</h1></div><button class="primary-btn" data-add-meal>＋ Maaltijd</button></div><div class="meal-grid">${days.map(d=>{const iso=this._dateISO(d),item=this._meals.find(x=>String(x.due||"").slice(0,10)===iso),meta=item?this._mealMeta(item):{ingredients:[]};return `<article class="meal-card ${this._sameDay(d,new Date())?"today":""}"><small>${d.toLocaleDateString("nl-NL",{weekday:"long",day:"numeric"})}</small>${item?`<strong>${this._esc(item.summary)}</strong>${meta.ingredients?.length?`<span>${meta.ingredients.length} ingrediënten</span><button data-meal-shopping="${this._esc(item.uid||item.summary)}">Naar boodschappen</button>`:""}`:`<button class="meal-empty" data-add-meal-date="${iso}">＋ Plannen</button>`}</article>`}).join("")}</div><section class="shopping-preview"><div class="block-head"><h2>Boodschappen</h2><button class="mini" data-add-list-item="shopping">＋</button></div>${this._shopping.length?this._shopping.slice(0,12).map(it=>`<button class="list-row" data-complete-shopping="${this._esc(it.uid||it.summary)}"><span class="box">✓</span><span>${this._esc(it.summary)}</span></button>`).join(""):'<div class="empty">Boodschappenlijst is leeg.</div>'}</section>`;
  }

  _rewardsScreen(){
    const members=(this._config.members||[]).filter(m=>(m.role==="child"||m.points_entity)&&this._memberVisible(m)),rewards=this._config.rewards||[],labels={balance:"Doorlopend",daily:"Vandaag",weekly:"Deze week",monthly:"Deze maand"};
    return `<div class="screen-heading"><div><small>PUNTEN & BELONINGEN</small><h1>Sparen voor iets leuks</h1></div></div><div class="points-strip">${members.map(m=>`<button data-profile="${this._esc(m.id)}" style="--member:${m.color}">${this._avatar(m,"small")}<span>${this._esc(m.name)}</span><span class="points-today"><strong>${this._periodPoints(m,"daily")} ★</strong><small>vandaag</small></span></button>`).join("")}</div><div class="reward-grid">${rewards.length?rewards.map(r=>{const isWheel=r.reward_type==="wheel",cycle=r.cycle||"balance",cost=Number(r.cost||0);return `<article class="reward-card ${isWheel?"wheel-card":""}"><ha-icon icon="${this._esc(r.icon||(isWheel?"mdi:ferris-wheel":"mdi:gift"))}"></ha-icon><strong>${this._esc(r.title)}</strong><span>${cost} ★</span><small class="reward-period">${isWheel?"Beloningsrad · "+(r.wheel_options||[]).length+" vakken":labels[cycle]||labels.balance}</small><div class="reward-people">${members.filter(m=>!r.member_id||r.member_id===m.id).map(m=>{const info=this._rewardReady(r,m),claimed=info.state==="claimed",pending=info.state==="pending",ready=info.ready,won=info.claim?.wheel_result;return `<button class="${claimed?"claimed":pending?"pending":ready?"ready":""}" data-redeem="${this._esc(r.id)}" data-redeem-member="${this._esc(m.id)}" ${!ready?"disabled":""}><span>${this._esc(m.name)}</span><strong>${claimed?"Behaald ✓":pending?(won?"🎡 "+this._esc(won):"Wacht op akkoord…"):ready&&isWheel?"Draai het rad":info.score+"/"+cost+" ★"}</strong></button>`}).join("")}</div></article>`}).join(""):'<div class="empty big">Maak beloningen aan in de Family Hub App.</div>'}</div>`;
  }

  _profilesScreen(){return `<div class="screen-heading"><div><small>GEZIN</small><h1>Iedereen in beeld</h1></div></div><div class="profile-grid">${(this._config.members||[]).filter(m=>this._memberVisible(m)).map(m=>{const s=this._personState(m);return `<button class="profile-card" data-profile="${this._esc(m.id)}" style="--member:${m.color}">${this._avatar(m,"large")}<strong>${this._esc(m.name)}</strong><span>${s?.state==="home"?"Thuis":s?.state||""}</span><b>${this._points(m)} ★</b></button>`}).join("")}</div>`;}

  _profileScreen(){
    const m=this._member(this._profileId);if(!m){this._screen="profiles";return this._profilesScreen();}
    const ev=this._eventsForDay(new Date(),m.id),normal=this._regularTodos(m),groups=this._routineTodoGroups(m),routines=this._todayRoutines().filter(r=>this._routineMemberIds(r).includes(m.id)),memberRewards=this._memberRewards(m);
    const rewardPanel=memberRewards.length?`<section class="panel-block profile-rewards"><div class="block-head"><button class="section-link" data-screen="rewards"><h2>Mijn beloningen</h2><span>›</span></button></div><div class="profile-reward-list">${memberRewards.map(x=>{const isWheel=x.reward.reward_type==="wheel",won=x.claim?.wheel_result;return `<button class="profile-reward ${isWheel?"wheel-reward":""} ${x.state==="pending"?"pending":"ready"}" data-redeem="${this._esc(x.reward.id)}" data-redeem-member="${this._esc(m.id)}" ${x.state==="pending"?"disabled":""}><ha-icon icon="${this._esc(x.reward.icon||(isWheel?"mdi:ferris-wheel":"mdi:gift"))}"></ha-icon><div><strong>${this._esc(x.reward.title)}</strong><span>${x.state==="pending"?(won?"Gewonnen: "+this._esc(won)+" · wacht op ouder":"Aangevraagd · wacht op ouder"):(x.cost+" ★ · "+(isWheel?"rad klaar om te draaien":"klaar om te verzilveren"))}</span></div><b>${x.state==="pending"?"…":isWheel?"Draaien 🎡":"Verzilveren"}</b></button>`}).join("")}</div></section>`:"";
    return `<div class="profile-detail" style="--member:${m.color}"><div class="profile-hero"><button data-profile-back>‹</button>${this._avatar(m,"xlarge")}<div><small>${m.role==="child"?"KIND":"GEZINSLID"}</small><h1>${this._esc(m.name)}</h1><strong>${this._points(m)} ★</strong></div></div><div class="profile-columns"><section class="panel-block"><div class="block-head"><button class="section-link" data-screen="calendar"><h2>Vandaag</h2><span>›</span></button></div>${ev.length?ev.map(x=>`<button class="agenda-row agenda-click" data-event-detail data-event-member="${this._esc(m.id)}" data-event-start="${this._esc(x.event.start||"")}" data-event-summary="${this._esc(x.event.summary||"")}" style="--member:${m.color}"><time>${this._esc(this._time(x.event))}</time><div><strong>${this._esc(x.event.summary)}</strong></div><b>›</b></button>`).join(""):'<div class="empty">Geen afspraken.</div>'}</section><section class="panel-block"><div class="block-head"><button class="section-link" data-screen="tasks"><h2>Taken</h2><span>›</span></button><button class="mini" data-add-task-member="${this._esc(m.id)}">＋</button></div>${normal.map(it=>this._taskRow(m.todo,it,m.id)).join("")}${groups.map(g=>this._routineTaskGroup(m,g)).join("")}${!normal.length&&!groups.length?'<div class="empty">Alles gedaan.</div>':""}</section><section class="panel-block"><div class="block-head"><button class="section-link" data-screen="routines"><h2>Routines</h2><span>›</span></button></div>${routines.length?routines.map(r=>this._routineCard(r,true,m)).join(""):'<div class="empty">Geen routines.</div>'}</section>${rewardPanel}</div></div>`;
  }

  _houseScreen(){
    const ids=this._config.home_entities||[];
    return `<div class="screen-heading"><div><small>SLIM HUIS</small><h1>Thuis in één oogopslag</h1></div></div><div class="house-screen-grid">${ids.length?ids.map(id=>{const s=this._hass?.states?.[id];return `<button class="house-big" data-more-info="${this._esc(id)}"><ha-icon icon="${this._esc(s?.attributes?.icon||"mdi:home-outline")}"></ha-icon><div><small>${this._esc(s?.attributes?.friendly_name||id)}</small><strong>${this._esc(this._stateText(id))}</strong></div><b>›</b></button>`}).join(""):'<div class="empty big">Kies Home Assistant-entiteiten in de Family Hub App.</div>'}</div>${this._notificationsSection()}`;
  }

  _screenHtml(){
    let html;
    if(this._screen==="calendar")html=this._calendarScreen();
    else if(this._screen==="tasks")html=this._tasksScreen();
    else if(this._screen==="routines")html=this._routinesScreen();
    else if(this._screen==="lists")html=this._listsScreen();
    else if(this._screen==="meals")html=this._mealsScreen();
    else if(this._screen==="rewards")html=this._rewardsScreen();
    else if(this._screen==="profiles")html=this._profilesScreen();
    else if(this._screen==="profile")html=this._profileScreen();
    else if(this._screen==="house")html=this._houseScreen();
    else html=this._homeScreen();
    return html;
  }

  _screensaverHtml(){
    const sources=[...(this._config.photos||[])];if(this._config.background_url)sources.unshift(this._config.background_url);
    const idx=sources.length?Math.floor(Date.now()/30000)%sources.length:0,bg=sources[idx]||"";const now=new Date();
    return `<div class="screensaver" style="${this._fontSizeVars()};${bg?`background-image:linear-gradient(#0A162855,#0A162866),url('${this._esc(bg)}')`:""}"><div class="screensaver-brand">VANDEREIJT.COM <span>Family Hub</span></div>${this._config.idle_show_clock!==false?`<div class="screensaver-clock"><strong>${now.toLocaleTimeString("nl-NL",{hour:"2-digit",minute:"2-digit"})}</strong><span>${now.toLocaleDateString("nl-NL",{weekday:"long",day:"numeric",month:"long"})}</span></div>`:""}<small>Raak het scherm aan om Family Hub te openen</small></div>`;
  }

  _css(){return `
:host{display:block;font-family:Lato,Arial,sans-serif;--dark:#0A1628;--blue:#2E6CA5;--blue2:#23527D;--yellow:#FFDD00;--soft:#F6F8FA;--line:#DEE5EC;--muted:#6B7785}
ha-card{height:calc(100vh - var(--header-height,0px));min-height:650px;border-radius:0;overflow:hidden;background:#fff}ha-card.fullscreen{height:100vh;min-height:100vh}
.hub{height:100%;position:relative;display:flex;flex-direction:column;background:#F7F9FB;color:#111;overflow:hidden}.wall{position:absolute;inset:0;background:var(--wall) center/cover no-repeat;opacity:calc(1 - var(--overlay));pointer-events:none}.hub-header,.content,.bottom-nav{position:relative;z-index:1}
.hub-header{height:82px;flex:0 0 82px;background:rgba(10,22,40,.96);color:#fff;display:grid;grid-template-columns:1fr auto 1fr;align-items:center;padding:0 24px;border-bottom:4px solid var(--yellow)}.brand strong{display:block;color:var(--yellow);font-size:var(--fh-fs-12,12px);letter-spacing:.05em}.brand span{display:block;font-size:var(--fh-fs-18,18px);font-weight:900}.brand small{display:block;color:#ffffff99;font-size:var(--fh-fs-9,9px);margin-top:2px}.clock{text-align:center;text-transform:capitalize;font-size:var(--fh-fs-11,11px);color:#ffffffba}.clock b{display:block;font-size:var(--fh-fs-26,26px);color:#fff;margin-top:2px}.weather{justify-self:end;display:flex;gap:8px;align-items:center;font-weight:900}
.content{flex:1;min-height:0;overflow:auto;padding:18px 20px 16px;background:rgba(247,249,251,var(--overlay))}.member-filter{position:sticky;top:-18px;z-index:8;display:flex;align-items:center;gap:7px;flex-wrap:wrap;margin:-18px -20px 14px;padding:10px 20px;background:rgba(247,249,251,.96);backdrop-filter:blur(10px);border-bottom:1px solid #DEE5EC}.member-filter-label{font-size:var(--fh-fs-9,9px);font-weight:900;color:var(--muted);text-transform:uppercase;letter-spacing:.08em;margin-right:2px}.member-filter button{height:30px;border:1px solid var(--line);background:#fff;border-radius:999px;padding:0 10px;font-family:inherit;font-size:var(--fh-fs-10,10px);font-weight:800;color:var(--dark);cursor:pointer;display:inline-flex;align-items:center;gap:6px;transition:.15s ease}.member-filter button:hover{transform:translateY(-1px)}.member-filter-all.active{background:var(--dark);border-color:var(--dark);color:#fff}.member-filter-chip i{width:10px;height:10px;border-radius:50%;background:var(--member)}.member-filter-chip.active{border-color:var(--member);box-shadow:inset 0 -2px 0 var(--member)}.member-filter-chip.off{opacity:.38;filter:grayscale(.75)}.member-filter-chip.off span{text-decoration:line-through;text-decoration-thickness:1px}.home-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;align-items:start}.panel-block,.screen-card,.member-column,.list-card,.routine-card,.shopping-preview{background:#fff;border:1px solid var(--line);border-radius:16px;padding:15px;box-shadow:0 3px 18px #0A162808}.panel-block h2{font-size:var(--fh-fs-15,15px);margin:0;color:var(--dark)}.block-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}.mini{border:0;background:#E5EDF6;color:var(--blue2);width:31px;height:31px;border-radius:9px;font-weight:900;cursor:pointer}.empty{font-size:var(--fh-fs-10,10px);color:var(--muted);padding:9px 2px}.empty.small{padding:4px 0}.empty.big{background:#fff;border:1px dashed var(--line);border-radius:16px;padding:30px;text-align:center;grid-column:1/-1}.empty-action{width:100%;min-height:70px;border:1px dashed var(--line);background:#FAFBFC;border-radius:12px;color:var(--muted);cursor:pointer}
.agenda-row{display:grid;grid-template-columns:46px 1fr;gap:8px;border-left:4px solid var(--member);background:#F8FAFC;padding:8px;border-radius:9px;margin:6px 0}.agenda-row time{font-size:var(--fh-fs-9,9px);color:var(--muted);font-weight:900}.agenda-row strong{display:block;font-size:var(--fh-fs-11,11px)}.agenda-row span{display:block;font-size:var(--fh-fs-9,9px);color:var(--muted);margin-top:2px}.person-mini{border-top:1px solid #edf0f3;padding:9px 0}.person-mini:first-child{border-top:0}.person-title{display:flex;align-items:center;gap:6px;margin-bottom:4px}.person-title strong{font-size:var(--fh-fs-11,11px)}.person-title>span:last-child{margin-left:auto;color:var(--muted);font-size:var(--fh-fs-9,9px)}.avatar{width:34px;height:34px;border-radius:50%;display:grid;place-items:center;background:var(--member);color:#fff;font-weight:900;overflow:hidden;flex:0 0 auto}.avatar img{width:100%;height:100%;object-fit:cover}.avatar.tiny{width:24px;height:24px;font-size:var(--fh-fs-8,8px)}.avatar.small{width:38px;height:38px}.avatar.large{width:74px;height:74px;font-size:var(--fh-fs-24,24px)}.avatar.xlarge{width:92px;height:92px;font-size:var(--fh-fs-30,30px)}
.check-row,.list-row{width:100%;border:0;background:transparent;display:flex;align-items:center;gap:8px;text-align:left;padding:7px 3px;border-radius:8px;cursor:pointer;color:#111}.check-row:hover,.list-row:hover{background:#EEF3F7}.box{width:21px;height:21px;border:1.5px solid #CBD4DC;border-radius:6px;display:grid;place-items:center;color:#fff;flex:0 0 auto}.check-row:hover .box,.list-row:hover .box{background:var(--blue);border-color:var(--blue)}.check-row span:nth-child(2),.list-row span:nth-child(2){font-size:var(--fh-fs-10,10px);flex:1}.check-row em{font-style:normal;font-size:var(--fh-fs-9,9px);color:#B88400;font-weight:900}
.routine-hint{display:flex;align-items:center;gap:6px;background:#F0F5FA;color:var(--blue2);border-radius:8px;padding:6px 7px;margin-top:4px;font-size:var(--fh-fs-9,9px);font-weight:900}.routine-hint ha-icon{--mdc-icon-size:15px}.routine-task-group{margin-top:9px;border:1px solid #DDE6EE;border-radius:10px;padding:7px;background:#F8FAFC}.routine-task-head{display:flex;align-items:center;gap:6px;padding:2px 2px 6px;color:var(--blue2)}.routine-task-head ha-icon{--mdc-icon-size:16px}.routine-task-head strong{font-size:var(--fh-fs-10,10px);flex:1}.routine-task-head span{font-size:var(--fh-fs-8,8px);color:var(--muted)}
.routine-card{margin:7px 0;border-left:5px solid var(--member)}.routine-top{display:flex;align-items:center;gap:8px}.routine-top>div:nth-child(2){flex:1}.routine-top strong{display:block;font-size:var(--fh-fs-11,11px)}.routine-top span{display:block;font-size:var(--fh-fs-8,8px);color:var(--muted);margin-top:2px}.routine-top b{font-size:var(--fh-fs-10,10px);color:var(--member)}.progress{height:6px;border-radius:6px;background:#EDF1F4;margin-top:9px;overflow:hidden}.progress i{display:block;height:100%;background:var(--member);border-radius:6px}.routine-steps{margin-top:8px}.done-step{display:flex;gap:8px;padding:6px 3px;font-size:var(--fh-fs-10,10px);color:#83909A;text-decoration:line-through}.done-step span{color:#34A568;font-weight:900}.meal-today{display:flex;align-items:center;gap:11px;background:#FFF9DF;padding:11px;border-radius:12px}.meal-today ha-icon{color:#B88400}.meal-today small,.meal-today strong{display:block}.meal-today small{font-size:var(--fh-fs-8,8px);color:#8A7A41}.meal-today strong{font-size:var(--fh-fs-12,12px)}.notice{display:flex;gap:9px;align-items:center;padding:8px;background:#FFF3E7;border-radius:10px;margin:6px 0}.notice ha-icon{color:#D47B20}.notice strong,.notice span{display:block}.notice strong{font-size:var(--fh-fs-10,10px)}.notice span{font-size:var(--fh-fs-8,8px);color:var(--muted)}.house-grid{display:grid;grid-template-columns:1fr 1fr;gap:7px}.house-tile{background:#F5F7F9;border-radius:10px;padding:8px;display:grid;grid-template-columns:auto 1fr;gap:3px 7px}.house-tile ha-icon{grid-row:1/3;color:var(--blue)}.house-tile span{font-size:var(--fh-fs-8,8px);color:var(--muted)}.house-tile strong{font-size:var(--fh-fs-10,10px)}.departure{background:#EAF2FB;border-left:5px solid var(--blue);border-radius:12px;padding:11px;margin:6px 0}.departure-head{display:flex;align-items:center;gap:9px}.departure-head small,.departure-head strong{display:block}.departure-head small{font-size:var(--fh-fs-8,8px);color:var(--muted)}.departure-head strong{font-size:var(--fh-fs-11,11px)}.departure-checks{display:flex;gap:6px;flex-wrap:wrap;margin-top:9px}.departure-checks button{border:1px solid #C9D8E8;background:#fff;border-radius:9px;padding:6px 8px;font-size:var(--fh-fs-9,9px);cursor:pointer}.departure-checks button span{display:inline-grid;width:16px;height:16px;border:1px solid #B9C6D3;border-radius:5px;place-items:center;margin-right:5px}.departure-checks button.checked{opacity:.55;text-decoration:line-through}.departure-checks button.checked span{background:var(--blue);color:#fff}
.screen-heading,.screen-title{display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:14px}.screen-heading small,.screen-title small{font-size:var(--fh-fs-9,9px);letter-spacing:.12em;color:var(--blue);font-weight:900}.screen-heading h1,.screen-title h1{font-size:var(--fh-fs-24,24px);margin:4px 0 0;color:var(--dark)}.primary-btn{border:0;background:var(--blue);color:#fff;border-radius:11px;padding:10px 13px;font-weight:900;cursor:pointer}.screen-title button{border:0;background:#E9EEF3;border-radius:9px;padding:7px 10px;margin-left:4px;color:var(--dark);font-weight:900}
.calendar-screen{height:100%;display:flex;flex-direction:column}.week-head,.week-grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:7px}.week-head{height:58px}.week-head button{border:0;background:transparent;border-radius:11px}.week-head span{display:block;font-size:var(--fh-fs-9,9px);text-transform:uppercase;color:var(--muted)}.week-head b{display:block;font-size:var(--fh-fs-18,18px);margin-top:3px}.week-head .today{background:var(--blue);color:#fff}.week-head .today span{color:#fff}.week-grid{flex:1;min-height:0}.day-col{background:#F4F6F8;border:1px solid transparent;border-radius:12px;padding:6px;overflow:auto}.day-col.today{border-color:#2E6CA555}.event{background:#fff;border-left:4px solid var(--member);padding:7px;border-radius:8px;margin-bottom:6px}.event small,.event strong,.event span{display:block}.event small{font-size:var(--fh-fs-8,8px);color:var(--muted)}.event strong{font-size:var(--fh-fs-10,10px);margin-top:3px}.event span{font-size:var(--fh-fs-8,8px);color:var(--muted);margin-top:3px}.day-empty{width:100%;height:100%;min-height:100px;border:0;background:transparent;color:#97A2AD;cursor:pointer}.day-empty span{display:block;font-size:var(--fh-fs-8,8px);margin-top:4px}
.member-columns,.routine-grid,.list-grid,.reward-grid,.profile-grid,.house-screen-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.member-column{border-top:5px solid var(--member)}.member-column-head{display:flex;align-items:center;gap:8px;margin-bottom:10px}.member-column-head>div{flex:1}.member-column-head strong,.member-column-head span{display:block}.member-column-head strong{font-size:var(--fh-fs-12,12px)}.member-column-head span{font-size:var(--fh-fs-8,8px);color:var(--muted)}.member-column-head button,.list-head button{border:0;background:#E9EEF3;border-radius:8px;width:30px;height:30px}.routine-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.list-card{border-top:5px solid var(--list)}.list-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px}.list-head>div{display:flex;align-items:center;gap:7px}.list-head ha-icon{color:var(--list)}.list-head strong{font-size:var(--fh-fs-12,12px)}.meal-grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:8px}.meal-card{background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px;min-height:140px}.meal-card.today{border-color:var(--blue);box-shadow:0 0 0 2px #2E6CA515}.meal-card small,.meal-card strong,.meal-card span{display:block}.meal-card small{font-size:var(--fh-fs-9,9px);color:var(--muted);text-transform:capitalize}.meal-card strong{font-size:var(--fh-fs-12,12px);margin-top:10px}.meal-card span{font-size:var(--fh-fs-8,8px);color:var(--muted);margin-top:5px}.meal-card>button{margin-top:11px;border:0;background:#E9EEF3;border-radius:8px;padding:6px 7px;font-size:var(--fh-fs-8,8px)}.meal-empty{width:100%;height:90px;background:transparent!important;color:var(--muted)}.shopping-preview{margin-top:14px;max-width:600px}.points-strip{display:flex;gap:8px;overflow:auto;margin-bottom:14px}.points-strip button{border:0;background:#fff;border-bottom:4px solid var(--member);border-radius:13px;padding:8px 13px;display:flex;align-items:center;gap:7px}.points-strip span{font-size:var(--fh-fs-10,10px)}.points-strip strong{font-size:var(--fh-fs-11,11px);color:#B88400}.points-strip .points-today{display:flex;flex-direction:column;align-items:flex-start;gap:1px;line-height:1}.points-strip .points-today small{font-size:var(--fh-fs-7,7px);color:var(--muted);text-transform:uppercase;letter-spacing:.04em}.reward-card{text-align:center;background:#fff;border:1px solid var(--line);border-radius:16px;padding:18px}.reward-card>ha-icon{color:#D5A500;--mdc-icon-size:34px}.reward-card>strong,.reward-card>span{display:block}.reward-card>strong{font-size:var(--fh-fs-13,13px);margin-top:8px}.reward-card>span{font-size:var(--fh-fs-20,20px);font-weight:900;color:#B88400;margin:7px}.reward-card>div{display:flex;gap:5px;justify-content:center;flex-wrap:wrap}.reward-card button{border:0;border-radius:8px;padding:6px 8px;background:#E9EEF3;font-size:var(--fh-fs-8,8px)}.reward-card button.ready{background:#E8F6EE;color:#247849;box-shadow:inset 0 0 0 1px #BFE5CC}.reward-card button.pending{background:#FFF5D9;color:#8A6500}.profile-card{border:0;background:#fff;border-bottom:6px solid var(--member);border-radius:18px;padding:20px;display:flex;flex-direction:column;align-items:center;gap:7px;box-shadow:0 3px 18px #0A16280b}.profile-card strong{font-size:var(--fh-fs-15,15px)}.profile-card span{font-size:var(--fh-fs-9,9px);color:var(--muted)}.profile-card b{color:#B88400}.profile-hero{background:linear-gradient(135deg,var(--member),#0A1628);border-radius:18px;padding:20px;color:#fff;display:flex;align-items:center;gap:16px}.profile-hero>button{border:0;background:#ffffff20;color:#fff;border-radius:9px;width:34px;height:34px}.profile-hero small{font-size:var(--fh-fs-8,8px);letter-spacing:.1em}.profile-hero h1{margin:3px 0;font-size:var(--fh-fs-26,26px)}.profile-hero strong{color:#FFE55C}.profile-columns{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:12px}.profile-rewards{grid-column:1/-1}.profile-reward-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:8px}.profile-reward{border:1px solid #BFE5CC;background:#F0FAF4;border-radius:12px;padding:11px;display:grid;grid-template-columns:34px 1fr auto;gap:10px;align-items:center;text-align:left;color:var(--dark);cursor:pointer}.profile-reward ha-icon{color:#D5A500;--mdc-icon-size:27px}.profile-reward strong,.profile-reward span{display:block}.profile-reward strong{font-size:var(--fh-fs-11,11px)}.profile-reward span{font-size:var(--fh-fs-8,8px);color:var(--muted);margin-top:2px}.profile-reward b{font-size:var(--fh-fs-9,9px);color:#247849}.profile-reward.pending{background:#FFF8E7;border-color:#F0D88A}.profile-reward.pending b{color:#8A6500}.profile-reward.wheel-reward{background:linear-gradient(135deg,#F7F2FF,#F2F8FF);border-color:#CFC1F2}.profile-reward.wheel-reward ha-icon{color:#7C56C5}.reward-card.wheel-card{background:linear-gradient(145deg,#fff,#F7F3FF);border-color:#D7CAEF}.reward-card.wheel-card>ha-icon{color:#7C56C5}.house-screen-grid{grid-template-columns:repeat(4,minmax(0,1fr))}.house-big{background:#fff;border:1px solid var(--line);border-radius:16px;padding:18px;display:flex;gap:12px;align-items:center}.house-big ha-icon{color:var(--blue);--mdc-icon-size:30px}.house-big small,.house-big strong{display:block}.house-big small{font-size:var(--fh-fs-9,9px);color:var(--muted)}.house-big strong{font-size:var(--fh-fs-15,15px);margin-top:3px}
.bottom-nav{height:72px;flex:0 0 72px;background:rgba(255,255,255,.97);border-top:1px solid var(--line);display:flex;justify-content:center;gap:4px;padding:6px 10px;overflow-x:auto}.bottom-nav button{min-width:76px;border:0;background:transparent;border-radius:12px;color:#6C7885;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;cursor:pointer}.bottom-nav .ha-return{margin-left:8px;padding-left:12px;border-left:1px solid var(--line);color:var(--blue2)}.bottom-nav .ha-return ha-icon{color:var(--blue)}.bottom-nav button ha-icon{--mdc-icon-size:21px}.bottom-nav button span{font-size:var(--fh-fs-8,8px);font-weight:900}.bottom-nav button.active{background:#E7EFF8;color:var(--blue2)}
.navigation-wrap{position:relative;z-index:20;flex:0 0 72px;height:72px;overflow:visible}
.navigation-wrap .bottom-nav{height:72px;box-sizing:border-box}
.family-quick-picker{position:absolute;z-index:30;left:50%;bottom:82px;transform:translateX(-50%);width:min(820px,calc(100vw - 30px));display:flex;align-items:flex-end;justify-content:center;flex-wrap:wrap;gap:12px;padding:12px 14px 8px;background:transparent;overflow:visible;pointer-events:none}
.family-quick-picker button{pointer-events:auto;border:0;background:transparent;padding:0 3px;display:flex;flex-direction:column;align-items:center;gap:5px;min-width:64px;color:var(--dark);cursor:pointer;animation:family-pop .22s ease both;animation-delay:var(--delay)}
.family-quick-picker button .avatar{width:54px;height:54px;border:3px solid #fff;box-shadow:0 4px 16px #0A16283D,0 0 0 3px var(--member);transition:transform .15s ease;overflow:hidden}
.family-quick-picker button:hover .avatar{transform:translateY(-5px) scale(1.06)}
.family-quick-picker button>span:last-child{font-size:var(--fh-fs-10,10px);font-weight:900;color:var(--dark);text-shadow:0 1px 2px #fff,0 0 5px #fff,0 0 8px #fff;white-space:nowrap}
.family-overview-icon{width:54px;height:54px;border-radius:50%;display:grid;place-items:center;background:#fff;border:3px solid #fff;box-shadow:0 4px 16px #0A16283D,0 0 0 3px var(--blue);color:var(--blue)}.family-overview-icon ha-icon{--mdc-icon-size:25px}
@keyframes family-pop{from{opacity:0;transform:translateY(12px) scale(.9)}to{opacity:1;transform:none}}@keyframes fh-wheel-spin{from{transform:rotate(0deg)}to{transform:rotate(var(--wheel-spin))}}
.modal-wrap{position:fixed;inset:0;z-index:9999;display:grid;place-items:center;background:#0008;backdrop-filter:blur(3px);padding:18px}.reward-wheel-modal{width:min(620px,95vw)}.wheel-modal-body{display:grid;grid-template-columns:280px 1fr;gap:18px;align-items:center}.wheel-stage{width:260px;height:260px;position:relative;display:grid;place-items:center;margin:auto}.wheel-pointer{position:absolute;z-index:5;top:-13px;left:50%;transform:translateX(-50%);font-size:30px;color:#0A1628;text-shadow:0 2px 3px #fff}.reward-wheel{width:240px;height:240px;border-radius:50%;position:relative;border:8px solid #fff;box-shadow:0 0 0 3px #DDE5EC,0 10px 28px #0A16282A;transform:rotate(0deg)}.reward-wheel.spinning{animation:fh-wheel-spin 4s cubic-bezier(.12,.66,.15,1) forwards}.wheel-center{position:absolute;inset:50% auto auto 50%;transform:translate(-50%,-50%);width:64px;height:64px;border-radius:50%;background:#fff;display:grid;place-items:center;font-size:30px;box-shadow:0 2px 12px #0A162830}.wheel-option-list{display:flex;flex-direction:column;gap:6px;max-height:220px;overflow:auto}.wheel-option-list span{display:flex;align-items:center;gap:8px;border:1px solid #E1E7EC;border-radius:9px;padding:7px 9px;font-size:var(--fh-fs-9,9px);background:#FAFBFC}.wheel-option-list span i{width:22px;height:22px;border-radius:50%;display:grid;place-items:center;background:#E9EEF3;font-style:normal;font-weight:900}.wheel-option-list span.winner{background:#E8F6EE;border-color:#A8D9B9;font-weight:900}.wheel-result,.wheel-explain{grid-column:1/-1;text-align:center;border-radius:13px;padding:12px}.wheel-result{background:#E8F6EE}.wheel-result small,.wheel-result strong,.wheel-result span,.wheel-explain strong,.wheel-explain span{display:block}.wheel-result strong{font-size:var(--fh-fs-20,20px);color:#247849;margin:4px 0}.wheel-result span,.wheel-explain span{font-size:var(--fh-fs-9,9px);color:var(--muted)}.wheel-explain{background:#F5F7FA}.wheel-explain strong{font-size:var(--fh-fs-18,18px);color:#B88400}.wheel-spin-button:disabled{opacity:.7}.modal-head button:disabled{opacity:.3}.modal{.modal{width:min(450px,95vw);background:#fff;border-radius:20px;padding:20px}.modal-head{display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:12px}.modal-head small{display:block;color:var(--blue);font-size:var(--fh-fs-8,8px);font-weight:900}.modal-head strong{display:block;font-size:var(--fh-fs-21,21px);margin-top:3px}.modal-head button{border:0;background:transparent;font-size:var(--fh-fs-28,28px);color:var(--muted)}.modal label{display:flex;flex-direction:column;gap:5px;color:var(--muted);font-size:var(--fh-fs-10,10px);font-weight:900;margin:11px 0}.modal input,.modal select,.modal textarea{border:1px solid var(--line);border-radius:10px;padding:10px;font:inherit}.modal-row{display:grid;grid-template-columns:1fr 1fr;gap:10px}.modal .check{flex-direction:row;align-items:center}.save{width:100%;border:0;border-radius:11px;padding:12px;background:var(--blue);color:#fff;font-weight:900}.screensaver{position:absolute;inset:0;z-index:99999;background:#0A1628 center/cover no-repeat;color:#fff;display:flex;flex-direction:column;align-items:center;justify-content:center}.screensaver-brand{position:absolute;top:28px;left:32px;font-size:var(--fh-fs-13,13px);font-weight:900;color:var(--yellow)}.screensaver-brand span{color:#fff}.screensaver-clock{text-align:center;text-shadow:0 2px 18px #0008}.screensaver-clock strong{display:block;font-size:var(--fh-fs-88,88px);line-height:1}.screensaver-clock span{display:block;font-size:var(--fh-fs-22,22px);text-transform:capitalize;margin-top:10px}.screensaver>small{position:absolute;bottom:28px;color:#ffffff99}

/* 0.9 interactive UX */
.section-link{border:0;background:transparent;padding:0;display:flex;align-items:center;gap:7px;color:var(--dark);cursor:pointer}.section-link h2{margin:0}.section-link span{color:var(--blue);font-size:var(--fh-fs-18,18px);line-height:1}.section-link:hover h2{color:var(--blue2)}
.agenda-click{width:100%;border-top:0;border-right:0;border-bottom:0;grid-template-columns:46px 1fr auto;text-align:left;cursor:pointer;color:inherit}.agenda-click>b{align-self:center;color:#9AA7B2;font-size:var(--fh-fs-17,17px)}.agenda-click:hover{background:#EEF4F9}
.person-link{width:100%;border:0;background:transparent;padding:0;color:inherit;text-align:left;cursor:pointer}.person-link>b{margin-left:2px;color:#9AA7B2}.person-link:hover strong{color:var(--blue2)}
.check-row{cursor:default}.check-row .task-toggle{width:21px;height:21px;border:1.5px solid #CBD4DC;border-radius:6px;display:grid;place-items:center;color:#fff;background:#fff;flex:0 0 auto;padding:0;cursor:pointer}.check-row .task-toggle:hover{background:var(--blue);border-color:var(--blue)}.check-row .task-open{min-width:0;flex:1;border:0;background:transparent;text-align:left;padding:2px 0;color:#111;cursor:pointer}.check-row .task-open>span{display:block;font-size:var(--fh-fs-10,10px)}.check-row .task-open>small{display:block;font-size:var(--fh-fs-8,8px);color:#8A97A2;margin-top:2px}.check-row.completed{background:#F7FAF8}.check-row.completed .task-toggle{background:#34A568;border-color:#34A568}.check-row.completed .task-open>span{text-decoration:line-through;color:#7E8A94}.check-row.completed em{color:#7E8A94}.row-arrow{color:#A0ABB5;font-size:var(--fh-fs-15,15px)}.check-row:hover{background:#EEF3F7}
.routine-hint,.routine-task-head,.routine-link{border:0;cursor:pointer;text-align:left}.routine-hint{width:100%}.routine-hint b,.routine-task-head b{margin-left:auto;color:#8DA0B1}.routine-task-head{width:100%;background:transparent}.routine-link{width:100%;background:transparent;padding:0;color:inherit}.routine-link>i{font-style:normal;color:#9AA7B2;font-size:var(--fh-fs-17,17px)}.routine-link:hover strong,.routine-task-head:hover strong{color:var(--blue2)}
.meal-link{width:100%;border:0;text-align:left;cursor:pointer}.meal-link>b{margin-left:auto;color:#A79546}
.notice{width:100%;border:0;text-align:left;color:inherit;cursor:pointer}.notice>b{margin-left:auto;color:#B78655}.notice:hover{filter:brightness(.98)}
.house-tile{border:0;text-align:left;color:inherit;cursor:pointer}.house-tile:hover{background:#EDF3F8}
.event-click{width:100%;border-top:0;border-right:0;border-bottom:0;text-align:left;color:inherit;cursor:pointer}.event-click:hover{box-shadow:0 2px 8px #0A162814}.event.family-generated{background:#F4F8FC}.event em{display:inline-block;margin-top:4px;font-style:normal;font-size:var(--fh-fs-7,7px);font-weight:900;color:var(--blue2);background:#E6EFF8;border-radius:999px;padding:2px 5px}
.member-column-head{justify-content:space-between}.member-column-head .member-link{display:flex;align-items:center;gap:8px;flex:1}.member-column-head .member-link>div{flex:1}.member-column-head .member-link>b{color:#9AA7B2;font-size:var(--fh-fs-17,17px)}.member-column-head .member-add{flex:0 0 30px;cursor:pointer}
.reward-period{display:inline-block;background:#F0F4F7;border-radius:999px;padding:4px 8px;font-size:var(--fh-fs-8,8px);color:var(--muted);font-weight:900}.reward-people{display:flex;flex-direction:column!important;gap:6px!important;margin-top:10px}.reward-people button{display:flex;justify-content:space-between;gap:10px;width:100%;font-size:var(--fh-fs-9,9px)!important;padding:8px 10px!important}.reward-people button strong{color:#735F1A}.reward-people button.ready{background:#FFF1A8;color:#594600;cursor:pointer;box-shadow:0 0 0 1px #EACB42 inset}.reward-people button.claimed{background:#E7F5EC;color:#2E7D4B}.reward-people button:disabled{opacity:.75}.reward-people button.claimed:disabled{opacity:1}
.house-big{width:100%;text-align:left;color:inherit;cursor:pointer}.house-big>b{margin-left:auto;color:#A0ABB5;font-size:var(--fh-fs-18,18px)}.house-big:hover{border-color:#B8CADB;box-shadow:0 4px 16px #0A162810}
.modal-actions{display:flex;gap:8px;margin-top:12px}.modal-actions .save{flex:1}.detail-secondary{border:0;border-radius:11px;padding:12px 14px;background:#E8EEF4;color:var(--blue2);font-weight:900;cursor:pointer}.secondary-action{background:#E8EEF4;color:var(--blue2)}.detail-card{display:flex;gap:13px;align-items:center;background:#F6F8FA;border:1px solid var(--line);border-radius:14px;padding:15px}.detail-icon{width:43px;height:43px;flex:0 0 43px;border-radius:12px;background:#E4EDF6;color:var(--blue2);display:grid;place-items:center;font-size:var(--fh-fs-20,20px);font-weight:900}.detail-card small{display:block;font-size:var(--fh-fs-8,8px);color:var(--muted);font-weight:900;text-transform:uppercase;letter-spacing:.06em}.detail-card h3{margin:3px 0;font-size:var(--fh-fs-16,16px)}.detail-card p{margin:0;color:var(--muted);font-size:var(--fh-fs-9,9px)}.event-detail .detail-icon{background:#FFF5BF}
@media(max-width:1100px){.home-grid{grid-template-columns:repeat(2,1fr)}.member-columns,.list-grid,.reward-grid,.profile-grid{grid-template-columns:repeat(2,1fr)}.meal-grid{grid-template-columns:repeat(4,1fr)}.house-screen-grid{grid-template-columns:repeat(3,1fr)}}
@media(max-width:800px){ha-card{height:auto;min-height:100vh}.hub-header{grid-template-columns:1fr auto}.clock{display:none}.home-grid,.member-columns,.routine-grid,.list-grid,.reward-grid,.profile-grid,.profile-columns{grid-template-columns:1fr}.meal-grid{grid-template-columns:repeat(2,1fr)}.house-screen-grid{grid-template-columns:repeat(2,1fr)}.calendar-screen{min-height:650px}.bottom-nav{justify-content:flex-start;position:sticky;bottom:0}.content{padding:12px}.screensaver-clock strong{font-size:var(--fh-fs-60,60px)}}
.update-screen{height:100%;min-height:650px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;background:#F7F9FB;color:var(--dark);text-align:center}.update-screen strong{font-size:var(--fh-fs-22,22px)}.update-screen span{font-size:var(--fh-fs-13,13px);color:var(--blue2);font-weight:900}.update-screen small{font-size:var(--fh-fs-10,10px);color:var(--muted)}.update-spinner{width:36px;height:36px;border:4px solid #D9E4EE;border-top-color:var(--blue);border-radius:50%;animation:fh-spin .8s linear infinite}@keyframes fh-spin{to{transform:rotate(360deg)}}
@media(max-width:640px){.wheel-modal-body{grid-template-columns:1fr}.wheel-stage{width:220px;height:220px}.reward-wheel{width:200px;height:200px}.wheel-option-list{max-height:150px}}@media(max-width:520px){.hub-header{padding:0 12px}.brand strong{font-size:var(--fh-fs-9,9px)}.brand span{font-size:var(--fh-fs-14,14px)}.weather{font-size:var(--fh-fs-11,11px)}.house-screen-grid{grid-template-columns:1fr}.meal-grid{grid-template-columns:1fr 1fr}.week-head,.week-grid{gap:3px}.day-col{padding:3px}.event{border-left-width:3px;padding:5px 3px}.event strong{font-size:var(--fh-fs-8,8px)}.event span{display:none}.bottom-nav button{min-width:66px}.screen-heading h1,.screen-title h1{font-size:var(--fh-fs-20,20px)}}
`;}

  _render(){
    if(this._updatePending){
      this.shadowRoot.innerHTML=`<style>${this._css()}</style><ha-card><div class="update-screen"><div class="update-spinner"></div><strong>Family Hub is bijgewerkt</strong><span>Versie ${this._esc(this._updatePending)} wordt geladen…</span><small>Even geduld, dit gaat automatisch.</small></div></ha-card>`;
      return;
    }
    if(!this._config){this.shadowRoot.innerHTML="";return;}
    if(this._screensaver){this.shadowRoot.innerHTML=`<style>${this._css()}</style>${this._screensaverHtml()}`;return;}
    const bg=this._config.background_url?`--wall:url('${this._esc(this._config.background_url)}');`:"",overlay=Math.max(0,Math.min(100,Number(this._config.background_overlay??82)))/100;
    this.shadowRoot.innerHTML=`<style>${this._css()}</style><ha-card class="${this._config.fullscreen_mode?"fullscreen":""}"><div class="hub" style="--blue:${this._config.accent_color||"#2E6CA5"};--overlay:${overlay};${this._fontSizeVars()};${bg}"><div class="wall"></div>${this._header()}<main class="content">${this._screenHtml()}</main>${this._navigation()}${this._modalHtml()}</div></ha-card>`;
    this._bind();
    requestAnimationFrame(()=>this._syncFullscreenChrome());
  }

  _findTodoItem(id){
    const pools=[...Object.values(this._todos),...Object.values(this._routineTodos),...Object.values(this._listTodos),this._shopping,this._meals];
    for(const pool of pools){const x=(pool||[]).find(it=>String(it.uid||it.summary)===String(id));if(x)return x}return null;
  }
  _bind(){
    const q=s=>this.shadowRoot.querySelector(s);
    this.shadowRoot.querySelectorAll("[data-screen]").forEach(b=>b.onclick=()=>{this._familyPicker=false;this._screen=b.dataset.screen;this._profileId=null;this._modal=null;this._resetMemberFilter();this._render()});
    q("[data-family-picker]")&&(q("[data-family-picker]").onclick=()=>{this._familyPicker=!this._familyPicker;this._modal=null;this._render()});
    this.shadowRoot.querySelectorAll("[data-family-member]").forEach(b=>b.onclick=()=>{this._familyPicker=false;this._profileId=b.dataset.familyMember;this._screen="profile";this._modal=null;this._resetMemberFilter();this._render()});
    q("[data-family-overview]")&&(q("[data-family-overview]").onclick=()=>{this._familyPicker=false;this._profileId=null;this._screen="profiles";this._modal=null;this._resetMemberFilter();this._render()});
    this.shadowRoot.querySelectorAll("[data-member-filter]").forEach(b=>b.onclick=()=>this._toggleMemberFilter(b.dataset.memberFilter));
    q("[data-member-all]")&&(q("[data-member-all]").onclick=()=>this._showAllMembers());
    q("[data-ha-overview]")&&(q("[data-ha-overview]").onclick=()=>this._openHomeAssistant());
    this.shadowRoot.querySelectorAll("[data-profile]").forEach(b=>b.onclick=()=>{this._familyPicker=false;this._profileId=b.dataset.profile;this._screen="profile";this._modal=null;this._resetMemberFilter();this._render()});
    q("[data-profile-back]")&&(q("[data-profile-back]").onclick=()=>{this._screen="profiles";this._profileId=null;this._resetMemberFilter();this._render()});
    this.shadowRoot.querySelectorAll("[data-more-info]").forEach(b=>b.onclick=()=>this._showMoreInfo(b.dataset.moreInfo));
    this.shadowRoot.querySelectorAll("[data-event-detail]").forEach(b=>b.onclick=()=>this._open("eventDetail",{memberId:b.dataset.eventMember,start:b.dataset.eventStart,summary:b.dataset.eventSummary}));
    this.shadowRoot.querySelectorAll("[data-task-detail]").forEach(b=>b.onclick=()=>this._open("taskDetail",{entity:b.dataset.taskEntity,itemId:b.dataset.taskId,memberId:b.dataset.taskMember}));
    this.shadowRoot.querySelectorAll("[data-toggle-task-entity]").forEach(b=>b.onclick=async()=>{const it=this._findTodoItem(b.dataset.toggleTaskId);if(it)await this._toggleTodo(b.dataset.toggleTaskEntity,it)});
    this.shadowRoot.querySelectorAll("[data-add-event]").forEach(b=>b.onclick=()=>this._open("event"));
    this.shadowRoot.querySelectorAll("[data-add-event-date]").forEach(b=>b.onclick=()=>this._open("event",{date:b.dataset.addEventDate}));
    this.shadowRoot.querySelectorAll("[data-add-task]").forEach(b=>b.onclick=()=>this._open("task"));
    this.shadowRoot.querySelectorAll("[data-add-task-member]").forEach(b=>b.onclick=()=>this._open("task",{memberId:b.dataset.addTaskMember}));
    this.shadowRoot.querySelectorAll("[data-add-list-item]").forEach(b=>b.onclick=()=>this._open("list",{listId:b.dataset.addListItem}));
    this.shadowRoot.querySelectorAll("[data-add-meal]").forEach(b=>b.onclick=()=>this._open("meal"));
    this.shadowRoot.querySelectorAll("[data-add-meal-date]").forEach(b=>b.onclick=()=>this._open("meal",{date:b.dataset.addMealDate}));
    q("[data-calendar-refresh]")&&(q("[data-calendar-refresh]").onclick=()=>this._manualCalendarRefresh());
    q("[data-week-prev]")&&(q("[data-week-prev]").onclick=()=>{this._weekOffset--;this._load()});q("[data-week-next]")&&(q("[data-week-next]").onclick=()=>{this._weekOffset++;this._load()});q("[data-week-today]")&&(q("[data-week-today]").onclick=()=>{this._weekOffset=0;this._load()});

    this.shadowRoot.querySelectorAll("[data-complete-list]").forEach(b=>b.onclick=()=>{const l=(this._config.lists||[]).find(x=>x.id===b.dataset.completeList),it=this._findTodoItem(b.dataset.completeId);if(l&&it)this._toggleTodo(l.todo_entity,it)});
    this.shadowRoot.querySelectorAll("[data-complete-shopping]").forEach(b=>b.onclick=()=>{const it=this._findTodoItem(b.dataset.completeShopping);if(it)this._complete(this._config.shopping_list,it)});
    this.shadowRoot.querySelectorAll("[data-redeem]").forEach(b=>b.onclick=()=>{const r=(this._config.rewards||[]).find(x=>x.id===b.dataset.redeem),m=this._member(b.dataset.redeemMember);if(r&&m)this._redeem(r,m)});
    this.shadowRoot.querySelectorAll("[data-depart-key]").forEach(b=>b.onclick=()=>{let state={};try{state=JSON.parse(localStorage.getItem(b.dataset.departKey)||"{}")}catch{}state[b.dataset.departIndex]=!state[b.dataset.departIndex];localStorage.setItem(b.dataset.departKey,JSON.stringify(state));this._render()});
    this.shadowRoot.querySelectorAll("[data-meal-shopping]").forEach(b=>b.onclick=async()=>{const it=this._findTodoItem(b.dataset.mealShopping),meta=this._mealMeta(it);for(const ingredient of meta.ingredients||[])await this._hass.callService("todo","add_item",{item:ingredient},{entity_id:this._config.shopping_list});await this._load()});

    if(this._modal){
      q("#fh-close")&&(q("#fh-close").onclick=()=>{this._modal=null;this._render()});
      q("#fh-close-detail")&&(q("#fh-close-detail").onclick=()=>{this._modal=null;this._render()});
      q("#fh-wheel-spin")&&(q("#fh-wheel-spin").onclick=()=>this._startWheelSpin());
      q("#fh-detail-profile")&&(q("#fh-detail-profile").onclick=()=>{const id=this._modal?.memberId;if(id){this._modal=null;this._profileId=id;this._screen="profile";this._render()}});
      q("#fh-task-toggle")&&(q("#fh-task-toggle").onclick=async()=>{const item=this._findTodoItem(this._modal?.itemId);if(item){await this._toggleTodo(this._modal.entity,item);this._modal=null;this._render()}});
      q("#fh-save")&&(q("#fh-save").onclick=async()=>{try{
        const summary=(q("#fh-summary")?.value||"").trim();if(!summary)return;
        if(this._modal.kind==="event")await this._addEvent(q("#fh-who").value,summary,q("#fh-date").value,q("#fh-time").value,q("#fh-all").checked);
        else if(this._modal.kind==="task"){
          const entity=q("#fh-who").value,member=(this._config.members||[]).find(m=>m.todo===entity),points=0,meta={kind:"manual_task",source:"hub_self",progress_version:1,member_id:member?.id||"",points,points_entity:"",date:q("#fh-date").value};
          await this._addTodo(entity,summary,"FH_META:"+JSON.stringify(meta),q("#fh-date").value);
        }else if(this._modal.kind==="list"){
          const l=(this._config.lists||[]).find(x=>x.id===this._modal.listId),entity=l?.todo_entity||(this._modal.listId==="shopping"?this._config.shopping_list:"");await this._addTodo(entity,summary);
        }else if(this._modal.kind==="meal"){
          const ingredients=(q("#fh-ingredients").value||"").split(/\n+/).map(x=>x.trim()).filter(Boolean);await this._addTodo(this._config.meals_todo,summary,"FH_MEAL:"+JSON.stringify({ingredients}),q("#fh-date").value);
        }
        this._modal=null;this._render();
      }catch(err){console.error("[Family Hub] opslaan",err);}});
    }
  }
}

if(!customElements.get("family-hub-card")){
  customElements.define("family-hub-card",FamilyHubCard);
}else{
  console.warn("[Family Hub] family-hub-card was al geregistreerd; controleer op een oude dubbele Lovelace-resource.");
}
window.customCards=window.customCards||[];
if(!window.customCards.some(x=>x.type==="family-hub-card")){
  window.customCards.push({type:"family-hub-card",name:"VANDEREIJT.COM Family Hub",description:"Gezinsagenda, routines, taken, lijsten, maaltijden, punten en Home Assistant in één Family Hub",preview:true,documentationURL:"https://github.com/VANDEREIJTCOM/Family"});
}
console.info("%c VANDEREIJT.COM Family Hub %c v"+FH_VERSION,"background:#0A1628;color:#FFDD00;font-weight:900;padding:3px 7px","color:#2E6CA5");
