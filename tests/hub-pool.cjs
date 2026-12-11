const assert=require('node:assert/strict');global.FamilyHubChorePeriods=require('../vandereijt_family_hub/hub-chore-periods.js');global.FamilyHubIcons={svg:()=>'<svg></svg>'};const pool=require('../vandereijt_family_hub/hub-pool.js');

function testRepeatAfterApproval(card, task, item){
 const repeatTask={...task,repeat_mode:'after_approval',claim_scope:'shared'};
 const round={...item,meta:{...item.meta,round_id:'round-test'},status:'completed'};
 const claim={task_id:task.id,member_ids:['a'],period_id:'round-test',date:round.meta.date,state:'active'};
 const jobKey=FamilyHubChorePeriods.jobKey(round.meta);
 const fixture=Object.assign(Object.create(card),{
  _config:{...card._config,smart_tasks:[repeatTask]},_poolChooser:null,
  _todoAll:{a:[round]},_progress:{claims:[claim],jobs:{[jobKey]:{state:'pending'}}}
 });
 assert(!fixture._poolHtml().includes('Ik ga dit doen'));
 assert(fixture._regularTodos({id:'a'}).includes(round));
 claim.state='approved';
 fixture._progress.jobs[jobKey].state='awarded';
 assert(fixture._poolHtml().includes('Ik ga dit doen'));
}
const item={uid:'uid',status:'needs_action',meta:{kind:'smart_task',task_id:'t',member_id:'a',date:'2026-11-07'}},task={id:'t',title:'Bladeren',assignment:'choice',points:2,claim_scope:'shared'};
const p={_activityBoard:()=>'<div class="activity-action-bar"><button>Sterretje</button></div>board',_regularTodos:()=>[item],_taskRow:()=>'<div><button class="task-toggle box">task</button></div>',_bind(){},_css:()=>'',disconnectedCallback(){}};pool.install(p);
const c=Object.assign(Object.create(p),{_poolOpen:true,_config:{members:[{id:'a',name:'Bo',todo:'todo.a',points_entity:'input_number.a'},{id:'b',name:'Noa',todo:'todo.b',points_entity:'input_number.b'}],smart_tasks:[task]},_progress:{jobs:{},claims:[]},_dateISO:()=> '2026-11-07',_meta:i=>i.meta,_esc:String,_avatar:()=>'<img>',_scheduledOn:()=>true,_activityMemberVisible:()=>true});
assert.equal(c._regularTodos({id:'a'}).length,0,'unclaimed optional jobs never fill personal columns');assert(c._activityBoard().includes('Sterrenpakkers'));assert(c._poolHtml().includes('Ik ga dit doen'));
c._progress.claims=[{key:'slot',task_id:'t',member_id:'a',period_id:'2026-11-07',state:'active'}];assert.equal(c._regularTodos({id:'a'}).length,1);assert.equal(c._regularTodos({id:'b'}).length,0);assert(c._poolHtml().includes('Bij Bo'));assert(c._taskRow('',item,'a').includes('Terug naar Sterrenpakkers'));
task.claim_scope='per_member';assert(c._poolHtml().includes('Ik ga dit doen'),'another child can choose their own per-person opportunity');console.log('POOL_PASSED: optional chores are shared, only chosen work appears per person, ownership, release and per-person slots');
testRepeatAfterApproval(c,task,item);

task.claim_scope='shared';task.participant_count=2;c._progress.claims=[];c._poolChooser='t';c._render=()=>{};const picks=[];c._poolAction=(...args)=>picks.push(args);
c._selectPoolMember('a');assert.equal(picks.length,0,'first photo does not reserve half a team');assert(c._poolHtml().includes('Samen met…'));c._selectPoolMember('a');assert.equal(c._poolSelected.length,0,'selected photo can be removed');c._selectPoolMember('a');c._selectPoolMember('b');assert.equal(picks.length,0,'photos do not reserve until confirmed');c._confirmPoolChoice();assert.deepEqual(picks,[['t','a','claim',['a','b']]]);
c._progress.claims=[{task_id:'t',member_id:'a',member_ids:['a','b'],period_id:'2026-11-07',state:'active'}];assert.equal(c._regularTodos({id:'b'}).length,1);assert(c._taskRow('',item,'a').includes('Samen met Noa'));assert(c._taskRow('',item,'b').includes('Samen met Bo'));
c._progress.claims[0].state='released';c._progress.jobs['chore:t:a:2026-11-07']={state:'cancelled',last_decision:'rejected'};assert.equal(c._poolOwner(task),undefined);assert(!c._taskRow('',item,'a').includes('disabled data-chore-locked'));assert(c._taskRow('',item,'a').includes('Terug naar Sterrenpakkers'));assert(c._poolHtml().includes('Ik ga dit doen'));
console.log('POOL_TEAM_PASSED: two distinct photos, atomic full-team request, shared ownership, teammate labels, blank rejected work locked until chosen again');

c._poolOpen=false;assert(c._poolHtml().includes('hidden'));assert(!c._poolHtml().includes('data-pool-choose'));assert(c._activityBoard().includes('aria-expanded="false"'));c._poolOpen=true;assert(c._activityBoard().includes('aria-expanded="true"'));

c._progress.jobs['chore:t:a:2026-11-07'].dismissed=true;assert.equal(c._regularTodos({id:'a'}).length,0,'return dismisses rejected reminder');c._progress.jobs['chore:t:a:2026-11-07'].dismissed=false;
(async()=>{task.participant_count=1;const before=picks.length;await c._prepareChoreToggle('todo.a',item);assert.deepEqual(picks[before],['t','a','claim',['a']]);console.log('POOL_RETRY_PASSED: rejected checkbox selectable, reclaims before completion, explicit return button and durable dismissal')})().catch(e=>{console.error(e);process.exitCode=1});

task._maintenance={available:false,note:'Dringend ontkalken'};assert(!c._poolHtml().includes('data-pool-choose="t"'));task._maintenance.available=true;assert(c._poolHtml().includes('Dringend ontkalken'));task.repeat_mode='once';assert.equal(FamilyHubChorePeriods.period(task,'2026-11-09'),FamilyHubChorePeriods.period(task,'2026-12-10'));console.log('MAINTENANCE_POOL_PASSED: automatic note, resolved offer hidden and one stable opportunity across weeks');

task._maintenance=null;task.repeat_mode='daily';task.participant_count=5;c._poolChooser='t';c._poolSelected=['a'];const soloBefore=picks.length;c._confirmPoolChoice();assert.deepEqual(picks[soloBefore],['t','a','claim',['a']]);assert(c._poolHtml().includes('maximaal 5 personen'));console.log('POOL_MAXIMUM_PASSED: five is capacity, solo confirm works and group photos await explicit confirmation');

task.repeat_mode='once';c._progress.jobs={'chore:t:a:2026-11-07':{key:'chore:t:a:2026-11-07',kind:'chore',state:'pending'}};assert(c._poolTaskFinished(task));assert(!c._poolHtml().includes('data-pool-choose="t"'));c._progress.jobs['chore:t:a:2026-11-07'].state='cancelled';assert(!c._poolTaskFinished(task));assert(c._poolHtml().includes('data-pool-choose="t"'));console.log('ONE_OFF_POOL_PASSED: completed/requested one-off offer disappears, rejected/cancelled offer can return');
