import base64
import hashlib
import html
import json
import mimetypes
import os
import re
import shutil
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid

import websocket
from progress_bridge import ProgressBridge
from maintenance_tasks import MaintenanceTasks
import chore_actions
import chore_claims
import film_actions
import countdowns
from family_progress import ProgressError, task_members, scheduled_on, chore_period, same_chore_period, chore_closed_through, active_repeat_claim, claim_members
from ha_access import FamilyHubAccess, AccessError
from reward_images import image_url as reward_image_url, save_image as save_reward_image
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

PORT = 8099
APP_VERSION = "0.12.0"
HA_WS_URL = "ws://supervisor/core/websocket"
DASHBOARD_URL_PATH = "family-hub"
DASHBOARD_VIEW_PATH = "family"
CARD_RESOURCE_BASE = "/local/family-hub/family-hub-card.js"
CARD_RESOURCE_URL = f"{CARD_RESOURCE_BASE}?v={APP_VERSION}"
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path("/data")
HA_CONFIG = Path("/homeassistant")
WWW_DIR = HA_CONFIG / "www" / "family-hub"
SETTINGS_FILE = DATA_DIR / "settings.json"
PUBLIC_SETTINGS = WWW_DIR / "settings.json"
CARD_SOURCE = BASE_DIR / "family-hub-card.js"
CARD_TARGET = WWW_DIR / "family-hub-card.js"
LEGACY_CARD_TARGET = HA_CONFIG / "www" / "family-hub-card.js"
STATIC_DIR = BASE_DIR / "static"
RUNTIME_FILE = DATA_DIR / "runtime.json"
POINTS_LOG_FILE = DATA_DIR / "points-log.json"
REWARD_REQUESTS_FILE = DATA_DIR / "reward-requests.json"
HA_CONFIG_ENTRIES_FILE = HA_CONFIG / ".storage" / "core.config_entries"
SUPERVISOR_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")

DEFAULT_NAVIGATION = [
    {"id": "home", "label": "Vandaag", "icon": "mdi:home", "enabled": True},
    {"id": "calendar", "label": "Agenda", "icon": "mdi:calendar-month", "enabled": True},
    {"id": "tasks", "label": "Taken", "icon": "mdi:check-circle-outline", "enabled": True},
    {"id": "routines", "label": "Routines", "icon": "mdi:progress-check", "enabled": True},
    {"id": "lists", "label": "Lijsten", "icon": "mdi:format-list-checks", "enabled": True},
    {"id": "meals", "label": "Eten", "icon": "mdi:silverware-fork-knife", "enabled": True},
    {"id": "rewards", "label": "Punten", "icon": "mdi:star-circle", "enabled": True},
    {"id": "profiles", "label": "Gezin", "icon": "mdi:account-group", "enabled": True},
    {"id": "house", "label": "Huis", "icon": "mdi:home-automation", "enabled": True},
]

DEFAULT_HOME_SECTIONS = [
    "departures",
    "today",
    "tasks",
    "routines",
    "meals",
    "notifications",
    "house_status",
]

DEFAULTS = {
    "version": 2,
    "title": "Familie",
    "subtitle": "",
    "weather": "",
    "shopping_list": "",
    "meals_todo": "",
    "show_household_status": True,
    "refresh_interval": 120,
    "calendar_refresh_minutes": 5,
    "max_tasks_per_member": 4,
    "background_url": "",
    "background_overlay": 82,
    "font_scale": 100,
    "tasks_layout": "two_plus_one",
    "routines_layout": "columns",
    "accent_color": "#2E6CA5",
    "dashboard_managed": False,
    "dashboard_show_sidebar": True,
    "dashboard_title": "Family Hub",
    "idle_minutes": 5,
    "idle_show_clock": True,
    "fullscreen_mode": False,
    "members": [],
    "navigation": DEFAULT_NAVIGATION,
    "home_sections": DEFAULT_HOME_SECTIONS,
    "routines": [],
    "smart_tasks": [],
    "family_todo": "",
    "rewards": [],
    "lists": [],
    "departure_rules": [],
    "calendar_actions": [],
    "calendar_actions_seeded": False,
    "home_entities": [],
    "notification_entities": [],
    "push_targets": [],
    "push_reward_requests": True,
    "photos": [],
}



def ensure_dirs():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    WWW_DIR.mkdir(parents=True, exist_ok=True)
    if CARD_SOURCE.exists():
        shutil.copy2(CARD_SOURCE, CARD_TARGET)
        if LEGACY_CARD_TARGET.exists():
            shutil.copy2(CARD_SOURCE, LEGACY_CARD_TARGET)


def _clean_id(value, fallback):
    value = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(value or "")).strip("_")
    return (value or fallback)[:80]


MAX_ROUTINES = 500
MAX_SMART_TASKS = 1000
MAX_ROUTINE_STEPS = 100

def normalize_schedule(item):
    if item.get("schedule") != "dates":
        return {}
    dates = item.get("dates")
    if not isinstance(dates, list) or not dates or len(dates) > 366:
        raise ValueError("Kies één of meer specifieke datums (maximaal 366).")
    clean = set()
    for value in dates:
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("Ongeldige datum; gebruik jaar-maand-dag.")
        try:
            datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            raise ValueError("Deze datum bestaat niet.")
        clean.add(value)
    return {"schedule": "dates", "dates": sorted(clean), "days": []}

def normalize_routine_window(routine):
    if not routine.get("end_time"):
        return {}
    start, end = str(routine.get("time") or "07:00"), str(routine["end_time"])
    for value in (start, end):
        if not re.fullmatch(r"\d{2}:\d{2}", value):
            raise ValueError("Kies een geldige starttijd en eindtijd.")
        try:
            datetime.strptime(value, "%H:%M")
        except ValueError:
            raise ValueError("Kies een geldige starttijd en eindtijd.")
    duration = int((datetime.strptime(end, "%H:%M") - datetime.strptime(start, "%H:%M")).total_seconds() / 60)
    if duration <= 0:
        raise ValueError("De eindtijd moet later zijn dan de starttijd op dezelfde dag.")
    return {"end_time": end, "duration_minutes": duration}

def _clamp_int(value, low, high, default):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError, OverflowError):
        return default


def activity_setup_options():
    """Optional deployment defaults; persisted member choices always take precedence."""
    try:
        value = json.loads((DATA_DIR / "options.json").read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def replace_display_text(value, replacements):
    # Only human-readable labels. Never replace IDs, entity names or URLs.
    if isinstance(value, list):
        return [replace_display_text(item, replacements) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key in {"title", "label", "summary", "subtitle"} and isinstance(item, str):
                for pair in replacements:
                    if isinstance(pair, str) and "=" in pair:
                        old, new = pair.split("=", 1)
                        if old:
                            item = re.sub(re.escape(old), lambda match: new, item, flags=re.I)
                result[key] = item
            else:
                result[key] = replace_display_text(item, replacements)
        return result
    return value


def apply_routine_step_setup(src,setup):
    """Apply an explicitly configured installation edit once, preserving step identities."""
    try:operations=json.loads(setup.get('routine_step_setup') or '[]')
    except (TypeError,ValueError):operations=[]
    if not isinstance(operations,list) or not operations:return src
    applied=list(src.get('routine_step_setups_applied') or [])
    routines=[{**r,'steps':[dict(s) if isinstance(s,dict) else s for s in r.get('steps',[])]} if isinstance(r,dict) else r for r in src.get('routines',[])]
    for operation in operations:
        if not isinstance(operation,dict) or not operation.get('id') or operation['id'] in applied:continue
        routine=next((r for r in routines if isinstance(r,dict) and r.get('id')==operation.get('routine_id')),None)
        if routine is None:raise ValueError('Routine voor de ingestelde stappenwijziging niet gevonden')
        date=str(operation.get('effective_date',''));datetime.strptime(date,'%Y-%m-%d')
        steps=routine['steps'];starts=dict(routine.get('step_start_dates') or {})
        if 'enabled' in operation:
            if type(operation['enabled']) is not bool:raise ValueError('Ongeldige zichtbaarheid van routine')
            routine['enabled']=operation['enabled']
        for step_id in operation.get('remove_step_ids',[]):
            existing=next((s for s in steps if s.get('id')==step_id),None)
            if existing is None:raise ValueError('De te verwijderen routinestap is niet gevonden')
            steps.remove(existing);starts.pop(step_id,None)
        for step_id,title in operation.get('rename_steps',{}).items():
            existing=next((s for s in steps if s.get('id')==step_id),None)
            if existing is None or not isinstance(title,str) or not title.strip():raise ValueError('Ongeldige wijziging van routinestap')
            existing['title']=title
        def take(value):
            if not isinstance(value,dict) or not value.get('id') or not value.get('title'):raise ValueError('Ongeldige nieuwe routinestap')
            existing=next((s for s in steps if isinstance(s,dict) and (s.get('id')==value['id'] or str(s.get('title','')).casefold()==value['title'].casefold())),None)
            step={**(existing or {}),**value,'id':existing['id'] if existing else value['id']}
            if existing:steps.remove(existing)
            else:starts[step['id']]=date
            return step
        prefix=[take(value) for value in operation.get('prepend',[])]
        steps[:0]=prefix
        for insertion in operation.get('after',[]):
            step=take(insertion.get('step'));index=next((i for i,s in enumerate(steps) if isinstance(s,dict) and s.get('id')==insertion.get('step_id')),None)
            if index is None:raise ValueError('De bestaande stap voor invoegen is niet gevonden')
            steps.insert(index+1,step)
        routine['step_start_dates']=starts;applied.append(operation['id'])
    return {**src,'routines':routines,'routine_step_setups_applied':applied}


def normalize_settings(data):
    src = data if isinstance(data, dict) else {}
    setup = activity_setup_options()
    src = replace_display_text(src, setup.get("display_text_replacements") or [])
    src = apply_routine_step_setup(src,setup)
    try:content=json.loads(setup.get('content_setup') or '{}')
    except (TypeError,ValueError):content={}
    content_applied=list(src.get('content_setups_applied') or [])
    for section in ('lists','shared_calendars','rewards'):
        rows=list(src.get(section) or [])
        for row in content.get(section,[]) if isinstance(content,dict) and isinstance(content.get(section),list) else []:
            if not isinstance(row,dict) or not row.get('id'):continue
            key=section+':'+str(row['id'])
            if key in content_applied:continue
            index=next((i for i,value in enumerate(rows) if value.get('id')==row['id']),None)
            if index is None:rows.append(row)
            else:rows[index]={**rows[index],**row}
            content_applied.append(key)
        src={**src,section:rows}
    # Targeted one-time text/media edits preserve list identities and todo completion.
    for operation in content.get('list_updates',[]) if isinstance(content,dict) and isinstance(content.get('list_updates'),list) else []:
        if not isinstance(operation,dict) or not isinstance(operation.get('id'),str):continue
        key='list_update:'+operation['id']
        if key in content_applied:continue
        rows=list(src.get('lists') or [])
        index=next((i for i,row in enumerate(rows) if row.get('id')==operation.get('list_id')),None)
        if index is None:continue
        row=dict(rows[index])
        films={f.get('id'):f for f in operation.get('films',[]) if isinstance(f,dict)} if isinstance(operation.get('films'),list) else {}
        if row.get('films'):
            allowed={'description','trailer_id','trailer_source','trailer_language'}
            row['films']=[{**f,**{k:v for k,v in films.get(f.get('id'),{}).items() if k in allowed}} for f in row['films']]
        days={d.get('date'):d for d in operation.get('days',[]) if isinstance(d,dict)} if isinstance(operation.get('days'),list) else {}
        if isinstance(row.get('countdown'),dict):
            allowed={'title','kind','text','question','answer','label','icon','image','image_crop'}
            row['countdown']={**row['countdown'],'days':[{**d,**{k:v for k,v in days.get(d.get('date'),{}).items() if k in allowed}} for d in row['countdown'].get('days',[])]}
        rows[index]=row;src={**src,'lists':rows};content_applied.append(key)
    # Targeted task edits let a deployment rename or rebalance an existing
    # chore without changing its identity, claims or approval history.
    for operation in content.get('smart_task_updates',[]) if isinstance(content,dict) and isinstance(content.get('smart_task_updates'),list) else []:
        if not isinstance(operation,dict) or not isinstance(operation.get('id'),str):continue
        key='smart_task_update:'+operation['id']
        if key in content_applied:continue
        rows=list(src.get('smart_tasks') or [])
        index=next((i for i,row in enumerate(rows) if isinstance(row,dict) and row.get('id')==operation.get('task_id')),None)
        if index is None:continue
        allowed={'title','points','icon','enabled','participant_count','keep_until_done','repeat_mode'}
        rows[index]={**rows[index],**{k:v for k,v in operation.items() if k in allowed}}
        src={**src,'smart_tasks':rows};content_applied.append(key)
    src={**src,'content_setups_applied':content_applied}
    try:task_setup=json.loads(setup.get('smart_task_setup') or '[]')
    except (TypeError,ValueError):task_setup=[]
    if isinstance(task_setup,list) and task_setup:
        tasks=list(src.get('smart_tasks') or []);applied=list(src.get('smart_task_setups_applied') or [])
        for task in task_setup:
            if not isinstance(task,dict) or not task.get('id') or not task.get('title') or task['id'] in applied:continue
            index=next((i for i,t in enumerate(tasks) if isinstance(t,dict) and t.get('id')==task['id']),None)
            if index is None:tasks.append(task)
            else:tasks[index]={**tasks[index],**task}
            applied.append(task['id'])
        src={**src,'smart_tasks':tasks,'smart_task_setups_applied':applied}
    order = setup.get("activity_member_order") or []
    stacks = dict(pair.split("=", 1) for pair in setup.get("activity_member_stacks", []) if isinstance(pair, str) and "=" in pair)
    seed_layout = not src.get("activity_layout_seeded") and bool(order or stacks)
    # Reject oversized submissions before any provisioning or persistence.
    # Never silently discard a newly created routine, task or step.
    for key, limit, label in (("routines", MAX_ROUTINES, "routines"), ("smart_tasks", MAX_SMART_TASKS, "taken")):
        rows = src.get(key) or []
        if not isinstance(rows, list):
            raise ValueError(f"Ongeldige lijst voor {label}")
        if len(rows) > limit:
            raise ValueError(f"Maximaal {limit} {label} toegestaan. Er is niets opgeslagen.")
    for index, routine in enumerate(src.get("routines") or []):
        if not isinstance(routine, dict):
            continue
        steps = routine.get("steps") or []
        if not isinstance(steps, list):
            raise ValueError(f"Ongeldige stappenlijst bij routine {index + 1}")
        if len(steps) > MAX_ROUTINE_STEPS:
            raise ValueError(f"Maximaal {MAX_ROUTINE_STEPS} stappen per routine toegestaan. Er is niets opgeslagen.")
    out = dict(DEFAULTS)
    for key in DEFAULTS:
        if key in src:
            out[key] = src[key]
    out["activity_layout_seeded"] = bool(src.get("activity_layout_seeded") or seed_layout)
    out['routine_step_setups_applied']=list(src.get('routine_step_setups_applied') or [])
    out['content_setups_applied']=list(src.get('content_setups_applied') or [])
    out['smart_task_setups_applied']=list(src.get('smart_task_setups_applied') or [])
    calendar_actions=src.get('calendar_actions')
    seed_actions=not src.get('calendar_actions_seeded') and not calendar_actions and bool(setup.get('calendar_action_setup') and setup.get('calendar_action_setup')!='[]')
    if calendar_actions is None or seed_actions:
        try:calendar_actions=json.loads(setup.get('calendar_action_setup') or '[]')
        except (TypeError,ValueError):calendar_actions=[]
    out['calendar_actions']=[]
    for idx,rule in enumerate(calendar_actions if isinstance(calendar_actions,list) else []):
        if not isinstance(rule,dict):continue
        start=str(rule.get('start_script') or '')
        if not re.fullmatch(r'script\.[a-z0-9_]+',start) or not str(rule.get('match') or '').strip():continue
        stop=str(rule.get('stop_script') or '');active=str(rule.get('active_entity') or '')
        out['calendar_actions'].append({'id':_clean_id(rule.get('id'),f'calendar_action_{idx+1}'),'label':str(rule.get('label') or rule['match'])[:80],'match':str(rule['match']).strip()[:80],'start_script':start,'stop_script':stop if re.fullmatch(r'script\.[a-z0-9_]+',stop) else '', 'active_entity':active if re.fullmatch(r'input_boolean\.[a-z0-9_]+',active) else '', 'stop_label':str(rule.get('stop_label') or 'Stoppen')[:80],'enabled':rule.get('enabled') is not False})
        if len(out['calendar_actions'])>=20:break
    out['calendar_actions_seeded']=bool(src.get('calendar_actions_seeded') or (seed_actions and out['calendar_actions']))

    members = []
    for idx, member in enumerate(src.get("members") or []):
        if not isinstance(member, dict):
            continue
        name = str(member.get("name") or "").strip()
        if not name:
            continue
        members.append({
            "id": _clean_id(member.get("id"), f"member_{idx+1}"),
            "name": name[:40],
            "color": str(member.get("color") or "#607d8b")[:20],
            "icon": str(member.get("icon") or "mdi:account")[:80],
            "calendar": str(member.get("calendar") or "")[:160],
            "todo": str(member.get("todo") or "")[:160],
            "person": str(member.get("person") or "")[:160],
            "points_entity": str(member.get("points_entity") or "")[:160],
            "role": "child" if str(member.get("role") or "").lower() == "child" else "adult",
            "activity_default_visible": member["activity_default_visible"] if type(member.get("activity_default_visible")) is bool else str(member.get("role") or "").lower() == "child",
            "activity_order": _clamp_int(order.index(member.get("id")) if seed_layout and member.get("id") in order else member.get("activity_order", idx), 0, 1000, idx),
            "activity_under_member_id": str(stacks.get(member.get("id"), member.get("activity_under_member_id", "")) if seed_layout else member.get("activity_under_member_id") or "")[:80],
        })
    by_id = {m["id"]: m for m in members}
    links = {m["id"]: m["activity_under_member_id"] for m in members}
    for member in members:
        parent = member["activity_under_member_id"]
        if parent not in by_id or parent == member["id"] or links.get(parent):
            member["activity_under_member_id"] = ""
    out["members"] = members[:16]

    nav_by_id = {item["id"]: dict(item) for item in DEFAULT_NAVIGATION}
    navigation = []
    seen = set()
    for item in src.get("navigation") or DEFAULT_NAVIGATION:
        if not isinstance(item, dict):
            continue
        nav_id = str(item.get("id") or "")
        if nav_id not in nav_by_id or nav_id in seen:
            continue
        base = nav_by_id[nav_id]
        base["label"] = str(item.get("label") or base["label"])[:24]
        base["icon"] = str(item.get("icon") or base["icon"])[:80]
        base["enabled"] = bool(item.get("enabled", True))
        navigation.append(base)
        seen.add(nav_id)
    for item in DEFAULT_NAVIGATION:
        if item["id"] not in seen:
            navigation.append(dict(item))
    out["navigation"] = navigation

    valid_sections = set(DEFAULT_HOME_SECTIONS)
    home_sections = []
    section_source = src.get("home_sections") if "home_sections" in src else DEFAULT_HOME_SECTIONS
    for section in section_source or []:
        if section in valid_sections and section not in home_sections:
            home_sections.append(section)
    out["home_sections"] = home_sections

    routines = []
    for idx, routine in enumerate(src.get("routines") or []):
        if not isinstance(routine, dict):
            continue
        title = str(routine.get("title") or "").strip()
        if not title:
            continue
        steps = []
        for step_idx, step in enumerate(routine.get("steps") or []):
            if isinstance(step, str):
                step = {"title": step}
            if not isinstance(step, dict):
                continue
            step_title = str(step.get("title") or "").strip()
            if not step_title:
                continue
            steps.append({
                "id": _clean_id(step.get("id"), f"step_{step_idx+1}"),
                "title": step_title[:80],
                "icon": str(step.get("icon") or "mdi:check-circle-outline")[:80],
                "points": max(0, min(100, int(step.get("points") or 0))),
            })
        raw_member_ids = routine.get("member_ids")
        if not isinstance(raw_member_ids, list):
            raw_member_ids = [routine.get("member_id")] if routine.get("member_id") else []
        member_ids = []
        for member_id in raw_member_ids:
            member_id = str(member_id or "")[:80]
            if member_id and member_id not in member_ids:
                member_ids.append(member_id)
        routines.append({
            "id": _clean_id(routine.get("id"), f"routine_{idx+1}"),
            "title": title[:80],
            "member_id": member_ids[0] if member_ids else "",
            "member_ids": member_ids[:16],
            "icon": str(routine.get("icon") or "mdi:progress-check")[:80],
            "days": [int(x) for x in (routine.get("days") if routine.get("days") is not None else [0,1,2,3,4,5,6]) if str(x).isdigit() and 0 <= int(x) <= 6],
            "time": str(routine.get("time") or "07:00")[:5],
            "duration_minutes": max(5, min(240, int(routine.get("duration_minutes") or 30))),
            "show_in_calendar": bool(routine.get("show_in_calendar", True)),
            "show_in_tasks": bool(routine.get("show_in_tasks", True)),
            "enabled": bool(routine.get("enabled", True)),
            "todo_entity": str(routine.get("todo_entity") or "")[:160],
            "completion_points": max(0, min(500, int(routine.get("completion_points", sum(s["points"] for s in steps))))),
            "steps": steps,
            **({'step_start_dates':{str(k):str(v) for k,v in routine['step_start_dates'].items() if isinstance(v,str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}',v)}} if isinstance(routine.get('step_start_dates'),dict) else {}),
            **normalize_schedule(routine),
            **normalize_routine_window(routine),
        })
    out["routines"] = routines

    smart_tasks = []
    for idx, task in enumerate(src.get("smart_tasks") or []):
        if not isinstance(task, dict):
            continue
        title = str(task.get("title") or "").strip()
        if not title:
            continue
        smart_tasks.append({
            "id": _clean_id(task.get("id"), f"task_{idx+1}"),
            "title": title[:100],
            "member_id": str(task.get("member_id") or "")[:80],
            "assignment": task.get("assignment") if task.get("assignment") in ("all", "choice") else "named",
            "repeat_mode": task.get("repeat_mode") if task.get("repeat_mode") in ("period","once") or (task.get("repeat_mode") == "after_approval" and task.get("assignment") == "choice") else "daily",
            "claim_scope": "per_member" if task.get("claim_scope")=="per_member" else "shared",
            "participant_count": _clamp_int(task.get('participant_count',1),1,16,1),
            "keep_until_done": task['keep_until_done'] if type(task.get('keep_until_done')) is bool else task.get('assignment')!='choice',
            "icon": str(task.get("icon") or "mdi:checkbox-marked-circle-outline")[:80],
            "points": max(0, min(500, int(task.get("points") or 0))),
            "days": [int(x) for x in (task.get("days") if task.get("days") is not None else [0,1,2,3,4,5,6]) if str(x).isdigit() and 0 <= int(x) <= 6],
            "due_time": str(task.get("due_time") or "")[:5],
            "show_in_calendar": bool(task.get("show_in_calendar", True)),
            "enabled": bool(task.get("enabled", True)),
            **({"_maintenance": task["_maintenance"]} if isinstance(task.get("_maintenance"), dict) else {}),
            **normalize_schedule(task),
        })
    out["smart_tasks"] = smart_tasks
    for task in smart_tasks:
        if task['participant_count']>1:task['claim_scope']='shared'
        if task['repeat_mode']=='after_approval':task['claim_scope']='shared'
        if task['assignment']=='choice':task['keep_until_done']=False

    rewards = []
    for idx, reward in enumerate(src.get("rewards") or []):
        if not isinstance(reward, dict):
            continue
        title = str(reward.get("title") or "").strip()
        if not title:
            continue
        reward_type = str(reward.get("reward_type") or "fixed").lower()
        if reward_type not in {"fixed", "wheel"}:
            reward_type = "fixed"
        cycle = str(reward.get("cycle") or "balance").lower()
        if cycle not in {"balance", "daily", "weekly", "monthly"}:
            cycle = "balance"
        # Radbeloningen werken als doorlopend puntensaldo: na oudergoedkeuring
        # worden de benodigde punten afgetrokken en kan later opnieuw gespaard worden.
        if reward_type == "wheel":
            cycle = "balance"
        wheel_options = []
        for option_idx, option in enumerate(reward.get("wheel_options") or []):
            if isinstance(option, str):
                option = {"title": option}
            if not isinstance(option, dict):
                continue
            option_title = str(option.get("title") or option.get("label") or "").strip()
            if not option_title:
                continue
            wheel_options.append({
                "id": _clean_id(option.get("id"), f"option_{option_idx+1}"),
                "title": option_title[:100],
            })
        rewards.append({
            "id": _clean_id(reward.get("id"), f"reward_{idx+1}"),
            "title": title[:100],
            "cost": max(1, min(100000, int(reward.get("cost") or (150 if reward.get("member_id")=="__family__" else 1)))),
            "icon": str(reward.get("icon") or ("mdi:ferris-wheel" if reward_type == "wheel" else "mdi:gift"))[:80],
            "member_id": str(reward.get("member_id") or "")[:80],
            "cycle": "balance" if reward.get("member_id")=="__family__" else cycle,
            "reward_type": reward_type,
            "wheel_options": wheel_options[:24],
            "image_url": reward_image_url(reward.get("image_url")),
        })
    out["rewards"] = rewards[:100]

    lists = []
    for idx, item in enumerate(src.get("lists") or []):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        lists.append({
            "id": _clean_id(item.get("id"), f"list_{idx+1}"),
            "title": title[:80],
            "icon": str(item.get("icon") or "mdi:format-list-checks")[:80],
            "color": str(item.get("color") or "#2E6CA5")[:20],
            "todo_entity": str(item.get("todo_entity") or "")[:160],
            **({'hero_image':countdowns.image(item.get('hero_image'))} if countdowns.image(item.get('hero_image')) else {}),
            **({'show_completed':True} if item.get('show_completed') is True else {}),
            **({'films':film_actions.normalize_films(item['films'])} if isinstance(item.get('films'),list) else {}),
            **({'countdown':countdowns.normalize(item['countdown']),'show_completed':True} if countdowns.normalize(item.get('countdown')) else {}),
        })
    out["lists"] = lists[:30]

    rules = []
    for idx, rule in enumerate(src.get("departure_rules") or []):
        if not isinstance(rule, dict):
            continue
        match = str(rule.get("match") or "").strip()
        if not match:
            continue
        checklist = [str(x).strip()[:80] for x in (rule.get("checklist") or []) if str(x).strip()]
        rules.append({
            "id": _clean_id(rule.get("id"), f"departure_{idx+1}"),
            "match": match[:80],
            "lead_minutes": max(0, min(360, int(rule.get("lead_minutes") or 45))),
            "checklist": checklist[:20],
            "icon": str(rule.get("icon") or "mdi:bag-personal")[:80],
        })
    out["departure_rules"] = rules[:30]

    out["home_entities"] = [str(x)[:160] for x in (src.get("home_entities") or []) if str(x).strip()][:40]
    out["notification_entities"] = [str(x)[:160] for x in (src.get("notification_entities") or []) if str(x).strip()][:40]
    out["push_targets"] = [
        str(x)[:160] for x in (src.get("push_targets") or [])
        if re.fullmatch(r"mobile_app_[a-zA-Z0-9_]+", str(x or ""))
    ][:20]
    out["push_reward_requests"] = bool(src.get("push_reward_requests", True))
    out["photos"] = [str(x)[:300] for x in (src.get("photos") or []) if str(x).strip()][:50]

    out["title"] = str(src.get("title") or "Familie")[:80]
    out["subtitle"] = str(src.get("subtitle") or "")[:120]
    out["weather"] = str(src.get("weather") or "")[:160]
    out["shopping_list"] = str(src.get("shopping_list") or "")[:160]
    out["meals_todo"] = str(src.get("meals_todo") or "")[:160]
    out["accent_color"] = str(src.get("accent_color") or "#2E6CA5")[:20]
    if out["accent_color"].lower() == "#08a5c8":
        out["accent_color"] = "#2E6CA5"
    for key, default, low, high in (
        ("background_overlay", 82, 0, 100),
        ("font_scale", 100, 80, 140),
        ("refresh_interval", 120, 30, 3600),
        ("calendar_refresh_minutes", 5, 1, 1440),
        ("max_tasks_per_member", 4, 1, 20),
        ("idle_minutes", 5, 0, 120),
    ):
        try:
            out[key] = max(low, min(high, int(src.get(key, default))))
        except (TypeError, ValueError):
            out[key] = default

    out["show_household_status"] = bool(src.get("show_household_status", True))
    out["idle_show_clock"] = bool(src.get("idle_show_clock", True))
    out["tasks_layout"] = src.get("tasks_layout") if src.get("tasks_layout") in ("stacked", "columns", "three_columns", "two_plus_one") else "two_plus_one"
    out["routines_layout"] = src.get("routines_layout") if src.get("routines_layout") in ("stacked", "columns", "three_columns") else "columns"
    out["fullscreen_mode"] = bool(src.get("fullscreen_mode", False))
    out["dashboard_managed"] = bool(src.get("dashboard_managed", False))
    out["dashboard_show_sidebar"] = bool(src.get("dashboard_show_sidebar", True))
    out["dashboard_title"] = str(src.get("dashboard_title") or "Family Hub")[:80]
    # Profiles contain display options only; never family/person data.
    display_keys = ("navigation", "home_sections", "tasks_layout", "routines_layout", "fullscreen_mode", "font_scale", "accent_color", "background_url", "background_overlay", "idle_minutes", "idle_show_clock", "photos")
    def display_values(value):
        value = value if isinstance(value, dict) else {}
        value = {k: v for k, v in value.items() if k in display_keys}
        for key in ("navigation", "home_sections", "photos"):
            if key in value and not isinstance(value[key], list):
                value.pop(key)
        if "navigation" in value:
            value["navigation"] = [x for x in value["navigation"][:20] if isinstance(x, dict)]
        for key in ("home_sections", "photos"):
            if key in value:
                value[key] = [x for x in value[key][:50] if isinstance(x, str)]
        for key in ("background_url", "accent_color"):
            if key in value:
                value[key] = str(value[key] or "")[:300]
        clean = normalize_settings({**out, **value, "display_profiles": [], "display_devices": []})
        return {k: clean[k] for k in display_keys if k in value and k in clean}
    def display_rows(key):
        result, seen = [], set()
        rows = src.get(key, [])
        for row in (rows[:100] if isinstance(rows, list) else []):
            if not isinstance(row, dict):
                continue
            ident = str(row.get("id", ""))[:80]
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", ident) or ident in seen:
                continue
            seen.add(ident)
            try:
                inches = max(1, min(120, float(row.get("inches", 24))))
                if not __import__("math").isfinite(inches): inches = 24
            except (TypeError, ValueError):
                inches = 24
            result.append({"id": ident, "name": str(row.get("name") or "Scherm")[:80], "inches": inches,
                           "orientation": "portrait" if row.get("orientation") == "portrait" else "landscape",
                           "profile_id": str(row.get("profile_id") or "")[:80], "values": display_values(row.get("values"))})
        return result
    out["display_profiles"] = display_rows("display_profiles")
    out["display_devices"] = display_rows("display_devices")
    out["version"] = 2
    return out


def load_settings():
    settings=dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        try:settings=normalize_settings(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except Exception as exc:
            print(f"[Family Hub] Could not read settings: {exc}",flush=True)
            raise
    return MAINTENANCE.overlay(settings) if 'MAINTENANCE' in globals() else settings


def notify_frontends(scope, revision):
    if not SUPERVISOR_TOKEN:
        return
    try:
        if scope in ('settings','progress','films'):
            ha_api('POST','states/sensor.family_hub_'+scope,{'state':str(revision),'attributes':{'friendly_name':'Family Hub '+scope,'icon':'mdi:account-group'}},timeout=5)
        ha_api("POST", "events/family_hub_updated", {"scope": scope, "revision": revision}, timeout=5)
    except Exception as exc:
        print(f"[Family Hub] Frontend update deferred: {exc}", flush=True)


PUBLIC_SETTINGS_LOCK=threading.RLock()

def publish_settings(settings):
    with PUBLIC_SETTINGS_LOCK:return _publish_settings(settings)

def _publish_settings(settings):
    payload = MAINTENANCE.overlay(settings) if 'MAINTENANCE' in globals() else dict(settings)
    payload["_app_version"] = APP_VERSION
    revision = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    previous = {}
    if PUBLIC_SETTINGS.exists():
        try: previous = json.loads(PUBLIC_SETTINGS.read_text(encoding="utf-8"))
        except (ValueError, OSError): pass
    payload["_settings_revision"] = revision
    tmp = PUBLIC_SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PUBLIC_SETTINGS)
    if previous.get("_settings_revision") != revision:
        notify_frontends("settings", revision)


def save_settings(settings):
    settings={**settings,'smart_tasks':[t for t in settings.get('smart_tasks',[]) if not isinstance(t,dict) or not t.get('_maintenance')]}
    settings = normalize_settings(settings)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_FILE)
    publish_settings(settings)
    return MAINTENANCE.overlay(settings) if 'MAINTENANCE' in globals() else settings


def ha_states():
    if not SUPERVISOR_TOKEN:
        return []
    req = urllib.request.Request(
        "http://supervisor/core/api/states",
        headers={
            "Authorization": f"Bearer {SUPERVISOR_TOKEN}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        print(f"[Family Hub] Home Assistant API error: {exc}", flush=True)
        return []


def grouped_entities():
    wanted = {"calendar", "todo", "person", "weather"}
    result = {domain: [] for domain in wanted}
    result["all"] = []
    for state in ha_states():
        entity_id = state.get("entity_id", "")
        domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
        attrs = state.get("attributes") or {}
        item = {
            "entity_id": entity_id,
            "name": attrs.get("friendly_name") or entity_id,
            "state": state.get("state", ""),
            "domain": domain,
            "unit": attrs.get("unit_of_measurement") or "",
            "icon": attrs.get("icon") or "",
        }
        if domain in wanted:
            result[domain].append(item)
        if domain not in {"automation", "script", "scene", "update", "button"}:
            result["all"].append(item)
    for key in result:
        result[key].sort(key=lambda x: str(x["name"]).lower())
    return result



def ha_api(method, path, payload=None, timeout=15):
    if not SUPERVISOR_TOKEN:
        raise RuntimeError("Home Assistant API token ontbreekt")
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"http://supervisor/core/api/{path.lstrip('/')}",
        data=body,
        method=method.upper(),
        headers={
            "Authorization": f"Bearer {SUPERVISOR_TOKEN}",
            "Content-Type": "application/json",
            "HA-Frontend-Base": "http://homeassistant.local",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Home Assistant API {exc.code}: {detail[:300]}") from exc


def _entity_slug(value):
    value = str(value or "").lower().strip()
    value = re.sub(r"[^a-z0-9]+", "_", value)
    return value.strip("_")


def _find_member_entity(domain, name):
    expected_slug = _entity_slug(name)
    for state in ha_states():
        entity_id = str(state.get("entity_id") or "")
        if not entity_id.startswith(domain + "."):
            continue
        friendly = str((state.get("attributes") or {}).get("friendly_name") or "")
        if friendly == name or entity_id == f"{domain}.{expected_slug}":
            return entity_id
    return ""


def _wait_for_member_entity(domain, name, timeout=12):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if entity_id := _find_member_entity(domain, name):
            return entity_id
        time.sleep(0.6)
    return ""


def _create_local_config_entry(handler, data):
    flow = ha_api("POST", "config/config_entries/flow", {"handler": handler})
    if flow.get("type") == "abort":
        return flow
    flow_id = flow.get("flow_id")
    if not flow_id:
        raise RuntimeError(f"Kon {handler} configuratie niet starten")
    result = ha_api("POST", f"config/config_entries/flow/{flow_id}", data)
    if result.get("type") not in ("create_entry", "abort"):
        raise RuntimeError(
            f"Onverwacht resultaat bij {handler}: {result.get('type') or 'onbekend'}"
        )
    return result


def ensure_local_calendar(member_name):
    display_name = f"Family Hub {member_name}"
    if entity_id := _find_member_entity("calendar", display_name):
        return entity_id
    result = _create_local_config_entry(
        "local_calendar",
        {"calendar_name": display_name, "import": "create_empty"},
    )
    if result.get("type") == "abort":
        print(
            f"[Family Hub] Local calendar already exists for {member_name}: {result.get('reason')}",
            flush=True,
        )
    entity_id = _wait_for_member_entity("calendar", display_name)
    if not entity_id:
        raise RuntimeError(f"Lokale agenda voor {member_name} is aangemaakt maar de entity werd niet gevonden")
    return entity_id


def ensure_local_todo(member_name):
    display_name = f"Family Hub {member_name}"
    if entity_id := _find_member_entity("todo", display_name):
        return entity_id
    result = _create_local_config_entry(
        "local_todo",
        {"todo_list_name": display_name},
    )
    if result.get("type") == "abort":
        print(
            f"[Family Hub] Local todo already exists for {member_name}: {result.get('reason')}",
            flush=True,
        )
    entity_id = _wait_for_member_entity("todo", display_name)
    if not entity_id:
        raise RuntimeError(f"Lokale takenlijst voor {member_name} is aangemaakt maar de entity werd niet gevonden")
    return entity_id


def provision_member_lists(settings):
    """Create local HA calendar/todo entities for members that have no link."""
    settings = normalize_settings(settings)
    provisioned = []
    warnings = []

    for member in settings.get("members", []):
        name = member.get("name") or "Gezinslid"

        if not member.get("calendar"):
            try:
                member["calendar"] = ensure_local_calendar(name)
                provisioned.append({"member": name, "type": "calendar", "entity_id": member["calendar"]})
            except Exception as exc:
                warnings.append(f"Agenda {name}: {exc}")

        if not member.get("todo"):
            try:
                member["todo"] = ensure_local_todo(name)
                provisioned.append({"member": name, "type": "todo", "entity_id": member["todo"]})
            except Exception as exc:
                warnings.append(f"Taken {name}: {exc}")

    return settings, provisioned, warnings


def sync_member_lists(delay=10):
    """Provision defaults for existing members after an App upgrade/start."""
    time.sleep(delay)
    settings = load_settings()
    if not settings.get("members"):
        return
    try:
        updated, provisioned, warnings = provision_member_lists(settings)
        if provisioned:
            save_settings(updated)
            print(
                f"[Family Hub] Provisioned {len(provisioned)} member calendar/todo entities",
                flush=True,
            )
        for warning in warnings:
            print(f"[Family Hub] Provision warning: {warning}", flush=True)
    except Exception as exc:
        print(f"[Family Hub] Member list provisioning failed: {exc}", flush=True)



POINTS_LOG_LOCK = threading.Lock()
POINTS_SUPPRESS_LOCK = threading.Lock()
POINTS_SUPPRESS = {}
REWARD_REQUEST_LOCK = threading.Lock()


class HomeAssistantWebSocket:
    """Small synchronous client for the Supervisor-proxied HA WebSocket API."""

    def __init__(self):
        self.ws = None
        self.next_id = 1

    def __enter__(self):
        if not SUPERVISOR_TOKEN:
            raise RuntimeError("Home Assistant API token ontbreekt")
        self.ws = websocket.create_connection(HA_WS_URL, timeout=12)
        hello = json.loads(self.ws.recv())
        if hello.get("type") != "auth_required":
            raise RuntimeError("Onverwachte Home Assistant WebSocket-handshake")
        self.ws.send(json.dumps({"type": "auth", "access_token": SUPERVISOR_TOKEN}))
        auth = json.loads(self.ws.recv())
        if auth.get("type") != "auth_ok":
            raise RuntimeError(auth.get("message") or "Home Assistant WebSocket-authenticatie mislukt")
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass

    def call(self, message):
        message = dict(message)
        message["id"] = self.next_id
        request_id = self.next_id
        self.next_id += 1
        self.ws.send(json.dumps(message))
        while True:
            raw = self.ws.recv()
            if not raw:
                raise RuntimeError("Home Assistant WebSocket-verbinding verbroken")
            response = json.loads(raw)
            if response.get("id") != request_id or response.get("type") != "result":
                continue
            if not response.get("success"):
                error = response.get("error") or {}
                raise RuntimeError(error.get("message") or error.get("code") or "Home Assistant API-fout")
            return response.get("result")



def load_runtime():
    if RUNTIME_FILE.exists():
        try:
            data = json.loads(RUNTIME_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


def save_runtime(runtime):
    tmp = RUNTIME_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(runtime, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(RUNTIME_FILE)


def available_push_targets():
    """Return Home Assistant Companion app notification services."""
    with HomeAssistantWebSocket() as ha:
        services = ha.call({"type": "get_services"}) or {}
    notify = services.get("notify") if isinstance(services, dict) else {}
    notify = notify if isinstance(notify, dict) else {}
    targets = []
    for service, info in sorted(notify.items()):
        if not str(service).startswith("mobile_app_"):
            continue
        info = info if isinstance(info, dict) else {}
        label = str(info.get("name") or "").strip()
        if not label:
            label = str(service)[len("mobile_app_"):].replace("_", " ").strip().title()
        targets.append({
            "service": str(service),
            "entity_id": f"notify.{service}",
            "name": label or str(service),
        })
    return targets


def send_push_notification(services, title, message, data=None):
    sent, errors = [], []
    available = {x["service"] for x in available_push_targets()}
    for service in services or []:
        service = str(service or "")
        if service not in available:
            errors.append(f"{service}: niet beschikbaar")
            continue
        try:
            payload = {"title": str(title or "Family Hub"), "message": str(message or "")}
            if data:
                payload["data"] = data
            ha_service("notify", service, payload)
            sent.append(service)
        except Exception as exc:
            errors.append(f"{service}: {exc}")
    return {"sent": sent, "errors": errors}


def load_reward_requests():
    try:
        with REWARD_REQUEST_LOCK:
            if not REWARD_REQUESTS_FILE.exists():
                return {}
            raw = json.loads(REWARD_REQUESTS_FILE.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception as exc:
        print(f"[Family Hub] Reward request read warning: {exc}", flush=True)
        return {}


def save_reward_requests(requests):
    with REWARD_REQUEST_LOCK:
        tmp = REWARD_REQUESTS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(requests, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(REWARD_REQUESTS_FILE)


def _reward_period_key(cycle, moment=None):
    moment = moment or datetime.now().astimezone()
    cycle = str(cycle or "balance")
    if cycle == "daily":
        return moment.strftime("%Y-%m-%d")
    if cycle == "weekly":
        monday = moment - timedelta(days=moment.weekday())
        return monday.strftime("%Y-%m-%d")
    if cycle == "monthly":
        return moment.strftime("%Y-%m")
    return "balance"


def _reward_date_in_cycle(value, cycle):
    text = str(value or "")[:10]
    if not text:
        return False
    try:
        moment = datetime.strptime(text, "%Y-%m-%d").astimezone()
    except ValueError:
        return False
    return _reward_period_key(cycle, moment) == _reward_period_key(cycle)


def _member_reward_score(member, cycle):
    if cycle == "balance":
        entity_id = str(member.get("points_entity") or "")
        if not entity_id:
            return 0
        state = next((x for x in ha_states() if x.get("entity_id") == entity_id), None)
        try:
            return max(0, int(round(float((state or {}).get("state", 0)))))
        except (TypeError, ValueError):
            return 0

    todo_entity = str(member.get("todo") or "")
    if not todo_entity:
        return 0
    total = 0
    for item in get_todo_items(todo_entity, ["completed"]):
        meta = _fh_meta(item)
        if not meta or meta.get("kind") == "reward_claim":
            continue
        try:
            points = int(meta.get("points") or 0)
        except (TypeError, ValueError):
            points = 0
        date_value = meta.get("date") or item.get("due") or item.get("due_date") or item.get("due_datetime")
        if points and _reward_date_in_cycle(date_value, cycle):
            total += points
    return total


def _reward_claim_already_completed(member, reward):
    cycle = str(reward.get("cycle") or "balance")
    if cycle == "balance" or not member.get("todo"):
        return False
    period_key = _reward_period_key(cycle)
    for item in get_todo_items(member["todo"], ["completed"]):
        meta = _fh_meta(item)
        if (
            meta.get("kind") == "reward_claim"
            and str(meta.get("reward_id") or "") == str(reward.get("id") or "")
            and str(meta.get("member_id") or "") == str(member.get("id") or "")
            and str(meta.get("period_key") or "") == period_key
        ):
            return True
    return False


def _reward_request_records():
    requests = load_reward_requests()
    # Keep the file bounded while preserving recent audit information.
    if len(requests) > 1000:
        ordered = sorted(
            requests.items(),
            key=lambda item: str((item[1] or {}).get("created_at") or ""),
        )
        requests = dict(ordered[-800:])
        save_reward_requests(requests)
    return requests


def scan_reward_requests():
    settings = load_settings()
    if not settings.get("push_reward_requests", True):
        return
    members = {str(m.get("id")): m for m in settings.get("members", [])}
    rewards = {str(r.get("id")): r for r in settings.get("rewards", [])}
    requests = _reward_request_records()
    changed = False

    for member in members.values():
        todo_entity = str(member.get("todo") or "")
        if not todo_entity:
            continue
        try:
            items = get_todo_items(todo_entity, ["needs_action"])
        except Exception:
            continue
        for item in items:
            meta = _fh_meta(item)
            if meta.get("kind") != "reward_claim" or not meta.get("request_id"):
                continue
            request_id = str(meta.get("request_id"))[:80]
            reward = rewards.get(str(meta.get("reward_id") or ""))
            if not reward:
                continue
            if reward.get("member_id") and str(reward.get("member_id")) != str(member.get("id")):
                continue
            cycle = str(reward.get("cycle") or "balance")
            period_key = str(meta.get("period_key") or _reward_period_key(cycle))
            if cycle != "balance" and period_key != _reward_period_key(cycle):
                continue
            score = _member_reward_score(member, cycle)
            cost = int(reward.get("cost") or 0)
            if score < cost or _reward_claim_already_completed(member, reward):
                continue

            record = requests.get(request_id)
            if not isinstance(record, dict):
                record = {
                    "request_id": request_id,
                    "status": "pending",
                    "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "member_id": member.get("id"),
                    "member_name": member.get("name"),
                    "reward_id": reward.get("id"),
                    "reward_title": reward.get("title"),
                    "reward_type": reward.get("reward_type") or "fixed",
                    "wheel_result": str(meta.get("wheel_result") or "")[:100],
                    "cycle": cycle,
                    "period_key": period_key,
                    "cost": cost,
                    "todo_entity": todo_entity,
                    "todo_item": item.get("uid") or item.get("summary"),
                    "notified": False,
                    "notify_attempts": 0,
                }
                requests[request_id] = record
                changed = True

            if record.get("status") != "pending" or record.get("notified"):
                continue

            targets = settings.get("push_targets") or []
            if not targets:
                continue
            action_approve = f"FH_REWARD_APPROVE_{request_id}"
            action_deny = f"FH_REWARD_DENY_{request_id}"
            wheel_result = str(meta.get("wheel_result") or "").strip()
            if reward.get("reward_type") == "wheel" and wheel_result:
                push_message = (
                    f"{member.get('name')} draaide ‘{reward.get('title')}’ en won "
                    f"‘{wheel_result}’. Goedkeuren voor {cost} punten?"
                )
            else:
                push_message = f"{member.get('name')} wil ‘{reward.get('title')}’ verzilveren ({cost} punten)."
            result = send_push_notification(
                targets,
                "Beloning aanvragen ⭐",
                push_message,
                {
                    "tag": f"family_hub_reward_{request_id}",
                    "actions": [
                        {"action": action_approve, "title": "Akkoord"},
                        {"action": action_deny, "title": "Afwijzen", "destructive": True},
                    ],
                },
            )
            record["notify_attempts"] = int(record.get("notify_attempts") or 0) + 1
            record["last_notify_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
            record["notified"] = bool(result.get("sent"))
            record["notify_errors"] = result.get("errors") or []
            changed = True

    if changed:
        save_reward_requests(requests)


def _resolve_reward_request(request_id, approved):
    requests = _reward_request_records()
    record = requests.get(str(request_id))
    if not isinstance(record, dict) or record.get("status") != "pending":
        return False

    settings = load_settings()
    member = next((m for m in settings.get("members", []) if str(m.get("id")) == str(record.get("member_id"))), None)
    reward = next((r for r in settings.get("rewards", []) if str(r.get("id")) == str(record.get("reward_id"))), None)
    if not member or not reward:
        record["status"] = "invalid"
        record["resolved_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        requests[str(request_id)] = record
        save_reward_requests(requests)
        return False

    todo_entity = str(record.get("todo_entity") or member.get("todo") or "")
    todo_item = record.get("todo_item")
    if not todo_entity or not todo_item:
        return False

    if not approved:
        try:
            ha_service("todo", "remove_item", {"item": todo_item}, todo_entity)
        except Exception:
            pass
        record["status"] = "denied"
        record["resolved_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        requests[str(request_id)] = record
        save_reward_requests(requests)
        wheel_result = str(record.get("wheel_result") or "").strip()
        denied_label = f"‘{wheel_result}’ uit ‘{reward.get('title')}’" if wheel_result else f"‘{reward.get('title')}’"
        send_push_notification(
            settings.get("push_targets") or [],
            "Beloning afgewezen",
            f"De aanvraag van {member.get('name')} voor {denied_label} is afgewezen.",
            {"tag": f"family_hub_reward_{request_id}"},
        )
        return True

    cycle = str(reward.get("cycle") or "balance")
    cost = int(reward.get("cost") or 0)
    score = _member_reward_score(member, cycle)
    if score < cost or _reward_claim_already_completed(member, reward):
        try:
            ha_service("todo", "remove_item", {"item": todo_item}, todo_entity)
        except Exception:
            pass
        record["status"] = "expired"
        record["resolved_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        requests[str(request_id)] = record
        save_reward_requests(requests)
        send_push_notification(
            settings.get("push_targets") or [],
            "Beloning niet meer beschikbaar",
            f"‘{reward.get('title')}’ kan niet meer worden goedgekeurd; het puntensaldo of de periode is gewijzigd.",
            {"tag": f"family_hub_reward_{request_id}"},
        )
        return False

    if cycle == "balance":
        points_entity = str(member.get("points_entity") or "")
        target = max(0, score - cost)
        if points_entity:
            with POINTS_SUPPRESS_LOCK:
                POINTS_SUPPRESS[points_entity] = {"new_value": target, "until": time.time() + 10}
            ha_service("input_number", "set_value", {"value": target}, points_entity)
            wheel_result = str(record.get("wheel_result") or "").strip()
            reward_log_title = f"{reward.get('title')} → {wheel_result}" if wheel_result else reward.get("title")
            append_points_log(
                member,
                score,
                target,
                f"Beloning verzilverd: {reward_log_title}",
                "Family Hub beloning",
            )

    ha_service("todo", "update_item", {"item": todo_item, "status": "completed"}, todo_entity)
    record["status"] = "approved"
    record["resolved_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    requests[str(request_id)] = record
    save_reward_requests(requests)
    wheel_result = str(record.get("wheel_result") or "").strip()
    approved_label = f"‘{wheel_result}’ (rad: ‘{reward.get('title')}’)" if wheel_result else f"‘{reward.get('title')}’"
    send_push_notification(
        settings.get("push_targets") or [],
        "Beloning goedgekeurd 🎉",
        f"{member.get('name')} mag {approved_label} verzilveren.",
        {"tag": f"family_hub_reward_{request_id}"},
    )
    return True


def reward_request_scan_loop():
    time.sleep(8)
    while True:
        try:
            scan_reward_requests()
        except Exception as exc:
            print(f"[Family Hub] Reward request scan failed: {exc}", flush=True)
        time.sleep(4)


def reward_notification_action_loop():
    """Handle Akkoord/Afwijzen actions from Home Assistant Companion notifications."""
    while True:
        ws = None
        try:
            if not SUPERVISOR_TOKEN:
                time.sleep(10)
                continue
            ws = websocket.create_connection(HA_WS_URL, timeout=40)
            hello = json.loads(ws.recv())
            if hello.get("type") != "auth_required":
                raise RuntimeError("Onverwachte WebSocket-handshake")
            ws.send(json.dumps({"type": "auth", "access_token": SUPERVISOR_TOKEN}))
            auth = json.loads(ws.recv())
            if auth.get("type") != "auth_ok":
                raise RuntimeError("WebSocket-authenticatie mislukt")
            ws.send(json.dumps({"id": 1, "type": "subscribe_events", "event_type": "mobile_app_notification_action"}))
            ws.send(json.dumps({"id": 2, "type": "subscribe_events", "event_type": "state_changed"}))
            ws.send(json.dumps({"id": 3, "type": "subscribe_events", "event_type": "family_hub_chore_action"}))
            ws.send(json.dumps({"id": 4, "type": "subscribe_events", "event_type": "family_hub_chore_claim"}))
            ws.send(json.dumps({"id": 5, "type": "subscribe_events", "event_type": "family_hub_film_choice"}))
            heartbeat=100
            awaiting_pong=False
            while True:
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    if awaiting_pong:raise RuntimeError('Home Assistant heartbeat ontbreekt')
                    heartbeat+=1
                    ws.send(json.dumps({"id":heartbeat,"type":"ping"}))
                    awaiting_pong=True
                    continue
                awaiting_pong=False
                if not raw:
                    raise RuntimeError("WebSocket-verbinding verbroken")
                msg = json.loads(raw)
                if msg.get("type") != "event":
                    continue
                data = ((msg.get("event") or {}).get("data") or {})
                event=msg.get('event') or {}
                if event.get('event_type')=='state_changed':
                    if data.get('entity_id') in MAINTENANCE.source_ids:MAINTENANCE.wakeup.set()
                    if str(data.get('entity_id','')).startswith('todo.'):
                        PROGRESS.wakeup.set()
                    continue
                if event.get('event_type')=='family_hub_chore_claim':
                    chore_claims.handle(globals(),event)
                    continue
                if event.get('event_type')=='family_hub_film_choice':
                    FILMS.handle(event)
                    continue
                if event.get('event_type')=='family_hub_chore_action':
                    chore_actions.handle(globals(),event)
                    continue
                action = str(data.get("action") or "")
                if action.startswith("FH_REWARD_APPROVE_"):
                    _resolve_reward_request(action[len("FH_REWARD_APPROVE_"):], True)
                elif action.startswith("FH_REWARD_DENY_"):
                    _resolve_reward_request(action[len("FH_REWARD_DENY_"):], False)
                elif action.startswith("FH_CHORE_"):
                    try:
                        PROGRESS.resolve_notification(action)
                    except Exception as exc:
                        # Invalid/stale actions must not interrupt other notifications.
                        print(f"[Family Hub] Klusjesmelding niet verwerkt: {exc}", flush=True)
        except Exception as exc:
            print(f"[Family Hub] Reward notification listener reconnect: {exc}", flush=True)
            time.sleep(5)
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass


def load_points_log(limit=500):
    try:
        with POINTS_LOG_LOCK:
            if not POINTS_LOG_FILE.exists():
                return []
            data = json.loads(POINTS_LOG_FILE.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else []
    except Exception as exc:
        print(f"[Family Hub] Point log read warning: {exc}", flush=True)
        return []
    limit = max(1, min(2000, int(limit or 500)))
    return items[-limit:]


def append_points_log(member, old_value, new_value, reason="", source="Family Hub"):
    try:
        old_value = max(0, int(round(float(old_value or 0))))
        new_value = max(0, int(round(float(new_value or 0))))
    except (TypeError, ValueError):
        return None
    if old_value == new_value:
        return None
    entry = {
        "id": str(time.time_ns()),
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "member_id": str((member or {}).get("id") or ""),
        "member_name": str((member or {}).get("name") or ""),
        "entity_id": str((member or {}).get("points_entity") or ""),
        "old_value": old_value,
        "new_value": new_value,
        "delta": new_value - old_value,
        "reason": str(reason or "").strip()[:160],
        "source": str(source or "Family Hub").strip()[:80],
    }
    try:
        with POINTS_LOG_LOCK:
            items = []
            if POINTS_LOG_FILE.exists():
                try:
                    raw = json.loads(POINTS_LOG_FILE.read_text(encoding="utf-8"))
                    items = raw if isinstance(raw, list) else []
                except Exception:
                    items = []
            items.append(entry)
            items = items[-2000:]
            tmp = POINTS_LOG_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(POINTS_LOG_FILE)
        return entry
    except Exception as exc:
        print(f"[Family Hub] Point log write warning: {exc}", flush=True)
        return None


def _points_member_map():
    return {
        str(member.get("points_entity")): member
        for member in load_settings().get("members", [])
        if member.get("points_entity")
    }


def points_overview(limit=250):
    state_map = {
        str(state.get("entity_id")): state
        for state in ha_states()
        if str(state.get("entity_id") or "").startswith("input_number.")
    }
    members = []
    for member in load_settings().get("members", []):
        entity_id = str(member.get("points_entity") or "")
        if not entity_id:
            continue
        raw = (state_map.get(entity_id) or {}).get("state", 0)
        try:
            balance = max(0, int(round(float(raw))))
        except (TypeError, ValueError):
            balance = 0
        members.append({
            "id": member.get("id"),
            "name": member.get("name"),
            "color": member.get("color"),
            "role": member.get("role"),
            "points_entity": entity_id,
            "balance": balance,
        })
    log = list(reversed(load_points_log(limit)))
    return {"members": members, "log": log}


def adjust_member_points(member_id, mode, amount, reason=""):
    settings = load_settings()
    member = next((m for m in settings.get("members", []) if str(m.get("id")) == str(member_id)), None)
    if not member or not member.get("points_entity"):
        raise ValueError("Gezinslid of puntenhelper niet gevonden")
    entity_id = member["points_entity"]
    state = next((x for x in ha_states() if x.get("entity_id") == entity_id), None)
    try:
        current = max(0, int(round(float((state or {}).get("state", 0)))))
        amount = int(round(float(amount)))
    except (TypeError, ValueError) as exc:
        raise ValueError("Vul een geldig aantal punten in") from exc
    mode = str(mode or "add").lower()
    if mode == "add":
        target = max(0, current + abs(amount))
    elif mode == "subtract":
        target = max(0, current - abs(amount))
    elif mode == "set":
        target = max(0, amount)
    else:
        raise ValueError("Onbekende puntenactie")
    target = min(100000, target)
    if target == current:
        return {"member": member, "old_value": current, "new_value": target, "log": None}
    with POINTS_SUPPRESS_LOCK:
        POINTS_SUPPRESS[entity_id] = {"new_value": target, "until": time.time() + 10}
    try:
        ha_service("input_number", "set_value", {"value": target}, entity_id)
    except Exception:
        with POINTS_SUPPRESS_LOCK:
            POINTS_SUPPRESS.pop(entity_id, None)
        raise
    entry = append_points_log(
        member,
        current,
        target,
        reason or ("Saldo ingesteld" if mode == "set" else "Handmatige puntenaanpassing"),
        "Family Hub instellingen",
    )
    return {"member": member, "old_value": current, "new_value": target, "log": entry}


def points_state_watch_loop():
    """Keep an audit trail for every points helper change, regardless of where it originated."""
    while True:
        ws = None
        try:
            if not SUPERVISOR_TOKEN:
                time.sleep(10)
                continue
            ws = websocket.create_connection(HA_WS_URL, timeout=30)
            hello = json.loads(ws.recv())
            if hello.get("type") != "auth_required":
                raise RuntimeError("Onverwachte WebSocket-handshake")
            ws.send(json.dumps({"type": "auth", "access_token": SUPERVISOR_TOKEN}))
            auth = json.loads(ws.recv())
            if auth.get("type") != "auth_ok":
                raise RuntimeError("WebSocket-authenticatie mislukt")
            ws.send(json.dumps({"id": 1, "type": "subscribe_events", "event_type": "state_changed"}))
            while True:
                raw = ws.recv()
                if not raw:
                    raise RuntimeError("WebSocket-verbinding verbroken")
                msg = json.loads(raw)
                if msg.get("type") != "event":
                    continue
                data = ((msg.get("event") or {}).get("data") or {})
                entity_id = str(data.get("entity_id") or "")
                member = _points_member_map().get(entity_id)
                if not member:
                    continue
                old_state = (data.get("old_state") or {}).get("state")
                new_state = (data.get("new_state") or {}).get("state")
                try:
                    old_value = max(0, int(round(float(old_state))))
                    new_value = max(0, int(round(float(new_state))))
                except (TypeError, ValueError):
                    continue
                if old_value == new_value:
                    continue
                suppressed = False
                with POINTS_SUPPRESS_LOCK:
                    marker = POINTS_SUPPRESS.get(entity_id)
                    if marker and marker.get("until", 0) < time.time():
                        POINTS_SUPPRESS.pop(entity_id, None)
                        marker = None
                    if marker and int(marker.get("new_value", -1)) == new_value:
                        POINTS_SUPPRESS.pop(entity_id, None)
                        suppressed = True
                if suppressed:
                    continue
                append_points_log(
                    member,
                    old_value,
                    new_value,
                    "Punten toegekend" if new_value > old_value else "Punten afgetrokken",
                    "Family Hub / Home Assistant",
                )
        except Exception as exc:
            print(f"[Family Hub] Point watcher reconnect: {exc}", flush=True)
            time.sleep(5)
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass


def _friendly_entity(domain, friendly_name):
    return _find_member_entity(domain, friendly_name)


def ensure_named_todo(display_name):
    if entity_id := _friendly_entity("todo", display_name):
        return entity_id
    result = _create_local_config_entry("local_todo", {"todo_list_name": display_name})
    if result.get("type") not in ("create_entry", "abort"):
        raise RuntimeError(f"Kon takenlijst '{display_name}' niet aanmaken")
    entity_id = _wait_for_member_entity("todo", display_name)
    if not entity_id:
        raise RuntimeError(f"Takenlijst '{display_name}' is aangemaakt maar de entity werd niet gevonden")
    return entity_id


def ensure_points_helper(member_name):
    display_name = f"Family Hub punten {member_name}"
    with HomeAssistantWebSocket() as ha:
        items = ha.call({"type": "input_number/list"}) or []
        for item in items:
            if item.get("name") == display_name:
                return f"input_number.{item.get('id')}"
        created = ha.call({
            "type": "input_number/create",
            "name": display_name,
            "icon": "mdi:star-circle",
            "initial": 0,
            "min": 0,
            "max": 100000,
            "step": 1,
            "mode": "box",
            "unit_of_measurement": "punten",
        }) or {}
        helper_id = created.get("id")
        if not helper_id:
            raise RuntimeError(f"Puntenhelper voor {member_name} kon niet worden aangemaakt")
        return f"input_number.{helper_id}"


def provision_family_features(settings):
    settings, provisioned, warnings = provision_member_lists(settings)

    for member in settings.get("members", []):
        if not member.get("points_entity"):
            try:
                member["points_entity"] = ensure_points_helper(member["name"])
                provisioned.append({
                    "member": member["name"],
                    "type": "points",
                    "entity_id": member["points_entity"],
                })
            except Exception as exc:
                warnings.append(f"Punten {member['name']}: {exc}")

    if not settings.get("family_todo"):
        try:
            settings["family_todo"] = ensure_named_todo("Family Hub Gezinsbeloningen")
            provisioned.append({"type": "family", "entity_id": settings["family_todo"]})
        except Exception as exc:
            warnings.append(f"Gezinsbeloningen: {exc}")

    if not settings.get("shopping_list"):
        try:
            settings["shopping_list"] = ensure_named_todo("Family Hub Boodschappen")
            provisioned.append({"type": "shopping", "entity_id": settings["shopping_list"]})
        except Exception as exc:
            warnings.append(f"Boodschappen: {exc}")

    if not settings.get("meals_todo"):
        try:
            settings["meals_todo"] = ensure_named_todo("Family Hub Maaltijden")
            provisioned.append({"type": "meals", "entity_id": settings["meals_todo"]})
        except Exception as exc:
            warnings.append(f"Maaltijden: {exc}")

    lists = list(settings.get("lists") or [])
    if settings.get("shopping_list") and not any(x.get("id") == "shopping" for x in lists):
        lists.insert(0, {
            "id": "shopping",
            "title": "Boodschappen",
            "icon": "mdi:cart-outline",
            "color": "#43A66B",
            "todo_entity": settings["shopping_list"],
        })
    for item in lists:
        if not item.get("todo_entity"):
            try:
                item["todo_entity"] = ensure_named_todo(f"Family Hub {item['title']}")
                provisioned.append({
                    "type": "list",
                    "title": item["title"],
                    "entity_id": item["todo_entity"],
                })
            except Exception as exc:
                warnings.append(f"Lijst {item.get('title')}: {exc}")
    settings["lists"] = lists

    # Routines use each member's own calendar and task list from 0.8 onward.
    # Keep legacy routine.todo_entity values readable for older installations, but do not
    # create new dedicated routine lists.

    return normalize_settings(settings), provisioned, warnings


def _service_payload(result, entity_id):
    roots = [
        result,
        (result or {}).get("response") if isinstance(result, dict) else None,
        (result or {}).get("service_response") if isinstance(result, dict) else None,
        (result or {}).get("response_data") if isinstance(result, dict) else None,
    ]
    for root in [x for x in roots if isinstance(x, dict)]:
        if entity_id in root:
            return root[entity_id]
        response = root.get("response")
        if isinstance(response, dict) and entity_id in response:
            return response[entity_id]
    return {}


def ha_service(domain, service, service_data=None, entity_id=None, return_response=False):
    message = {
        "type": "call_service",
        "domain": domain,
        "service": service,
        "service_data": service_data or {},
        "return_response": bool(return_response),
    }
    if entity_id:
        message["target"] = {"entity_id": entity_id}
    with HomeAssistantWebSocket() as ha:
        return ha.call(message) or {}


def get_todo_items(entity_id, statuses=None):
    result = ha_service(
        "todo",
        "get_items",
        {"status": statuses or ["needs_action", "completed"]},
        entity_id,
        True,
    )
    payload = _service_payload(result, entity_id)
    return payload.get("items") or [] if isinstance(payload, dict) else []


def clear_todo(entity_id):
    try:
        items = get_todo_items(entity_id)
    except Exception:
        return
    for item in items:
        key = item.get("uid") or item.get("summary")
        if not key:
            continue
        try:
            ha_service("todo", "remove_item", {"item": key}, entity_id)
        except Exception:
            pass


def add_todo_item(entity_id, title, description="", due_date=None, due_time=None):
    data = {"item": title}
    if description:
        data["description"] = description
    if due_date and due_time:
        data["due_datetime"] = f"{due_date} {due_time}:00"
    elif due_date:
        data["due_date"] = due_date
    ha_service("todo", "add_item", data, entity_id)


def _fh_meta(item):
    description = str((item or {}).get("description") or "")
    if not description.startswith("FH_META:"):
        return {}
    try:
        value = json.loads(description[8:])
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def remove_generated_todo_items(entity_id, kind, routine_id=None, member_id=None, date=None):
    try:
        items = get_todo_items(entity_id, ["needs_action", "completed"])
    except Exception:
        return
    for item in items:
        meta = _fh_meta(item)
        if meta.get("kind") != kind:
            continue
        if routine_id and meta.get("routine_id") != routine_id:
            continue
        if member_id and meta.get("member_id") != member_id:
            continue
        if date and meta.get("date") != date:
            continue
        key = item.get("uid") or item.get("summary")
        if key:
            try:
                ha_service("todo", "remove_item", {"item": key}, entity_id)
            except Exception:
                pass


def add_calendar_event(entity_id, summary, date, start_time, duration_minutes=30, description=""):
    if not entity_id or not summary or not date or not start_time:
        return
    try:
        start = datetime.strptime(f"{date} {start_time}", "%Y-%m-%d %H:%M")
    except ValueError:
        return
    end = start + timedelta(minutes=max(5, int(duration_minutes or 30)))
    data = {
        "summary": summary,
        "start_date_time": start.strftime("%Y-%m-%d %H:%M:%S"),
        "end_date_time": end.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if description:
        data["description"] = description
    ha_service("calendar", "create_event", data, entity_id)


def _routine_fingerprint(routine):
    payload = {
        "title": routine.get("title"),
        "member_ids": routine.get("member_ids"),
        "days": routine.get("days"),
        "time": routine.get("time"),
        "duration_minutes": routine.get("duration_minutes"),
        "show_in_calendar": routine.get("show_in_calendar"),
        "show_in_tasks": routine.get("show_in_tasks"),
        "steps": routine.get("steps"),
    }
    if routine.get("schedule") == "dates":
        payload.update(schedule="dates", dates=routine.get("dates", []))
    return hashlib.sha1(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:10]


def build_suggestions(settings):
    suggestions = []
    members = {m.get("id"): m for m in settings.get("members", [])}
    routines = settings.get("routines", [])
    smart_tasks = settings.get("smart_tasks", [])

    assigned = set()
    for routine in routines:
        for member_id in routine.get("member_ids") or ([routine.get("member_id")] if routine.get("member_id") else []):
            assigned.add(member_id)

    for member in members.values():
        if member.get("role") == "child" and member.get("id") not in assigned:
            suggestions.append({
                "id": f"morning:{member['id']}",
                "type": "routine_template",
                "title": f"Ochtendroutine voor {member['name']}",
                "reason": "Er staat nog geen routine voor dit kind. Een korte ochtendroutine geeft houvast en kan later eenvoudig worden aangepast.",
                "action_label": "Ochtendroutine maken",
                "payload": {
                    "title": "Opstaan en naar school",
                    "member_ids": [member["id"]],
                    "icon": "mdi:weather-sunset-up",
                    "days": [0,1,2,3,4],
                    "time": "07:00",
                    "duration_minutes": 45,
                    "show_in_calendar": True,
                    "show_in_tasks": True,
                    "steps": [
                        {"title":"Aankleden","icon":"mdi:tshirt-crew","points":1},
                        {"title":"Ontbijten","icon":"mdi:food","points":1},
                        {"title":"Tandenpoetsen","icon":"mdi:toothbrush","points":1},
                        {"title":"Tas pakken","icon":"mdi:bag-personal","points":1},
                    ],
                },
            })

    groups = defaultdict(list)
    for task in smart_tasks:
        if not task.get("enabled", True) or not task.get("member_id"):
            continue
        due = str(task.get("due_time") or "")
        try:
            hour = int(due[:2]) if due else 12
        except ValueError:
            hour = 12
        period = "ochtend" if hour < 10 else ("avond" if hour >= 17 else "dag")
        groups[(task.get("member_id"), period)].append(task)
    for (member_id, period), tasks in groups.items():
        if len(tasks) < 3:
            continue
        existing_titles = {
            str(step.get("title") or "").lower()
            for routine in routines
            if member_id in (routine.get("member_ids") or [routine.get("member_id")])
            for step in routine.get("steps", [])
        }
        candidates = [t for t in tasks if str(t.get("title") or "").lower() not in existing_titles]
        if len(candidates) < 3:
            continue
        member = members.get(member_id) or {}
        label = "Ochtendroutine" if period == "ochtend" else ("Avondroutine" if period == "avond" else "Dagelijkse routine")
        suggestions.append({
            "id": f"bundle:{member_id}:{period}",
            "type": "bundle_tasks",
            "title": f"Bundel {len(candidates)} taken voor {member.get('name','gezinslid')}",
            "reason": f"Deze taken horen allemaal bij dezelfde {period}. Als routine staan ze overzichtelijk in één stappenplan.",
            "action_label": "Als routine bundelen",
            "payload": {
                "title": label,
                "member_ids": [member_id],
                "icon": "mdi:progress-check",
                "days": sorted(set(x for t in candidates for x in (t.get("days") or []))),
                "time": min([t.get("due_time") for t in candidates if t.get("due_time")] or ["07:00"]),
                "duration_minutes": 45,
                "show_in_calendar": True,
                "show_in_tasks": True,
                "steps": [{"title":t.get("title"),"icon":t.get("icon") or "mdi:check-circle-outline","points":t.get("points",0)} for t in candidates],
                "source_task_ids": [t.get("id") for t in candidates],
            },
        })

    for member in members.values():
        todo = member.get("todo")
        if not todo:
            continue
        try:
            items = get_todo_items(todo, ["needs_action", "completed"])
        except Exception:
            continue
        repeats = defaultdict(list)
        for item in items:
            meta = _fh_meta(item)
            if meta.get("kind") != "manual_task" or meta.get("member_id") != member.get("id"):
                continue
            summary = str(item.get("summary") or "").strip()
            date = str(meta.get("date") or "")
            if summary and date:
                repeats[summary.lower()].append((summary, date))
        existing = {str(t.get("title") or "").lower() for t in smart_tasks if t.get("member_id") == member.get("id")}
        for key, occurrences in repeats.items():
            dates = sorted(set(date for _, date in occurrences))
            if len(dates) < 3 or key in existing:
                continue
            weekdays = sorted(set(datetime.strptime(d, "%Y-%m-%d").weekday() for d in dates if re.match(r"^\d{4}-\d{2}-\d{2}$", d)))
            title = occurrences[0][0]
            suggestions.append({
                "id": f"repeat:{member['id']}:{hashlib.sha1(key.encode()).hexdigest()[:8]}",
                "type": "repeated_task",
                "title": f"Maak ‘{title}’ automatisch",
                "reason": f"Je hebt deze taak al op {len(dates)} verschillende dagen voor {member['name']} toegevoegd.",
                "action_label": "Terugkerende taak maken",
                "payload": {
                    "title": title,
                    "member_id": member["id"],
                    "icon": "mdi:checkbox-marked-circle-outline",
                    "points": 0,
                    "days": weekdays or [0,1,2,3,4,5,6],
                    "due_time": "",
                    "enabled": True,
                },
            })

    return suggestions[:12]


def apply_suggestion(settings, suggestion_id):
    suggestions = build_suggestions(settings)
    suggestion = next((x for x in suggestions if x.get("id") == suggestion_id), None)
    if not suggestion:
        raise RuntimeError("Deze aanbeveling is niet meer beschikbaar.")
    payload = dict(suggestion.get("payload") or {})
    kind = suggestion.get("type")
    if kind in {"routine_template", "bundle_tasks"}:
        payload.pop("source_task_ids", None)
        payload["id"] = _clean_id(f"routine_{int(time.time())}", "routine")
        payload["steps"] = [
            {"id": _clean_id(f"step_{idx+1}_{int(time.time())}", f"step_{idx+1}"), **step}
            for idx, step in enumerate(payload.get("steps") or [])
        ]
        settings.setdefault("routines", []).append(payload)
        if kind == "bundle_tasks":
            source_ids = set((suggestion.get("payload") or {}).get("source_task_ids") or [])
            for task in settings.get("smart_tasks", []):
                if task.get("id") in source_ids:
                    task["enabled"] = False
    elif kind == "repeated_task":
        payload["id"] = _clean_id(f"task_{int(time.time())}", "task")
        settings.setdefault("smart_tasks", []).append(payload)
    else:
        raise RuntimeError("Onbekend aanbevelingstype.")
    return normalize_settings(settings)


def cleanup_removed_routine_tasks(old_settings, new_settings):
    old_members = {m.get("id"): m for m in old_settings.get("members", [])}
    new_by_id = {r.get("id"): r for r in new_settings.get("routines", [])}

    for old_routine in old_settings.get("routines", []):
        routine_id = old_routine.get("id")
        if not routine_id:
            continue
        old_member_ids = set(old_routine.get("member_ids") or ([old_routine.get("member_id")] if old_routine.get("member_id") else []))
        new_routine = new_by_id.get(routine_id)
        if not new_routine or new_routine.get("enabled", True) is False or new_routine.get("show_in_tasks", True) is False:
            remove_for = old_member_ids
        else:
            new_member_ids = set(new_routine.get("member_ids") or ([new_routine.get("member_id")] if new_routine.get("member_id") else []))
            remove_for = old_member_ids - new_member_ids

        for member_id in remove_for:
            member = old_members.get(member_id) or {}
            if member.get("todo"):
                remove_generated_todo_items(
                    member["todo"],
                    "routine_step",
                    routine_id=routine_id,
                    member_id=member_id,
                )



GENERATION_LOCK = threading.RLock()


def sync_generated_content():
    # Scheduler and concurrent settings requests must not generate the same rows.
    with GENERATION_LOCK:
        return _sync_generated_content()


def _generated_items(entity_id):
    result = ha_service("todo", "get_items", {"status": ["needs_action", "completed"]}, entity_id, True)
    payload = _service_payload(result, entity_id)
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise RuntimeError("Takenlijst niet beschikbaar; geen nieuwe stappen aangemaakt")
    return payload["items"]


def _sync_generated_content():
    settings = load_settings()
    runtime = load_runtime()
    today = time.strftime("%Y-%m-%d")
    weekday = time.localtime().tm_wday
    changed = False

    members = {m.get("id"): m for m in settings.get("members", [])}

    for routine in settings.get("routines", []):
        if not routine.get("enabled", True) or not scheduled_on(routine, today):
            continue
        member_ids = routine.get("member_ids") or ([routine.get("member_id")] if routine.get("member_id") else [])
        fingerprint = _routine_fingerprint(routine)
        for member_id in member_ids:
            member = members.get(member_id) or {}
            if not member:
                continue
            key = f"routine-safe:{routine.get('id')}:{member_id}:{today}:{fingerprint}"
            if runtime.get(key):
                continue
            try:
                if routine.get("show_in_tasks", True) and member.get("todo"):
                    existing = _generated_items(member["todo"])
                    for step in routine.get("steps", []):
                        if routine.get('step_start_dates',{}).get(step.get('id'),'')>today:continue
                        matches = [item for item in existing if (meta := _fh_meta(item)).get("kind") == "routine_step" and meta.get("routine_id") == routine.get("id") and meta.get("member_id") == member_id and meta.get("date") == today and meta.get("step_id") == step.get("id")]
                        if matches:
                            # Retain completion, legacy credit metadata and stable UIDs.
                            for item in matches:
                                if item.get("summary") != step.get("title"):
                                    ha_service("todo", "update_item", {"item": item["uid"], "rename": step.get("title") or "Stap"}, member["todo"])
                            continue
                        meta = {
                            "kind": "routine_step",
                            "routine_id": routine.get("id"),
                            "routine_title": routine.get("title"),
                            "step_id": step.get("id"),
                            "member_id": member_id,
                            "points": 0,
                            "progress_version": 1,
                            "points_entity": member.get("points_entity") or "",
                            "date": today,
                        }
                        add_todo_item(
                            member["todo"],
                            step.get("title") or "Stap",
                            "FH_META:" + json.dumps(meta, separators=(",", ":")),
                            today,
                            routine.get("time") or None,
                        )
                calendar_key = f"routine-calendar:{routine.get('id')}:{member_id}:{today}"
                if routine.get("show_in_calendar", True) and member.get("calendar") and not runtime.get(calendar_key):
                    meta = {
                        "kind": "routine",
                        "routine_id": routine.get("id"),
                        "member_id": member_id,
                        "date": today,
                    }
                    add_calendar_event(
                        member["calendar"],
                        routine.get("title") or "Routine",
                        today,
                        routine.get("time") or "07:00",
                        routine.get("duration_minutes") or 30,
                        "FH_META:" + json.dumps(meta, separators=(",", ":")),
                    )
                    runtime[calendar_key] = int(time.time())
                runtime[key] = int(time.time())
                changed = True
            except Exception as exc:
                print(
                    f"[Family Hub] Routine sync failed for {routine.get('title')} / {member.get('name')}: {exc}",
                    flush=True,
                )

    for task in settings.get("smart_tasks", []):
        if not task.get("enabled", True) or not scheduled_on(task, today):
            continue
        repeat_claim = None
        if task.get('repeat_mode') == 'after_approval':
            repeat_claim = active_repeat_claim(task, PROGRESS.store.snapshot()['claims'])
            assigned_members = claim_members(repeat_claim) if repeat_claim else []
        else:
            assigned_members=PROGRESS.store.claimed_members(task,today) if task.get("assignment")=="choice" else task_members(task,members)
        round_id = repeat_claim.get('round_id') if repeat_claim else None
        task_date = repeat_claim['date'] if repeat_claim else today
        for assigned_id in assigned_members:
            member = members.get(assigned_id)
            if not member or not member.get("todo"):
                continue
            period = chore_period(task,today)
            key = f"smarttask:{task.get('id')}:{assigned_id}:{period}"
            if task.get('repeat_mode')!='period' and task.get("assignment", "named") == "named" and runtime.get(f"smarttask:{task.get('id')}:{today}"):
                continue
            if runtime.get(key) and task.get('assignment')!='choice':
                continue
            try:
                existing = _generated_items(member["todo"])
                if task.get('keep_until_done'):
                    jobs=PROGRESS.store.snapshot()['jobs'];closed=chore_closed_through(task,assigned_id,jobs)
                    unfinished=any((m:=_fh_meta(item)).get('kind')=='smart_task' and m.get('task_id')==task['id'] and m.get('member_id')==assigned_id and closed<str(m.get('date',''))<=today and scheduled_on(task,m['date']) for item in existing)
                    if closed>=today or unfinished:continue
                if any((meta := _fh_meta(item)).get("kind") == "smart_task" and meta.get("task_id") == task.get("id") and meta.get("member_id") == assigned_id and (meta.get('round_id') == round_id if round_id else not meta.get('round_id') and same_chore_period(task,meta.get('date'),today)) for item in existing):
                    runtime[key] = int(time.time()); changed = True
                    continue
                meta = {
                    "kind": "smart_task",
                    "task_id": task.get("id"),
                    "member_id": assigned_id,
                    "points": 0,
                    "progress_version": 1,
                    "points_entity": member.get("points_entity") or "",
                    "date": task_date,
                    **({"round_id": round_id} if round_id else {}),
                }
                add_todo_item(
                    member["todo"],
                    task.get("title") or "Taak",
                    "FH_META:" + json.dumps(meta, separators=(",", ":")),
                    task_date,
                    task.get("due_time") or None,
                )
                runtime[key] = int(time.time())
                changed = True
            except Exception as exc:
                print(f"[Family Hub] Smart task sync failed for {task.get('title')}: {exc}", flush=True)

    # These shared lists are persistent; completing a date never awards stars.
    for shared in settings.get('lists', []):
        if not (shared.get('countdown') or shared.get('films')) or not shared.get('todo_entity'):
            continue
        try:
            rows = _generated_items(shared['todo_entity'])
            descriptions = {row.get('description') for row in rows}
            seeds = [('FH_COUNTDOWN:' + shared['id'] + ':' + day['date'], day['date'] + ' · ' + day['title'], False) for day in shared.get('countdown', {}).get('days', [])]
            seeds += [('FH_FILM:' + film['id'], film['title'], film.get('initial_watched', False)) for film in shared.get('films', [])]
            for marker, title, watched in seeds:
                if marker not in descriptions:
                    add_todo_item(shared['todo_entity'], title, marker)
                    descriptions.add(marker)
                    if watched:
                        item = next((row for row in _generated_items(shared['todo_entity']) if row.get('description') == marker), None)
                        if item:
                            ha_service('todo', 'update_item', {'item': item['uid'], 'status': 'completed'}, shared['todo_entity'])
        except Exception as exc:
            print(f"[Family Hub] Countdown sync failed for {shared.get('id')}: {exc}", flush=True)

    # Keep only about 45 days of generation markers.
    cutoff = time.time() - (45 * 86400)
    for key, value in list(runtime.items()):
        if isinstance(value, (int, float)) and value < cutoff:
            runtime.pop(key, None)
            changed = True

    if changed:
        save_runtime(runtime)


def family_scheduler_loop():
    time.sleep(12)
    while True:
        try:
            settings = load_settings()
            updated, provisioned, warnings = provision_family_features(settings)
            if provisioned:
                save_settings(updated)
                print(f"[Family Hub] Provisioned {len(provisioned)} Family Hub entities", flush=True)
            for warning in warnings:
                print(f"[Family Hub] Provision warning: {warning}", flush=True)
            sync_generated_content()
        except Exception as exc:
            print(f"[Family Hub] Background sync failed: {exc}", flush=True)
        time.sleep(60)


def normalize_remote_calendar_url(url):
    raw = html.unescape(str(url or "")).strip()
    raw = raw.strip(" \t\r\n'\"<>")
    raw = re.sub(r"\\s+", "", raw)
    if raw.startswith("webcal://"):
        raw = "https://" + raw[len("webcal://"):]
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Gebruik een geldige https:// of webcal:// agenda-link.")

    host = parsed.netloc.lower().split(":", 1)[0]
    path = parsed.path.lower()
    if host in {"calendar.google.com", "www.google.com"} and "/calendar/ical/" not in path:
        raise ValueError(
            "Dit is een Google Agenda-deellink, geen iCal/ICS-link. "
            "Open Google Agenda op een computer en ga naar Instellingen → kies de agenda → "
            "Agenda integreren. Kopieer daar 'Geheim adres in iCal-indeling' "
            "(of 'Openbaar adres in iCal-indeling' voor een openbare agenda)."
        )
    return raw


def inspect_remote_calendar_url(url, verify_ssl=True, username=None, password=None):
    parsed = urlparse(url)
    host = parsed.hostname or parsed.netloc or "onbekend"
    headers = {
        "User-Agent": f"VANDEREIJT.COM Family Hub/{APP_VERSION}",
        "Accept": "text/calendar,text/plain;q=0.9,*/*;q=0.1",
    }
    if username is not None:
        token = base64.b64encode(f"{username}:{password or ''}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {token}"
    request = urllib.request.Request(
        url,
        headers=headers,
        method="GET",
    )
    context = ssl.create_default_context() if verify_ssl else ssl._create_unverified_context()
    try:
        with urllib.request.urlopen(request, timeout=35, context=context) as response:
            status = int(response.getcode() or 200)
            final_url = response.geturl() or url
            final_host = urlparse(final_url).hostname or host
            content_type = str(response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            body = response.read(262144)
    except urllib.error.HTTPError as exc:
        status = int(getattr(exc, "code", 0) or 0)
        if status in {401, 403}:
            raise RuntimeError(f"De agenda-server weigert toegang (HTTP {status}). Controleer of dit echt de geheime/openbare iCal-link is.") from exc
        if status == 404:
            raise RuntimeError("De agenda-link bestaat niet (HTTP 404). Waarschijnlijk is dit niet de juiste iCal/ICS-link.") from exc
        raise RuntimeError(f"De agenda-server antwoordt met HTTP {status or 'fout'}. Controleer de iCal/ICS-link.") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        low = str(reason).lower()
        if isinstance(reason, ssl.SSLCertVerificationError) or "certificate verify failed" in low:
            raise RuntimeError(
                "Het SSL-certificaat van de agenda-server kan niet worden gecontroleerd. "
                "Laat 'SSL-certificaat controleren' aan voor publieke agenda's; zet het alleen uit als je deze server vertrouwt."
            ) from exc
        if isinstance(reason, socket.gaierror) or "name or service not known" in low or "temporary failure in name resolution" in low:
            raise RuntimeError(f"De host '{host}' kan niet via DNS worden gevonden vanuit Home Assistant.") from exc
        raise RuntimeError(f"De agenda-server is niet bereikbaar: {reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError("De agenda-server reageert niet binnen 35 seconden.") from exc
    except Exception as exc:
        raise RuntimeError(f"De agenda-link kon niet worden gecontroleerd: {type(exc).__name__}: {exc}") from exc

    text = body.decode("utf-8", errors="replace")
    compact = text.lstrip("\ufeff \t\r\n")
    if status < 200 or status >= 300:
        raise RuntimeError(f"De agenda-server antwoordt met HTTP {status}.")
    if compact.lower().startswith("<!doctype html") or compact.lower().startswith("<html"):
        raise RuntimeError(
            "Deze link opent een webpagina in plaats van een iCal/ICS-bestand. "
            "Gebruik de echte agenda-link die een bestand met BEGIN:VCALENDAR teruggeeft."
        )
    if "BEGIN:VCALENDAR" not in text[:65536].upper():
        detail = f" (Content-Type: {content_type})" if content_type else ""
        raise RuntimeError(
            "De link is bereikbaar, maar levert geen geldige iCal/ICS-agenda op"
            + detail
            + ". Gebruik de echte .ics/iCal-link."
        )

    return {
        "status": status,
        "host": host,
        "final_host": final_host,
        "content_type": content_type,
        "redirected": final_url != url,
        "valid_ics": True,
    }


def _remote_calendar_error(result):
    errors = result.get("errors") or {}
    code = errors.get("base") or next(iter(errors.values()), "")
    messages = {
        "invalid_ics_file": (
            "De link levert geen geldige iCal/ICS-agenda op. "
            "Gebruik niet de gewone deel- of browserlink, maar de echte .ics/iCal-link."
        ),
        "cannot_connect": "Home Assistant kan deze agenda-link niet bereiken. Controleer de URL en probeer opnieuw.",
        "timeout_connect": "De agenda-server reageert niet op tijd. Probeer het later opnieuw.",
        "forbidden": "De agenda-server weigert toegang tot deze link.",
        "invalid_auth": "De gebruikersnaam of het wachtwoord voor deze agenda is niet geldig.",
    }
    if code in messages:
        return messages[code]
    if result.get("step_id") == "auth":
        return (
            "Deze agenda vraagt HTTP Basic Authentication. "
            "Voeg hem voorlopig via Instellingen → Apparaten & diensten → Integratie toevoegen → Remote Calendar toe."
        )
    return f"Home Assistant kon de agenda niet toevoegen{': ' + str(code) if code else ''}."


def _remote_calendar_storage_map():
    """Read Remote Calendar config data without writing Home Assistant storage directly."""
    try:
        raw = json.loads(HA_CONFIG_ENTRIES_FILE.read_text(encoding="utf-8"))
        entries = ((raw.get("data") or {}).get("entries") or [])
    except Exception as exc:
        print(f"[Family Hub] Remote calendar storage read warning: {exc}", flush=True)
        return {}
    return {
        str(item.get("entry_id")): item
        for item in entries
        if isinstance(item, dict)
        and item.get("domain") == "remote_calendar"
        and item.get("entry_id")
    }


def _remote_calendar_entry(entry_id):
    entry_id = str(entry_id or "")
    return next((entry for entry in _remote_calendar_entries() if entry.get("entry_id") == entry_id), None)


def _remote_calendar_entity_map():
    with HomeAssistantWebSocket() as ha:
        registry = ha.call({"type": "config/entity_registry/list"}) or []
    grouped = defaultdict(list)
    for item in registry:
        entry_id = item.get("config_entry_id")
        entity_id = str(item.get("entity_id") or "")
        if entry_id and entity_id.startswith("calendar."):
            grouped[str(entry_id)].append(item)
    return grouped


def _remote_calendar_linked_members(entity_ids):
    wanted = set(entity_ids or [])
    return [
        {"id": member.get("id"), "name": member.get("name")}
        for member in load_settings().get("members", [])
        if member.get("calendar") in wanted
    ]


def external_calendars_overview():
    storage = _remote_calendar_storage_map()
    entity_map = _remote_calendar_entity_map()
    out = []
    for entry in _remote_calendar_entries():
        entry_id = str(entry.get("entry_id") or "")
        stored = storage.get(entry_id) or {}
        data = stored.get("data") if isinstance(stored.get("data"), dict) else {}
        entities = entity_map.get(entry_id, [])
        entity_ids = [x.get("entity_id") for x in entities if x.get("entity_id")]
        url = str(data.get("url") or "")
        parsed = urlparse(url) if url else None
        linked = _remote_calendar_linked_members(entity_ids)
        out.append({
            "entry_id": entry_id,
            "name": str(data.get("calendar_name") or entry.get("title") or "Externe agenda"),
            "title": str(entry.get("title") or ""),
            "state": str(entry.get("state") or "unknown"),
            "paused": bool(entry.get("disabled_by")),
            "disabled_by": entry.get("disabled_by"),
            "entity_id": entity_ids[0] if entity_ids else "",
            "entity_ids": entity_ids,
            "linked_members": linked,
            "host": (parsed.hostname or "") if parsed else "",
            "verify_ssl": data.get("verify_ssl", True) is not False,
            "has_auth": bool(data.get("username") or data.get("password")),
            "editable": bool(url),
        })
    return out


def external_calendar_details(entry_id):
    entry = _remote_calendar_entry(entry_id)
    if not entry:
        raise ValueError("Deze agenda bestaat niet meer in Home Assistant.")
    stored = _remote_calendar_storage_map().get(str(entry_id)) or {}
    data = stored.get("data") if isinstance(stored.get("data"), dict) else {}
    url = str(data.get("url") or "")
    if not url:
        raise RuntimeError(
            "Family Hub kan de bronlink van deze agenda niet uitlezen. "
            "Pauzeren en verwijderen kan wel; bewerken moet voor deze agenda via Home Assistant."
        )
    entities = _remote_calendar_registry_entities(entry_id)
    entity_ids = [x.get("entity_id") for x in entities if x.get("entity_id")]
    return {
        "entry_id": str(entry_id),
        "name": str(data.get("calendar_name") or entry.get("title") or "Externe agenda"),
        "url": url,
        "verify_ssl": data.get("verify_ssl", True) is not False,
        "has_auth": bool(data.get("username") or data.get("password")),
        "paused": bool(entry.get("disabled_by")),
        "entity_ids": entity_ids,
        "linked_members": _remote_calendar_linked_members(entity_ids),
    }


def _set_remote_calendar_paused(entry_id, paused):
    entry = _remote_calendar_entry(entry_id)
    if not entry:
        raise ValueError("Deze agenda bestaat niet meer in Home Assistant.")
    with HomeAssistantWebSocket() as ha:
        result = ha.call({
            "type": "config_entries/disable",
            "entry_id": str(entry_id),
            "disabled_by": "user" if paused else None,
        }) or {}
    return {
        "entry_id": str(entry_id),
        "paused": bool(paused),
        "require_restart": bool(result.get("require_restart")),
    }


def _relink_calendar_members(previous_entity_ids, new_entity_id, member_ids=None):
    settings = load_settings()
    previous = set(previous_entity_ids or [])
    member_ids = set(member_ids or [])
    changed = False
    for member in settings.get("members", []):
        member_id = member.get("id")
        current = member.get("calendar")
        if current in previous or current == new_entity_id:
            desired = new_entity_id if member_id in member_ids and new_entity_id else ""
            if current != desired:
                member["calendar"] = desired
                changed = True
        elif member_id in member_ids and new_entity_id and current != new_entity_id:
            member["calendar"] = new_entity_id
            changed = True
    return save_settings(settings) if changed else settings


def delete_remote_calendar(entry_id):
    entry = _remote_calendar_entry(entry_id)
    if not entry:
        raise ValueError("Deze agenda bestaat niet meer in Home Assistant.")
    entity_ids = [
        x.get("entity_id")
        for x in _remote_calendar_registry_entities(entry_id)
        if x.get("entity_id")
    ]
    ha_api("DELETE", f"config/config_entries/entry/{entry_id}", None, timeout=45)
    settings = _relink_calendar_members(entity_ids, "", [])
    return {"entry_id": str(entry_id), "settings": settings}


def edit_remote_calendar(entry_id, name, url, verify_ssl=True):
    entry = _remote_calendar_entry(entry_id)
    if not entry:
        raise ValueError("Deze agenda bestaat niet meer in Home Assistant.")

    storage = _remote_calendar_storage_map()
    stored = storage.get(str(entry_id)) or {}
    old_data = stored.get("data") if isinstance(stored.get("data"), dict) else {}
    old_url = str(old_data.get("url") or "")
    if not old_url:
        raise RuntimeError("Deze agenda kan niet veilig vanuit Family Hub worden bewerkt.")

    old_name = str(old_data.get("calendar_name") or entry.get("title") or "Externe agenda")
    old_verify = old_data.get("verify_ssl", True) is not False
    username = old_data.get("username")
    password = old_data.get("password")
    new_name = str(name or old_name).strip()[:80] or old_name
    new_url = normalize_remote_calendar_url(url or old_url)
    new_verify = verify_ssl is not False

    # Validate before removing the working entry.
    inspect_remote_calendar_url(
        new_url,
        verify_ssl=new_verify,
        username=username,
        password=password,
    )

    old_entities = [
        x.get("entity_id")
        for x in _remote_calendar_registry_entities(entry_id)
        if x.get("entity_id")
    ]
    linked_members = _remote_calendar_linked_members(old_entities)
    linked_ids = [x.get("id") for x in linked_members if x.get("id")]
    was_paused = bool(entry.get("disabled_by"))

    ha_api("DELETE", f"config/config_entries/entry/{entry_id}", None, timeout=45)
    time.sleep(0.8)
    try:
        created = create_remote_calendar(
            new_name,
            new_url,
            verify_ssl=new_verify,
            username=username,
            password=password,
        )
        ready = created.get("calendar") or {}
        new_entity = ready.get("entity_id") or ""
        new_entry_id = ready.get("entry_id") or ""
        settings = _relink_calendar_members(old_entities, new_entity, linked_ids)
        if was_paused and new_entry_id:
            _set_remote_calendar_paused(new_entry_id, True)
        return {
            "calendar": created,
            "settings": settings,
            "replaced_entry_id": str(entry_id),
            "entry_id": new_entry_id,
            "entity_id": new_entity,
            "paused": was_paused,
        }
    except Exception as edit_exc:
        try:
            restored = create_remote_calendar(
                old_name,
                old_url,
                verify_ssl=old_verify,
                username=username,
                password=password,
            )
            ready = restored.get("calendar") or {}
            restored_entity = ready.get("entity_id") or ""
            restored_entry = ready.get("entry_id") or ""
            _relink_calendar_members(old_entities, restored_entity, linked_ids)
            if was_paused and restored_entry:
                _set_remote_calendar_paused(restored_entry, True)
            raise RuntimeError(
                f"Wijzigen is niet gelukt ({edit_exc}). De oorspronkelijke agenda is automatisch hersteld."
            ) from edit_exc
        except RuntimeError as restore_status:
            if "automatisch hersteld" in str(restore_status):
                raise
            raise RuntimeError(
                f"Wijzigen is niet gelukt ({edit_exc}) en automatisch herstellen is ook mislukt ({restore_status}). "
                "Voeg de agenda opnieuw toe met de oorspronkelijke iCal-link."
            ) from edit_exc
        except Exception as restore_exc:
            raise RuntimeError(
                f"Wijzigen is niet gelukt ({edit_exc}) en automatisch herstellen is ook mislukt ({restore_exc}). "
                "Voeg de agenda opnieuw toe met de oorspronkelijke iCal-link."
            ) from edit_exc


def _remote_calendar_entries():
    with HomeAssistantWebSocket() as ha:
        return ha.call({"type": "config_entries/get", "domain": "remote_calendar"}) or []


def _remote_calendar_registry_entities(entry_id):
    with HomeAssistantWebSocket() as ha:
        entries = ha.call({"type": "config/entity_registry/list"}) or []
    return [
        item for item in entries
        if item.get("config_entry_id") == entry_id
        and str(item.get("entity_id") or "").startswith("calendar.")
    ]


def _remote_calendar_entry_for_name(calendar_name):
    wanted = str(calendar_name or "").strip().casefold()
    matches = [
        entry for entry in _remote_calendar_entries()
        if str(entry.get("title") or "").strip().casefold() == wanted
    ]
    return matches[-1] if matches else None


def _wait_for_entity_state(entity_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for state in ha_states():
            if state.get("entity_id") == entity_id:
                return state
        time.sleep(0.75)
    return None


def _link_calendar_to_matching_member(calendar_name, entity_id):
    settings = load_settings()
    wanted = str(calendar_name or "").strip().casefold()
    matched = None
    changed = False
    for member in settings.get("members", []):
        if str(member.get("name") or "").strip().casefold() != wanted:
            continue
        matched = member.get("name")
        if member.get("calendar") != entity_id:
            member["calendar"] = entity_id
            changed = True
        break
    if changed:
        save_settings(settings)
    return matched


def _ensure_remote_calendar_ready(entry, calendar_name):
    if not entry:
        raise RuntimeError(
            "De Remote Calendar-configuratie is aangemaakt, maar Family Hub kan de configuratie-entry niet terugvinden."
        )
    entry_id = entry.get("entry_id")
    if not entry_id:
        raise RuntimeError("De Remote Calendar-configuratie heeft geen geldig entry-ID.")

    registry = _remote_calendar_registry_entities(entry_id)
    if not registry:
        try:
            ha_api("POST", f"config/config_entries/entry/{entry_id}/reload", None, timeout=45)
        except Exception as exc:
            print(f"[Family Hub] Remote calendar reload warning: {exc}", flush=True)
        time.sleep(1.5)
        registry = _remote_calendar_registry_entities(entry_id)

    if not registry:
        latest = next((x for x in _remote_calendar_entries() if x.get("entry_id") == entry_id), entry)
        state = latest.get("state") or "onbekend"
        reason = latest.get("reason") or ""
        detail = f" ({reason})" if reason else ""
        raise RuntimeError(
            f"De agenda-configuratie bestaat in Home Assistant, maar er is geen calendar-entity aangemaakt. "
            f"Status van de integratie: {state}{detail}. Family Hub heeft automatisch geprobeerd de integratie opnieuw te laden."
        )

    reg = registry[0]
    entity_id = reg.get("entity_id")
    disabled_by = reg.get("disabled_by")
    if disabled_by:
        try:
            with HomeAssistantWebSocket() as ha:
                ha.call({
                    "type": "config/entity_registry/update",
                    "entity_id": entity_id,
                    "disabled_by": None,
                })
            ha_api("POST", f"config/config_entries/entry/{entry_id}/reload", None, timeout=45)
        except Exception as exc:
            raise RuntimeError(
                f"De agenda-entity {entity_id} bestaat, maar is uitgeschakeld ({disabled_by}) en kon niet automatisch worden ingeschakeld: {exc}"
            ) from exc

    state = _wait_for_entity_state(entity_id, timeout=18)
    if not state:
        try:
            ha_api("POST", f"config/config_entries/entry/{entry_id}/reload", None, timeout=45)
        except Exception as exc:
            print(f"[Family Hub] Second remote calendar reload warning: {exc}", flush=True)
        state = _wait_for_entity_state(entity_id, timeout=12)

    if not state:
        latest = next((x for x in _remote_calendar_entries() if x.get("entry_id") == entry_id), entry)
        integration_state = latest.get("state") or "onbekend"
        reason = latest.get("reason") or ""
        detail = f" ({reason})" if reason else ""
        raise RuntimeError(
            f"De agenda-entity {entity_id} bestaat wel, maar Home Assistant heeft hem nog niet geladen. "
            f"Integratiestatus: {integration_state}{detail}. Probeer de Remote Calendar-integratie in Home Assistant één keer te herladen."
        )

    linked_member = _link_calendar_to_matching_member(calendar_name, entity_id)
    return {
        "entry_id": entry_id,
        "entity_id": entity_id,
        "state": state.get("state"),
        "linked_member": linked_member,
    }


def create_remote_calendar(name, url, verify_ssl=True, username=None, password=None):
    calendar_name = str(name or "Externe agenda").strip()[:80] or "Externe agenda"
    calendar_url = normalize_remote_calendar_url(url)
    preflight = inspect_remote_calendar_url(
        calendar_url,
        verify_ssl=verify_ssl,
        username=username,
        password=password,
    )

    flow = ha_api("POST", "config/config_entries/flow", {"handler": "remote_calendar"})
    if flow.get("type") == "abort":
        raise RuntimeError(f"Remote Calendar kon niet worden gestart: {flow.get('reason') or 'onbekend'}")
    flow_id = flow.get("flow_id")
    if not flow_id:
        raise RuntimeError("Home Assistant kon Remote Calendar niet starten.")

    result = ha_api(
        "POST",
        f"config/config_entries/flow/{flow_id}",
        {
            "calendar_name": calendar_name,
            "url": calendar_url,
            "verify_ssl": bool(verify_ssl),
        },
        timeout=45,
    )
    if result.get("type") == "form" and result.get("step_id") == "auth" and username is not None:
        result = ha_api(
            "POST",
            f"config/config_entries/flow/{flow_id}",
            {"username": username, "password": password or ""},
            timeout=45,
        )
    if result.get("type") == "create_entry":
        entry = result.get("result") or _remote_calendar_entry_for_name(calendar_name)
        ready = _ensure_remote_calendar_ready(entry, calendar_name)
        return {"entry": result, "preflight": preflight, "calendar": ready}
    if result.get("type") == "abort":
        reason = result.get("reason") or "onbekend"
        if reason in {"already_configured", "already_in_progress"}:
            entry = (result.get("result") if isinstance(result.get("result"), dict) else None) or _remote_calendar_entry_for_name(calendar_name)
            if entry:
                ready = _ensure_remote_calendar_ready(entry, calendar_name)
                return {"entry": result, "preflight": preflight, "calendar": ready, "existing": True}
            raise RuntimeError(
                "Deze agenda is al aan Home Assistant toegevoegd, maar Family Hub kon de bestaande Remote Calendar-entry niet automatisch terugvinden. "
                "Controleer in Home Assistant onder Instellingen → Apparaten & diensten → Remote Calendar."
            )
        raise RuntimeError(f"Agenda kon niet worden toegevoegd: {reason}")
    if result.get("type") == "form":
        errors = result.get("errors") or {}
        code = errors.get("base") or next(iter(errors.values()), "")
        if code == "cannot_connect" and preflight.get("valid_ics"):
            redirect_note = " via een redirect" if preflight.get("redirected") else ""
            raise RuntimeError(
                "De link is vanaf Family Hub bereikbaar en bevat geldige ICS-data"
                + redirect_note
                + f" (HTTP {preflight.get('status')}, host {preflight.get('final_host')}). "
                "Home Assistant Remote Calendar weigert de verbinding echter zelf. "
                "Probeer alleen bij een vertrouwde eigen agenda-server de optie 'SSL-certificaat controleren' uit te zetten; "
                "bij Google/Outlook/iCloud moet SSL juist aan blijven."
            )
        raise RuntimeError(_remote_calendar_error(result))
    raise RuntimeError(_remote_calendar_error(result))


def family_hub_view(title="Family Hub"):
    return {
        "title": title,
        "path": DASHBOARD_VIEW_PATH,
        "panel": True,
        "cards": [
            {
                "type": "custom:family-hub-card",
                "config_url": "/local/family-hub/settings.json",
            }
        ],
    }


def family_hub_dashboard_config(title="Family Hub"):
    return {"views": [family_hub_view(title)]}


def _is_family_hub_view(view):
    try:
        cards = view.get("cards") or []
        return (
            view.get("path") == DASHBOARD_VIEW_PATH
            and cards
            and cards[0].get("type") == "custom:family-hub-card"
        )
    except (AttributeError, IndexError, TypeError):
        return False


def _is_family_hub_config(config):
    try:
        views = config.get("views") or []
        return len(views) == 1 and _is_family_hub_view(views[0])
    except (AttributeError, IndexError, TypeError):
        return False


def _family_hub_resources(resources):
    matches = []
    for resource in resources or []:
        raw = str(resource.get("url") or "")
        try:
            path = urlparse(raw).path if "://" in raw else raw.split("?", 1)[0]
        except Exception:
            path = raw.split("?", 1)[0]
        if path == CARD_RESOURCE_BASE or path.endswith("/family-hub-card.js"):
            matches.append(resource)
    return matches


def _find_family_hub_resource(resources):
    matches = _family_hub_resources(resources)
    for resource in matches:
        if str(resource.get("url") or "").split("?", 1)[0] == CARD_RESOURCE_BASE:
            return resource
    return matches[0] if matches else None


def _find_family_hub_dashboard(dashboards):
    for dashboard in dashboards or []:
        if dashboard.get("url_path") == DASHBOARD_URL_PATH:
            return dashboard
    return None


def _find_overview_view(config):
    for idx, view in enumerate((config or {}).get("views") or []):
        if view.get("path") == DASHBOARD_VIEW_PATH:
            return idx, view
    return None, None


def _load_overview_config(ha):
    try:
        return ha.call({"type": "lovelace/config", "force": True}) or {}
    except RuntimeError as exc:
        if "No config found" in str(exc) or "config_not_found" in str(exc):
            raise RuntimeError(
                "Het standaard Overzicht gebruikt nog een automatisch gegenereerde indeling. "
                "Maak of bewerk één keer een view in Overzicht zodat Home Assistant deze opslaat; "
                "daarna kan Family Hub veilig een view toevoegen zonder je bestaande Overzicht te vervangen."
            ) from exc
        raise


def _ensure_resource(ha):
    info = ha.call({"type": "lovelace/info"}) or {}
    if info.get("resource_mode") != "storage":
        raise RuntimeError(
            "Family Hub kan dashboardbronnen alleen automatisch beheren wanneer Home Assistant resources in storage-modus gebruikt."
        )
    resources = ha.call({"type": "lovelace/resources/list"}) or []
    matches = _family_hub_resources(resources)
    resource = _find_family_hub_resource(resources)
    if resource:
        resource_id = resource.get("id")
        if not resource_id:
            raise RuntimeError("Bestaande Family Hub resource heeft geen geldig ID")
        if resource.get("url") != CARD_RESOURCE_URL or resource.get("type") != "module":
            ha.call(
                {
                    "type": "lovelace/resources/update",
                    "resource_id": resource_id,
                    "url": CARD_RESOURCE_URL,
                    "res_type": "module",
                }
            )
        for duplicate in matches:
            duplicate_id = duplicate.get("id")
            if duplicate_id and duplicate_id != resource_id:
                try:
                    ha.call(
                        {
                            "type": "lovelace/resources/delete",
                            "resource_id": duplicate_id,
                        }
                    )
                    print(
                        f"[Family Hub] Removed legacy/duplicate Lovelace resource: {duplicate.get('url')}",
                        flush=True,
                    )
                except Exception as exc:
                    print(
                        f"[Family Hub] Could not remove duplicate resource {duplicate.get('url')}: {exc}",
                        flush=True,
                    )
    else:
        ha.call(
            {
                "type": "lovelace/resources/create",
                "url": CARD_RESOURCE_URL,
                "res_type": "module",
            }
        )


def _install_overview_view(ha, title):
    config = _load_overview_config(ha)
    views = list(config.get("views") or [])
    index, existing = _find_overview_view(config)
    view = family_hub_view(title)
    if existing is not None and not _is_family_hub_view(existing):
        raise RuntimeError(
            "In Overzicht bestaat al een andere view met pad 'family'. Family Hub overschrijft die niet."
        )
    if index is None:
        views.append(view)
    else:
        views[index] = view
    updated = dict(config)
    updated["views"] = views
    ha.call({"type": "lovelace/config/save", "config": updated})


def _remove_overview_view(ha):
    config = _load_overview_config(ha)
    views = list(config.get("views") or [])
    index, existing = _find_overview_view(config)
    if existing is None:
        return
    if not _is_family_hub_view(existing):
        raise RuntimeError("De view 'family' in Overzicht wordt niet door Family Hub beheerd.")
    del views[index]
    updated = dict(config)
    updated["views"] = views
    ha.call({"type": "lovelace/config/save", "config": updated})


def _read_sidebar_dashboard_config(ha):
    try:
        return ha.call({"type": "lovelace/config", "url_path": DASHBOARD_URL_PATH}) or {}
    except RuntimeError as exc:
        if "No config found" in str(exc) or "config_not_found" in str(exc):
            return {}
        raise


def _ensure_sidebar_dashboard(ha, title):
    dashboards = ha.call({"type": "lovelace/dashboards/list"}) or []
    dashboard = _find_family_hub_dashboard(dashboards)
    if dashboard:
        existing_config = _read_sidebar_dashboard_config(ha)
        if existing_config and not _is_family_hub_config(existing_config):
            raise RuntimeError(
                "Er bestaat al een ander dashboard met URL 'family-hub'. Family Hub overschrijft dat dashboard niet."
            )
        dashboard_id = dashboard.get("id")
        if not dashboard_id:
            raise RuntimeError("Bestaand Family Hub dashboard heeft geen geldig ID")
        # Deliberately omit 'icon': older/newer Home Assistant schemas differ here.
        ha.call(
            {
                "type": "lovelace/dashboards/update",
                "dashboard_id": dashboard_id,
                "title": title,
                "show_in_sidebar": True,
                "require_admin": False,
            }
        )
    else:
        ha.call(
            {
                "type": "lovelace/dashboards/create",
                "url_path": DASHBOARD_URL_PATH,
                "title": title,
                "show_in_sidebar": True,
                "require_admin": False,
                "mode": "storage",
            }
        )
    ha.call(
        {
            "type": "lovelace/config/save",
            "url_path": DASHBOARD_URL_PATH,
            "config": family_hub_dashboard_config(title),
        }
    )


def _remove_sidebar_dashboard(ha):
    dashboards = ha.call({"type": "lovelace/dashboards/list"}) or []
    dashboard = _find_family_hub_dashboard(dashboards)
    if not dashboard:
        return
    config = _read_sidebar_dashboard_config(ha)
    if config and not _is_family_hub_config(config):
        raise RuntimeError("Het dashboard 'family-hub' wordt niet door Family Hub beheerd.")
    dashboard_id = dashboard.get("id")
    if not dashboard_id:
        raise RuntimeError("Family Hub dashboard heeft geen geldig ID")
    ha.call({"type": "lovelace/dashboards/delete", "dashboard_id": dashboard_id})


def dashboard_status():
    settings = load_settings()
    status = {
        "available": False,
        "installed": False,
        "overview_installed": False,
        "sidebar_installed": False,
        "managed": bool(settings.get("dashboard_managed")),
        "show_in_sidebar": False,
        "title": settings.get("dashboard_title", "Family Hub"),
        "url": f"/lovelace/{DASHBOARD_VIEW_PATH}",
        "sidebar_url": f"/{DASHBOARD_URL_PATH}/{DASHBOARD_VIEW_PATH}",
        "resource_registered": False,
        "resource_mode": None,
        "error": None,
    }
    try:
        with HomeAssistantWebSocket() as ha:
            info = ha.call({"type": "lovelace/info"}) or {}
            status["resource_mode"] = info.get("resource_mode")
            resources = ha.call({"type": "lovelace/resources/list"}) or []
            status["resource_registered"] = bool(_find_family_hub_resource(resources))

            try:
                overview = ha.call({"type": "lovelace/config", "force": True}) or {}
                _, overview_view = _find_overview_view(overview)
                status["overview_installed"] = bool(
                    overview_view and _is_family_hub_view(overview_view)
                )
            except RuntimeError:
                status["overview_installed"] = False

            dashboards = ha.call({"type": "lovelace/dashboards/list"}) or []
            dashboard = _find_family_hub_dashboard(dashboards)
            if dashboard:
                sidebar_config = _read_sidebar_dashboard_config(ha)
                if not sidebar_config or _is_family_hub_config(sidebar_config):
                    status["sidebar_installed"] = True
                    status["show_in_sidebar"] = bool(
                        dashboard.get("show_in_sidebar", True)
                    )
                    status["title"] = dashboard.get("title") or status["title"]

            status["installed"] = status["overview_installed"]
            status["available"] = True
    except Exception as exc:
        status["error"] = str(exc)
    return status


def install_dashboard(title="Family Hub", show_in_sidebar=True):
    title = str(title or "Family Hub").strip()[:80] or "Family Hub"
    show_in_sidebar = bool(show_in_sidebar)
    ensure_dirs()

    with HomeAssistantWebSocket() as ha:
        _ensure_resource(ha)
        _install_overview_view(ha, title)
        if show_in_sidebar:
            _ensure_sidebar_dashboard(ha, title)
        else:
            _remove_sidebar_dashboard(ha)

    settings = load_settings()
    settings["dashboard_managed"] = True
    settings["dashboard_show_sidebar"] = show_in_sidebar
    settings["dashboard_title"] = title
    settings = save_settings(settings)
    return settings, dashboard_status()


def remove_dashboard():
    with HomeAssistantWebSocket() as ha:
        _remove_overview_view(ha)
        _remove_sidebar_dashboard(ha)

    settings = load_settings()
    settings["dashboard_managed"] = False
    settings["dashboard_show_sidebar"] = False
    settings = save_settings(settings)
    return settings, dashboard_status()


def sync_managed_dashboard(delay=8):
    """Keep managed Overview/sidebar entries current after an OTA App update."""
    time.sleep(delay)
    settings = load_settings()
    if not settings.get("dashboard_managed"):
        return
    try:
        install_dashboard(
            settings.get("dashboard_title", "Family Hub"),
            settings.get("dashboard_show_sidebar", True),
        )
        print("[Family Hub] Managed Overview view/dashboard synchronized", flush=True)
    except Exception as exc:
        print(f"[Family Hub] Managed dashboard sync failed: {exc}", flush=True)


def save_background(data_url):
    if not data_url:
        for path in WWW_DIR.glob("background.*"):
            try:
                path.unlink()
            except OSError:
                pass
        return ""
    if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        raise ValueError("Ongeldige afbeelding")
    header, encoded = data_url.split(",", 1)
    mime = header.split(";", 1)[0].split(":", 1)[1].lower()
    exts = {
        "image/jpeg": "jpg",
        "image/png": "png",
        "image/webp": "webp",
    }
    ext = exts.get(mime)
    if not ext:
        raise ValueError("Gebruik JPG, PNG of WebP")
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > 12 * 1024 * 1024:
        raise ValueError("Afbeelding is groter dan 12 MB")
    for path in WWW_DIR.glob("background.*"):
        try:
            path.unlink()
        except OSError:
            pass
    path = WWW_DIR / f"background.{ext}"
    path.write_bytes(raw)
    return f"/local/family-hub/background.{ext}?v={int(time.time())}"


def access_users():
    with HomeAssistantWebSocket() as ws:
        return ws.call({"type": "config/auth/list"})


FAMILY_ACCESS = FamilyHubAccess(DATA_DIR / "access.json", access_users)


class Handler(BaseHTTPRequestHandler):
    server_version = f"VANDEREIJT.COM-Family-Hub/{APP_VERSION}"

    def log_message(self, fmt, *args):
        print("[Family Hub] " + fmt % args, flush=True)

    def _json(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path, content_type=None):
        if not path.exists() or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        raw = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.end_headers()
        self.wfile.write(raw)

    def _authorize(self):
        try:
            user = FAMILY_ACCESS.authenticate(self.client_address[0], self.headers)
            FAMILY_ACCESS.require_admin(user)
            return user
        except AccessError as exc:
            if urlparse(self.path).path.rstrip("/") == "":
                body = ("<!doctype html><html lang='nl'><meta charset='utf-8'>"
                        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                        "<title>Family Hub - beheerrechten</title><body style='font:18px system-ui;padding:2rem'>"
                        "<h1>Family Hub-instellingen</h1><p>" + html.escape(str(exc)) +
                        "</p><p>Je Thuis-dashboard blijft beschikbaar.</p></body></html>").encode("utf-8")
                self.send_response(exc.status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._json(exc.status, {"ok": False, "error": str(exc)})
            return None

    def do_GET(self):
        path = urlparse(self.path).path.rstrip("/") or "/"
        user = self._authorize()
        if user is None:
            return
        if path == "/api/manual-tasks":
            try:
                return self._json(HTTPStatus.OK, {"ok": True, "tasks": PROGRESS.manual_overview()})
            except Exception:
                return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Taken tijdelijk niet beschikbaar"})
        if path == "/api/progress":
            return self._json(HTTPStatus.OK, {"ok": True, **PROGRESS.store.snapshot()})
        if path == "/api/access":
            try:
                return self._json(HTTPStatus.OK, FAMILY_ACCESS.overview(user))
            except AccessError as exc:
                return self._json(exc.status, {"ok": False, "error": str(exc)})
        if path == "/":
            return self._file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
        if path == "/api/settings":
            return self._json(HTTPStatus.OK, {"ok": True, "settings": load_settings()})
        if path == "/api/entities":
            return self._json(HTTPStatus.OK, {"ok": True, "entities": grouped_entities()})
        if path == "/api/points":
            try:
                result = points_overview(500)
                return self._json(HTTPStatus.OK, {"ok": True, **result})
            except Exception as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        if path == "/api/push-targets":
            try:
                return self._json(HTTPStatus.OK, {"ok": True, "targets": available_push_targets()})
            except Exception as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        if path == "/api/external-calendars":
            try:
                return self._json(HTTPStatus.OK, {"ok": True, "calendars": external_calendars_overview()})
            except Exception as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        if path == "/api/suggestions":
            return self._json(HTTPStatus.OK, {"ok": True, "suggestions": build_suggestions(load_settings())})
        if path == "/api/status":
            return self._json(HTTPStatus.OK, {
                "ok": True,
                "version": APP_VERSION,
                "card_installed": CARD_TARGET.exists(),
                "legacy_card_updated": LEGACY_CARD_TARGET.exists(),
                "settings_published": PUBLIC_SETTINGS.exists(),
                "homeassistant_api": bool(SUPERVISOR_TOKEN),
                "card_resource": "/local/family-hub/family-hub-card.js",
                "settings_url": "/local/family-hub/settings.json",
                "dashboard": dashboard_status(),
            })
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            if ".." in rel or rel.startswith("/"):
                return self.send_error(HTTPStatus.BAD_REQUEST)
            return self._file(STATIC_DIR / rel)
        self.send_error(HTTPStatus.NOT_FOUND)

    def _read_request_body(self, max_bytes=16 * 1024 * 1024):
        transfer_encoding = self.headers.get("Transfer-Encoding", "").lower()
        content_length = self.headers.get("Content-Length")

        if "chunked" in transfer_encoding:
            body = bytearray()
            while True:
                size_line = self.rfile.readline(128)
                if not size_line:
                    raise ValueError("Onvolledige chunked request")
                size_text = size_line.strip().split(b";", 1)[0]
                try:
                    size = int(size_text, 16)
                except ValueError as exc:
                    raise ValueError("Ongeldige chunkgrootte") from exc
                if size == 0:
                    while True:
                        trailer = self.rfile.readline(8192)
                        if trailer in (b"\r\n", b"\n", b""):
                            break
                    break
                if len(body) + size > max_bytes:
                    raise OverflowError("Verzoek te groot")
                chunk = self.rfile.read(size)
                if len(chunk) != size:
                    raise ValueError("Onvolledige chunk")
                body.extend(chunk)
                ending = self.rfile.read(2)
                if ending not in (b"\r\n", b"\n"):
                    raise ValueError("Ongeldige chunkafsluiting")
            return bytes(body)

        if content_length is None:
            raise ValueError("Request bevat geen Content-Length of chunked encoding")
        try:
            length = int(content_length)
        except ValueError as exc:
            raise ValueError("Ongeldige Content-Length") from exc
        if length > max_bytes:
            raise OverflowError("Verzoek te groot")
        if length < 0:
            raise ValueError("Ongeldige Content-Length")
        return self.rfile.read(length)

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/") or "/"
        user = self._authorize()
        if user is None:
            return
        if self.headers.get("X-Family-Hub-Request") != "1":
            return self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Ververs de Family Hub-instellingen en probeer opnieuw"})
        try:
            raw_body = self._read_request_body()
        except OverflowError:
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "Verzoek te groot"})
        except Exception as exc:
            print(f"[Family Hub] POST body error: {exc}", flush=True)
            return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})

        if not raw_body:
            return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Lege request ontvangen; instellingen zijn niet opgeslagen"})
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            print(f"[Family Hub] JSON error: {exc}; bytes={len(raw_body)}", flush=True)
            return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Ongeldige JSON"})

        if path == "/api/progress":
            try:
                return self._json(HTTPStatus.OK, PROGRESS.resolve(payload))
            except ProgressError as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except Exception:
                return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Verwerking tijdelijk niet beschikbaar; controleer opnieuw"})

        if path == "/api/reward-image":
            try:
                if not isinstance(payload, dict):raise ValueError("Ongeldige afbeelding")
                return self._json(HTTPStatus.OK, {"ok": True, "url": save_reward_image(WWW_DIR, payload.get("image_data"))})
            except ValueError as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except OSError:
                return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Afbeelding kon niet worden opgeslagen; probeer opnieuw"})

        if path == "/api/access":
            try:
                return self._json(HTTPStatus.OK, FAMILY_ACCESS.update(user, payload))
            except AccessError as exc:
                return self._json(exc.status, {"ok": False, "error": str(exc)})

        if path == "/api/settings":
            try:
                settings = payload.get("settings", payload)
                current = load_settings()
                if "background_data" in payload:
                    settings = dict(settings)
                    settings["background_url"] = save_background(payload.get("background_data"))
                elif "background_url" not in settings:
                    settings = dict(settings)
                    settings["background_url"] = current.get("background_url", "")
                incoming_members = settings.get("members", []) if isinstance(settings, dict) else []
                settings, provisioned, provision_warnings = provision_family_features(settings)
                cleanup_removed_routine_tasks(current, settings)
                settings = save_settings(settings)
                sync_generated_content()
                persisted = load_settings()
                if len(persisted.get("members", [])) != len(settings.get("members", [])):
                    raise RuntimeError("Controle na opslaan mislukt: gezinsleden niet correct bewaard")
                print(
                    f"[Family Hub] Settings saved: received_members={len(incoming_members) if isinstance(incoming_members, list) else 'invalid'} persisted_members={len(persisted.get('members', []))}",
                    flush=True,
                )
                return self._json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "settings": persisted,
                        "saved_members": len(persisted.get("members", [])),
                        "provisioned": provisioned,
                        "warnings": provision_warnings,
                    },
                )
            except Exception as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})


        if path == "/api/settings/section":
            try:
                section = str(payload.get("section") or "")
                allowed = {"members", "routines", "smart_tasks", "lists", "rewards", "departure_rules"}
                if section not in allowed:
                    raise ValueError("Onbekend onderdeel")
                current = load_settings()
                updated = dict(current)
                updated[section] = payload.get("value") or []
                if section != "members" and isinstance(payload.get("members"), list):
                    updated["members"] = payload.get("members") or []
                updated, provisioned, warnings = provision_family_features(updated)
                cleanup_removed_routine_tasks(current, updated)
                updated = save_settings(updated)
                sync_generated_content()
                return self._json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "settings": updated,
                        "section": section,
                        "provisioned": provisioned,
                        "warnings": warnings,
                    },
                )
            except Exception as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})

        if path == "/api/external-calendar":
            try:
                name = str(payload.get("name") or "Externe agenda").strip()
                url = str(payload.get("url") or "").strip()
                if not url:
                    raise ValueError("Vul een ICS/webcal URL in")
                verify_ssl = payload.get("verify_ssl", True) is not False
                result = create_remote_calendar(name, url, verify_ssl=verify_ssl)
                return self._json(HTTPStatus.OK, {"ok": True, "result": result})
            except Exception as exc:
                error = str(exc)
                print(f"[Family Hub] External calendar error: {error}", flush=True)
                return self._json(HTTPStatus.OK, {"ok": False, "error": error})

        if path == "/api/external-calendar/manage":
            try:
                action = str(payload.get("action") or "").strip().lower()
                entry_id = str(payload.get("entry_id") or "").strip()
                if not entry_id:
                    raise ValueError("Agenda-ID ontbreekt")
                if action == "details":
                    result = external_calendar_details(entry_id)
                    return self._json(HTTPStatus.OK, {"ok": True, "calendar": result})
                if action == "pause":
                    result = _set_remote_calendar_paused(entry_id, True)
                    return self._json(HTTPStatus.OK, {"ok": True, "result": result, "calendars": external_calendars_overview()})
                if action == "resume":
                    result = _set_remote_calendar_paused(entry_id, False)
                    return self._json(HTTPStatus.OK, {"ok": True, "result": result, "calendars": external_calendars_overview()})
                if action == "delete":
                    result = delete_remote_calendar(entry_id)
                    return self._json(HTTPStatus.OK, {"ok": True, "result": result, "settings": result.get("settings"), "calendars": external_calendars_overview()})
                if action == "edit":
                    name = str(payload.get("name") or "").strip()
                    url = str(payload.get("url") or "").strip()
                    if not name:
                        raise ValueError("Geef de agenda een naam")
                    if not url:
                        raise ValueError("Vul een ICS/webcal URL in")
                    verify_ssl = payload.get("verify_ssl", True) is not False
                    result = edit_remote_calendar(entry_id, name, url, verify_ssl=verify_ssl)
                    return self._json(HTTPStatus.OK, {"ok": True, "result": result, "settings": result.get("settings"), "calendars": external_calendars_overview()})
                raise ValueError("Onbekende agenda-actie")
            except Exception as exc:
                error = str(exc)
                print(f"[Family Hub] External calendar manage error: {error}", flush=True)
                return self._json(HTTPStatus.OK, {"ok": False, "error": error})

        if path == "/api/points/adjust":
            try:
                result = adjust_member_points(
                    payload.get("member_id"),
                    payload.get("mode"),
                    payload.get("amount"),
                    payload.get("reason"),
                )
                overview = points_overview(500)
                return self._json(HTTPStatus.OK, {"ok": True, "result": result, **overview})
            except Exception as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})

        if path == "/api/push-test":
            try:
                targets = [
                    str(x) for x in (payload.get("targets") or [])
                    if re.fullmatch(r"mobile_app_[a-zA-Z0-9_]+", str(x or ""))
                ]
                if not targets:
                    raise ValueError("Selecteer eerst minimaal één apparaat")
                result = send_push_notification(
                    targets,
                    "Family Hub testbericht",
                    "Pushmeldingen vanaf Family Hub werken op dit apparaat.",
                    {"tag": "family_hub_test"},
                )
                if not result.get("sent"):
                    raise RuntimeError("; ".join(result.get("errors") or ["Testmelding kon niet worden verstuurd"]))
                return self._json(HTTPStatus.OK, {"ok": True, "result": result})
            except Exception as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})

        if path == "/api/provision":
            try:
                current = load_settings()
                updated, provisioned, warnings = provision_family_features(current)
                updated = save_settings(updated)
                sync_generated_content()
                return self._json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "settings": updated,
                        "provisioned": provisioned,
                        "warnings": warnings,
                    },
                )
            except Exception as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})

        if path == "/api/suggestions/apply":
            try:
                suggestion_id = str(payload.get("id") or "")
                if not suggestion_id:
                    raise ValueError("Aanbeveling ontbreekt")
                current = load_settings()
                updated = apply_suggestion(current, suggestion_id)
                updated, provisioned, warnings = provision_family_features(updated)
                updated = save_settings(updated)
                sync_generated_content()
                return self._json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "settings": updated,
                        "provisioned": provisioned,
                        "warnings": warnings,
                        "suggestions": build_suggestions(updated),
                    },
                )
            except Exception as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})

        if path == "/api/dashboard/install":
            try:
                title = payload.get("title") or "Family Hub"
                show_in_sidebar = payload.get("show_in_sidebar", True)
                settings, status = install_dashboard(title, show_in_sidebar)
                return self._json(
                    HTTPStatus.OK,
                    {"ok": True, "settings": settings, "dashboard": status},
                )
            except Exception as exc:
                print(f"[Family Hub] Dashboard install error: {exc}", flush=True)
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})

        if path == "/api/dashboard/remove":
            try:
                settings, status = remove_dashboard()
                return self._json(
                    HTTPStatus.OK,
                    {"ok": True, "settings": settings, "dashboard": status},
                )
            except Exception as exc:
                print(f"[Family Hub] Dashboard remove error: {exc}", flush=True)
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})

        if path == "/api/background/remove":
            try:
                current = load_settings()
                current["background_url"] = save_background("")
                current = save_settings(current)
                return self._json(HTTPStatus.OK, {"ok": True, "settings": current})
            except Exception as exc:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})

        self.send_error(HTTPStatus.NOT_FOUND)


PROGRESS = ProgressBridge(globals())
MAINTENANCE = MaintenanceTasks(globals())
FILMS = film_actions.FilmBridge(globals())

def main():
    ensure_dirs()
    current = load_settings()
    save_settings(current)
    try:film_actions.ensure_script(globals());FILMS.publish()
    except Exception as exc:print('[Family Hub] Filmkoppeling instellen wordt opnieuw geprobeerd.',flush=True)
    try:chore_actions.ensure_script(globals())
    except Exception as exc:print(f'[Family Hub] Goedkeurknoppen instellen uitgesteld: {exc}',flush=True)
    print(f"[Family Hub] v{APP_VERSION} listening on {PORT}", flush=True)
    print(f"[Family Hub] Card: {CARD_TARGET}", flush=True)
    try:chore_claims.ensure_script(globals())
    except Exception as exc:print(f'[Family Hub] Klusjes kiezen instellen uitgesteld: {exc}',flush=True)
    threading.Thread(target=PROGRESS.loop, daemon=True).start()
    threading.Thread(target=FILMS.loop, daemon=True).start()
    threading.Thread(target=MAINTENANCE.loop, daemon=True).start()
    threading.Thread(target=family_scheduler_loop, daemon=True).start()
    threading.Thread(target=sync_managed_dashboard, daemon=True).start()
    threading.Thread(target=points_state_watch_loop, daemon=True).start()
    threading.Thread(target=reward_request_scan_loop, daemon=True).start()
    threading.Thread(target=reward_notification_action_loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
