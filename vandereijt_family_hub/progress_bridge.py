"""Home Assistant adapter for the tested progress ledger. No credentials published."""
import json
import hashlib
from pathlib import Path
import threading
import time
import cash_redemptions
from concurrent.futures import ThreadPoolExecutor
from family_progress import FamilyProgress,ProgressError,build_work,manual_work,bonus_work,shared_reward,chore_period

class ProgressBridge:
    def __init__(self,app):
        self.app=app;self.sync_lock=threading.RLock()
        self.wakeup=threading.Event()
        self.store=FamilyProgress(app['DATA_DIR']/'family-progress.json',self.balance,self.set_balance)
    def balance(self,entity):
        state=self.app['ha_api']('GET','states/'+entity) if self.app.get('ha_api') else next((s for s in self.app['ha_states']() if s.get('entity_id')==entity),None)
        try:return int(float(state['state']))
        except (TypeError,ValueError,KeyError):return None
    def set_balance(self,entity,value):
        self.app['ha_service']('input_number','set_value',{'value':value},entity)
    def notification_targets(self):
        path=self.app['DATA_DIR']/'options.json'
        if not path.exists():return []
        value=json.loads(path.read_text(encoding='utf-8'))
        targets=value.get('chore_push_targets') or []
        if not isinstance(targets,list):raise ProgressError('Ongeldige ontvangers voor klusjesmeldingen')
        return [x for x in targets if isinstance(x,str) and x.startswith('mobile_app_')]
    def collect(self):
        settings=self.app['load_settings']()
        entities={m.get('todo') for m in settings.get('members',[]) if m.get('todo')}
        if settings.get('family_todo'):entities.add(settings['family_todo'])
        def fetch(entity):
            result=self.app['ha_service']('todo','get_items',{'status':['needs_action','completed']},entity,True)
            payload=self.app['_service_payload'](result,entity)
            if not isinstance(payload,dict) or not isinstance(payload.get('items'),list):
                raise ProgressError('Takenlijst tijdelijk niet beschikbaar; puntenregistratie uitgesteld')
            return entity,payload['items']
        with ThreadPoolExecutor(max_workers=max(1,min(8,len(entities)))) as pool:
            todos=dict(pool.map(fetch,sorted(entities)))
        snapshot=self.store.snapshot();jobs=snapshot['jobs']
        work=build_work(settings,todos,time.strftime('%Y-%m-%d'),jobs=jobs,claims={c['key']:c for c in snapshot['claims']})
        work.extend(bonus_work(settings,todos))
        for unit in manual_work(settings,todos):
            job=jobs.get(unit['key'])
            if job and job['kind']=='manual':
                unit['points']=job['points']
            work.append(unit)
        return settings,todos,work
    def publish(self):
        value=self.store.snapshot();target=self.app['WWW_DIR']/'progress.json';temp=target.with_suffix('.tmp')
        revision=hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        value['_revision']=revision;text=json.dumps(value,ensure_ascii=False)
        old=target.read_text(encoding='utf-8') if target.exists() else ''
        if text!=old:
            temp.write_text(text,encoding='utf-8');temp.replace(target)
        if text!=old or not getattr(self,'published_once',False):
            if self.app.get('notify_frontends'):self.app['notify_frontends']('progress',revision)
            self.published_once=True
        return value
    def sync(self):
        with self.sync_lock:
            settings,todos,work=self.collect()
            if self.reset_rejections(settings,todos):settings,todos,work=self.collect()
            notices=self.store.observe(work)
            cash_redemptions.collect(self.store,settings,todos)
            rewards={r['id']:r for r in settings.get('rewards',[]) if shared_reward(r)}
            for item in todos.get(settings.get('family_todo'),[]):
                try:
                    text=item.get('description','');meta=json.loads(text[8:]) if text.startswith('FH_META:') else {}
                    if not isinstance(meta,dict) or meta.get('kind')!='family_reward_request' or meta.get('reward_id') not in rewards:continue
                    reward=rewards[meta['reward_id']]
                    self.store.select_reward('family:'+str(item.get('uid') or ''),{'id':reward['id'],'title':reward['title'],'cost':int(reward.get('cost') or 150)})
                except (ValueError,TypeError):continue
            self.publish()
            cash_redemptions.notify(self)
            members={m['id']:m for m in settings.get('members',[])}
            for notice in self.store.notification_jobs():
                member=members.get(notice['member_id'],{})
                targets=self.notification_targets()
                if targets:
                    token=notice['notification_token']
                    data={'tag':'fh-chore-'+notice['key'],'actions':[
                        {'action':'FH_CHORE_APPROVE_'+token,'title':'Goedkeuren','authenticationRequired':True},
                        {'action':'FH_CHORE_REJECT_'+token,'title':'Afkeuren','authenticationRequired':True}]}
                    result=self.app['send_push_notification'](targets,'Bonusster controleren' if notice['kind']=='bonus' else 'Klusje controleren',str(member.get('name','Gezinslid'))+': '+notice['title']+'. '+('Goedkeuren geeft '+str(notice['points'])+' sterren aan dit gezinslid én het gezin.' if notice['points'] else 'Goedkeuren bevestigt het klusje. Er is nog geen ouderbonus ingesteld.'),data)
                    if set(targets).issubset(result.get('sent') or []):self.store.notified(notice['key'],notice['attempt'])
            return self.store.snapshot()
    def reset_rejections(self,settings,todos):
        changed=False;members={m['id']:m for m in settings.get('members',[])}
        snapshot=self.store.snapshot()
        for key,job in snapshot['jobs'].items():
            if not job.get('reset_pending'):continue
            team=self.store.rejection_reset(key)
            task=next((t for t in settings.get('smart_tasks',[]) if key.startswith('chore:'+t['id']+':')),None)
            for mid in team:
                entity=members.get(mid,{}).get('todo')
                reset_ids=[]
                for item in todos.get(entity,[]):
                    try:meta=json.loads(item.get('description','')[8:])
                    except (TypeError,ValueError):continue
                    if not isinstance(meta,dict):continue
                    match=job['kind']=='manual' and key=='manual:'+mid+':'+str(item.get('uid'))
                    if task and meta.get('kind')=='smart_task' and meta.get('task_id')==task['id'] and meta.get('member_id')==mid:
                        date=meta.get('date','')
                        try:match=chore_period(task,date)==chore_period(task,job['date'])
                        except (TypeError,ValueError):match=False
                        if meta.get('round_id') or job.get('period_id','') and str(job['period_id']).startswith('round-'):
                            match = meta.get('round_id') == job['period_id']
                        suffix = ':' + meta['round_id'] if meta.get('round_id') else ''
                        other=snapshot['jobs'].get('chore:'+task['id']+':'+mid+':'+date+suffix,{})
                        if other.get('state') in ('awarded','legacy','crediting','review'):match=False
                    if match and item.get('status')=='completed':
                        self.app['ha_service']('todo','update_item',{'item':item['uid'],'status':'needs_action'},entity);reset_ids.append(item['uid']);changed=True
                if reset_ids:
                    result=self.app['ha_service']('todo','get_items',{'status':['needs_action','completed']},entity,True)
                    payload=self.app['_service_payload'](result,entity)
                    if not isinstance(payload,dict) or not isinstance(payload.get('items'),list) or any(r.get('uid') in reset_ids and r.get('status')=='completed' for r in payload['items']):
                        raise ProgressError('Het lege vakje wordt nog verwerkt; herstel wordt opnieuw geprobeerd.')
            self.store.rejection_reset(key,finished=True);changed=True
        return changed
    def decision_feedback(self,key):
        try:self._decision_feedback(key)
        except Exception as exc:print('[Family Hub] Beslismelding uitgesteld: '+str(exc),flush=True)
    def dispatch_feedback(self,key):
        threading.Thread(target=self.decision_feedback,args=(key,),daemon=True).start()
    def _decision_feedback(self,key):
        job=self.store.snapshot()['jobs'].get(key,{})
        if job.get('state') not in ('awarded','rejected') and job.get('last_decision')!='rejected':return
        approved=job['state']=='awarded';targets=self.notification_targets()
        if targets:
            message=str(job.get('member_name','Gezinslid'))+': '+str(job.get('title','Klusje'))+'. '+(str(job.get('awarded_points',0))+' sterren bij kind en gezin opgeteld.' if approved else 'Afgekeurd. Er zijn geen sterren toegekend; het klusje kan opnieuw worden gedaan.')
            self.app['send_push_notification'](targets,'Klusje goedgekeurd' if approved else 'Klusje afgekeurd',message,{'tag':'fh-chore-'+key,'actions':[]})
        if job.get('kind')=='bonus':
            member=next((m for m in self.app['load_settings']().get('members',[]) if m['id']==job['member_id']),{})
            if member.get('todo'):
                raw=self.app['ha_service']('todo','get_items',{'status':['needs_action','completed']},member['todo'],True)
                for item in self.app['_service_payload'](raw,member['todo']).get('items',[]):
                    try:meta=json.loads(item.get('description','')[8:])
                    except (ValueError,TypeError):continue
                    if meta.get('kind')=='bonus_request' and str(meta.get('request_id') or item.get('uid'))==job['request_id'] and item.get('status')!='completed':
                        self.app['ha_service']('todo','update_item',{'item':item['uid'],'status':'completed'},member['todo'])
    def manual_overview(self):
        with self.sync_lock:
            settings,todos,_=self.collect();jobs=self.store.snapshot()['jobs'];result=[]
            for unit in manual_work(settings,todos):
                job=jobs.get(unit['key'],{})
                result.append({k:unit[k] for k in ('key','member_id','member_name','title','date','complete')})
                result[-1].update(points=job.get('points',0),state=job.get('state','unassigned'))
            return result
    def resolve(self,payload):
        with self.sync_lock:
            action=payload.get('action');key=str(payload.get('key',''))
            if action=='manual_bonus':
                settings,todos,_=self.collect()
                unit=next((w for w in manual_work(settings,todos) if w['key']==key),None)
                if not unit:raise ProgressError('Deze zelfbedachte taak bestaat niet meer')
                self.store.assign_manual_bonus(unit,payload.get('points'))
            elif action in ('approve','reject'):
                settings,todos,work=self.collect();self.store.resolve(key,action=='approve',work)
                if action=='reject':
                    try:self.reset_rejections(settings,todos)
                    except Exception as exc:
                        self.wakeup.set();print('[Family Hub] Klusje herstellen wordt opnieuw geprobeerd: '+str(exc),flush=True)
            elif action in ('cash_approve','cash_reject'):
                cash_redemptions.resolve(self.store,key,action=='cash_approve')
            elif action in ('family_fulfil','family_cancel'):
                self.store.finish_reward(key,action=='family_fulfil')
            else:raise ProgressError('Onbekende goedkeuringsactie')
            value={'ok':True,**self.publish()}
            if action in ('approve','reject'):self.dispatch_feedback(key)
            return value
    def resolve_notification(self,action):
        with self.sync_lock:
            settings,todos,work=self.collect()
            job=self.store.resolve_notification(action,work)
            if job.get('reset_pending'):
                try:self.reset_rejections(settings,todos)
                except Exception as exc:
                    self.wakeup.set();print('[Family Hub] Klusje herstellen wordt opnieuw geprobeerd: '+str(exc),flush=True)
            value={'ok':True,**self.publish()};self.dispatch_feedback(job['key'])
            return value
    def loop(self):
        time.sleep(3)
        while True:
            try:self.sync()
            except Exception as exc:print('[Family Hub] Progress check: '+str(exc),flush=True)
            self.wakeup.wait(12)
            self.wakeup.clear()
