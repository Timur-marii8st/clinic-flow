"""Non-ML queue estimate with calendar-aware service starts and bounded lookahead.

Not a promised appointment time: future arrivals, staff absences, clinical
priority and heterogeneous procedure durations are not predicted.
"""
from datetime import datetime
from math import ceil,isfinite
from statistics import median

from app.domain.queue_policy import eligible, now, seconds
from app.scheduling.calendar import read_calendar,availability,next_start
from .lookahead import score_options

MIN_SAMPLES=5

def percentile(values,q):
    if not values:return None
    return round(sorted(values)[max(0,ceil(q*len(values))-1)],1)


def estimate(con,room,ts=None):
    """Estimate a newly eligible, non-priority arrival behind current eligible work."""
    ts=ts or now()
    epoch=datetime.fromisoformat(ts).timestamp()
    cal,_,_=read_calendar(con,room)
    status=availability(cal,epoch)
    legs=con.execute("""SELECT started_at,ended_at FROM queue_legs
        WHERE room_id=? AND outcome='done' AND started_at IS NOT NULL AND ended_at IS NOT NULL
        ORDER BY ended_at DESC,id DESC LIMIT 100""",(room,)).fetchall()
    durations=[seconds(r['started_at'],r['ended_at']) for r in legs]
    samples=[v for v in durations if v is not None and v>0]
    rows=con.execute("SELECT * FROM tickets WHERE room_id=? AND status IN ('waiting','called','serving')",(room,)).fetchall()
    waiting=[r for r in rows if eligible(r,ts)]
    active=next((r for r in rows if r['status'] in ('called','serving')),None)
    result={'room_id':room,'eligible_waiting':len(waiting),'active':bool(active),
            'workload':len(waiting)+(1 if active else 0),'samples':len(samples),'eta_seconds':None,
            'service_median_seconds':None,'method':'insufficient_data','availability':status}
    if not status['can_start'] and status['next_open_at'] is None:
        result['method']='no_known_opening'
    if len(samples)<MIN_SAMPLES:return result
    typical=max(1.0,median(samples))
    remaining=0.0
    if active:
        remaining=typical
        if active['status']=='serving':
            leg=con.execute('SELECT started_at FROM queue_legs WHERE ticket_id=? AND ended_at IS NULL',(active['id'],)).fetchone()
            if leg and leg['started_at']:
                remaining=max(0.0,typical-(seconds(leg['started_at'],ts) or 0))
    result['service_median_seconds']=round(typical,1)
    # Existing calls/services can finish through a break; all subsequent starts
    # must fall in a working window. Unconfigured demo is continuous availability.
    cursor=epoch+remaining
    for _ in waiting:
        start=next_start(cal,cursor)
        if start is None:
            result['method']='no_known_opening'
            return result
        cursor=start+typical
    start=next_start(cal,cursor)
    if start is None:
        result['method']='no_known_opening'
        return result
    result.update(eta_seconds=round(max(0,start-epoch),1),
                  method='calendar_workload' if cal else 'median_workload')
    return result


def rank_choices(con,steps,allowed=None,plan=None,completed=None):
    candidates=[]
    cached={}
    ts=now()
    epoch=datetime.fromisoformat(ts).timestamp()
    def get(room):
        if room not in cached:cached[room]=estimate(con,room,ts)
        return cached[room]
    options=[]
    for step in steps:
        for room in step.rooms:
            if allowed is not None and room not in allowed:continue
            e=get(room)
            status=e['availability']
            if not status['can_start'] and status['next_open_at'] is None:continue
            options.append((step,room))
            candidates.append({'step_id':step.id,'step_label':step.label,**e,
                               'projected_route_seconds':None})
    method='eta' if candidates and all(c['eta_seconds'] is not None for c in candidates) else 'workload'
    # Only use projections when the entire remaining plan is bounded and
    # comparable. Never query rooms outside the doctor's authorized scope.
    if method=='eta' and plan is not None and completed is not None and len(plan.steps)-len(completed)<=8 and len(options)<=24:
        rooms={r for step in plan.steps if step.id not in completed for r in step.rooms
               if allowed is None or r in allowed}
        if len(rooms)<=24:
            all_est={r:get(r) for r in rooms}
            if all(e['eta_seconds'] is not None and e['service_median_seconds'] is not None for e in all_est.values()):
                free={r:epoch+e['eta_seconds'] for r,e in all_est.items()}
                service={r:e['service_median_seconds'] for r,e in all_est.items()}
                calendars={r:read_calendar(con,r)[0] for r in rooms}
                scores=score_options(plan,completed,options,epoch,free,service,lambda r,t:next_start(calendars[r],t))
                if scores and all(isfinite(v) for v in scores.values()):
                    method='route_lookahead'
                    for c in candidates:c['projected_route_seconds']=round(max(0,scores[c['step_id'],c['room_id']]-epoch),1)
    def score(c):
        if method=='route_lookahead':return (c['projected_route_seconds'],c['eta_seconds'],c['step_id'],c['room_id'])
        if method=='eta':return (c['eta_seconds'],c['step_id'],c['room_id'])
        a=c['availability']
        # With missing time observations prefer open rooms, then earliest known
        # opening, then comparable queue counts.
        return (not a['can_start'],a['next_open_at'] or '',c['workload'],c['step_id'],c['room_id'])
    candidates.sort(key=score)
    for i,c in enumerate(candidates):
        c['rank_method']=method
        c['recommended']=i==0
    return candidates
