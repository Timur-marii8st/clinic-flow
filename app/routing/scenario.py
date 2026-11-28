"""Finite-shift synthetic simulation with appointments, no-shows and breaks.

Same generated demand and per-stage durations for every policy in a replicate.
Policies see only expected service times, never sampled future durations.
"""
from dataclasses import dataclass
from math import inf,isfinite
from statistics import median
import random

import simpy
from pydantic import BaseModel,ConfigDict,Field,model_validator

from .plan import Plan
from .eta import percentile
from .lookahead import finish_step,score_options

POLICIES=('fixed','workload','lookahead')


class Shift(BaseModel):
    model_config=ConfigDict(extra='forbid',frozen=True)
    start:int=Field(ge=0,strict=True)
    end:int=Field(gt=0,strict=True)


class Room(BaseModel):
    model_config=ConfigDict(extra='forbid',frozen=True)
    id:str=Field(min_length=1,max_length=16,pattern=r'^[A-Za-z0-9_-]+$')
    service_seconds:int=Field(ge=15,le=7200,strict=True)
    shifts:list[Shift]=Field(max_length=16)


class Scenario(BaseModel):
    model_config=ConfigDict(extra='forbid',frozen=True)
    plan:Plan
    horizon_seconds:int=Field(default=28800,ge=600,le=86400,strict=True)
    intake_seconds:int=Field(default=21600,ge=60,le=86400,strict=True)
    appointments:int=Field(default=36,ge=0,le=500,strict=True)
    walk_ins:int=Field(default=12,ge=0,le=500,strict=True)
    no_show_probability:float=Field(default=.12,ge=0,le=1)
    late_probability:float=Field(default=.25,ge=0,le=1)
    early_seconds:int=Field(default=600,ge=0,le=3600,strict=True)
    late_seconds:int=Field(default=900,ge=0,le=7200,strict=True)
    rooms:list[Room]=Field(min_length=1,max_length=16)

    @model_validator(mode='after')
    def validate_scenario(self):
        if not 1<=self.appointments+self.walk_ins<=500 or self.intake_seconds>self.horizon_seconds:
            raise ValueError('Invalid demand or intake horizon')
        if len(self.plan.steps)>8:raise ValueError('Scenario supports at most 8 stages')
        ids={r.id for r in self.rooms}
        if len(ids)!=len(self.rooms) or ids!={r for s in self.plan.steps for r in s.rooms}:
            raise ValueError('Provide exactly one resource per plan room')
        for room in self.rooms:
            previous=0
            for shift in room.shifts:
                if not previous<=shift.start<shift.end<=self.horizon_seconds:
                    raise ValueError('Shifts must be sorted, disjoint and inside horizon')
                previous=shift.end
        return self


@dataclass(frozen=True)
class Visit:
    id:int
    arrival:float|None
    slot:float|None
    factors:dict[str,float]


def generate(scenario:Scenario,seed:int):
    rng=random.Random(seed)
    visits=[]
    for i in range(scenario.appointments+scenario.walk_ins):
        slot=None
        if i<scenario.appointments:
            slot=(i+1)*scenario.intake_seconds/(scenario.appointments+1)
            absent=rng.random()<scenario.no_show_probability
            late=rng.random()<scenario.late_probability
            offset=rng.uniform(0,scenario.late_seconds) if late else -rng.uniform(0,scenario.early_seconds)
            arrival=None if absent else max(0,slot+offset)
        else:
            arrival=rng.uniform(0,scenario.intake_seconds)
        factors={step.id:rng.uniform(.65,1.35) for step in scenario.plan.steps}
        visits.append(Visit(i,arrival,slot,factors))
    return visits


def simulate_shift(scenario:Scenario,visits,policy):
    if policy not in POLICIES:raise ValueError('Unknown policy')
    env=simpy.Environment()
    configs={r.id:r for r in scenario.rooms}
    resources={r:simpy.Resource(env,capacity=1) for r in configs}
    service={r:float(c.service_seconds) for r,c in configs.items()}
    expected={r:0. for r in configs}
    horizon=scenario.horizon_seconds
    states={}
    stage_waits=[]
    rooms={r:{'started':0,'completed':0,'observed_service_seconds':0.} for r in configs}

    def opening(room,when):
        if not isfinite(when):return None
        for shift in configs[room].shifts:
            if when<shift.end:return max(when,shift.start)
        return None

    def free_times():
        free={}
        for room,res in resources.items():
            time_at=env.now
            if res.count:
                time_at=max(env.now,expected[room])
                if time_at<=env.now:
                    time_at=env.now+service[room]
            for _ in res.queue:
                start=opening(room,time_at)
                time_at=inf if start is None else start+service[room]
            free[room]=time_at
        return free

    def choose(done):
        options=[(step,room) for step in scenario.plan.ready(done) for room in step.rooms
                 if opening(room,env.now) is not None]
        if not options:return None
        if policy=='fixed':return options[0]
        free=free_times()
        scores={(s.id,r):finish_step(r,env.now,free,service,opening) for s,r in options}
        projections=score_options(scenario.plan,done,options,env.now,free,service,opening) if policy=='lookahead' else {}
        return min(options,key=lambda pair:(
            projections.get((pair[0].id,pair[1]),inf),
            scores[pair[0].id,pair[1]],pair[0].id,pair[1]))

    def patient(v):
        if v.arrival is None or v.arrival>=horizon:return
        yield env.timeout(max(0,v.arrival-env.now))
        state={'arrival':v.arrival,'kind':'appointment' if v.slot is not None else 'walk_in',
               'done':[],'end':None,'phase':'arrival','wait_since':None,'waiting':0.}
        states[v.id]=state
        eligible_at=max(v.arrival,v.slot) if v.slot is not None else v.arrival
        if eligible_at>env.now:
            state['phase']='early'
            yield env.timeout(eligible_at-env.now)
        while len(state['done'])<len(scenario.plan.steps):
            selected=choose(state['done'])
            if selected is None:
                state['phase']='no_opening'
                state['wait_since']=env.now
                return
            step,room=selected
            entered=env.now
            state['phase']='queued'
            state['wait_since']=entered
            with resources[room].request() as request:
                yield request
                start=opening(room,env.now)
                if start is None:
                    # Do not silently drop a stranded visit from the denominator.
                    state['phase']='no_opening'
                    expected[room]=inf
                    return
                expected[room]=start+service[room]
                if start>env.now:yield env.timeout(start-env.now)
                waited=env.now-entered
                state['waiting']+=waited
                state['wait_since']=None
                state['phase']='serving'
                stage_waits.append(waited)
                rooms[room]['started']+=1
                duration=service[room]*v.factors[step.id]
                # Count only service inside the observed shift horizon.
                rooms[room]['observed_service_seconds']+=min(duration,horizon-env.now)
                yield env.timeout(duration)
                rooms[room]['completed']+=1
                expected[room]=env.now
            state['done'].append(step.id)
        state['phase']='complete'
        state['end']=env.now

    for v in visits:env.process(patient(v))
    env.run(until=horizon)
    finished=[s for s in states.values() if s['end'] is not None]
    unfinished=[s for s in states.values() if s['end'] is None]
    elapsed=[(s['end'] if s['end'] is not None else horizon)-s['arrival'] for s in states.values()]
    complete_times=[s['end']-s['arrival'] for s in finished]
    # Current queue wait is right-censored. All-arrival elapsed is a lower
    # bound for eventual complete visits, not a completed-visit percentile.
    censored=[horizon-s['wait_since'] for s in unfinished if s['wait_since'] is not None]
    groups={}
    for kind in ('appointment','walk_in'):
        subset=[s for s in states.values() if s['kind']==kind]
        groups[kind]={'arrived':len(subset),'completed':sum(s['end'] is not None for s in subset),
                      'elapsed_p90_lower_bound_seconds':percentile([
                          (s['end'] if s['end'] is not None else horizon)-s['arrival'] for s in subset],.9)}
    phases={phase:sum(s['phase']==phase for s in unfinished) for phase in ('arrival','early','queued','serving','no_opening')}
    for r in rooms.values():r['observed_service_seconds']=round(r['observed_service_seconds'],1)
    return {'policy':policy,'scheduled_appointments':scenario.appointments,
            'no_shows':sum(v.slot is not None and v.arrival is None for v in visits),
            'arrived_after_horizon':sum(v.arrival is not None and v.arrival>=horizon for v in visits),
            'arrived':len(states),'completed':len(finished),'unfinished':len(unfinished),
            'unfinished_phases':phases,'stage_wait_samples':len(stage_waits),
            'stage_wait_p50_seconds':percentile(stage_waits,.5),'stage_wait_p90_seconds':percentile(stage_waits,.9),
            'completed_visit_p50_seconds':percentile(complete_times,.5),
            'completed_visit_p90_seconds':percentile(complete_times,.9),
            'elapsed_p90_lower_bound_seconds':percentile(elapsed,.9),
            'unfinished_queue_age_p90_seconds':percentile(censored,.9),'groups':groups,'rooms':rooms}


def compare_shifts(scenario:Scenario,seeds):
    seeds=list(seeds)
    if not 1<=len(seeds)<=10 or len(set(seeds))!=len(seeds):
        raise ValueError('Supply 1–10 distinct seeds')
    replicates=[]
    for seed in seeds:
        visits=generate(scenario,seed)
        replicates.append({'seed':seed,'results':[simulate_shift(scenario,visits,p) for p in POLICIES]})
    summary=[]
    for i,p in enumerate(POLICIES):
        paired=[(r['results'][0],r['results'][i]) for r in replicates]
        completed_delta=[b['completed']-a['completed'] for a,b in paired]
        full=[(a,b) for a,b in paired if a['arrived']>0 and a['unfinished']==b['unfinished']==0]
        p90_delta=[b['completed_visit_p90_seconds']-a['completed_visit_p90_seconds'] for a,b in full]
        lower_delta=[b['elapsed_p90_lower_bound_seconds']-a['elapsed_p90_lower_bound_seconds'] for a,b in paired
                     if a['elapsed_p90_lower_bound_seconds'] is not None and b['elapsed_p90_lower_bound_seconds'] is not None]
        summary.append({'policy':p,'median_completed_delta':median(completed_delta),
                        'worst_completed_delta':min(completed_delta),'fully_completed_pairs':len(full),
                        'median_completed_visit_p90_delta_seconds':round(median(p90_delta),1) if p90_delta else None,
                        'median_elapsed_p90_lower_bound_delta_seconds':round(median(lower_delta),1) if lower_delta else None})
    return {'synthetic':True,'horizon_seconds':scenario.horizon_seconds,'seeds':seeds,
            'replicates':replicates,'paired_vs_fixed':summary,
            'warning':'Censored shift: compare completion and elapsed lower bounds together; no clinical forecast or automatic policy winner.'}
