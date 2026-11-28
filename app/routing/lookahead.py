"""Bounded deterministic projected completion of one patient's remaining DAG.

The projection knows only current estimated free times and typical service
times. It does not reserve rooms, optimize clinical priorities or know future
arrivals. A beam is an approximation, not a global optimum.
"""
from math import inf,isfinite


def finish_step(room,when,free_at,service,opening):
    if room not in free_at or room not in service:
        return inf
    earliest=max(when,free_at[room])
    if not isfinite(earliest):
        return inf
    start=opening(room,earliest)
    return inf if start is None else start+service[room]


def projected_finish(plan,completed,when,free_at,service,opening,width=8):
    done=frozenset(completed)
    frontier={done:when}
    for _ in range(len(plan.steps)-len(done)):
        next_states={}
        for completed_at,time_at in frontier.items():
            for step in plan.ready(completed_at):
                for room in step.rooms:
                    end=finish_step(room,time_at,free_at,service,opening)
                    if not isfinite(end):continue
                    new=completed_at|{step.id}
                    if end<next_states.get(new,inf):next_states[new]=end
        if not next_states:return inf
        # For a fixed completed set, earliest arrival dominates in this model.
        frontier=dict(sorted(next_states.items(),key=lambda x:(x[1],sorted(x[0])))[:width])
    return min(frontier.values(),default=inf)


def score_options(plan,completed,options,when,free_at,service,opening,width=8):
    result={}
    for step,room in options:
        end=finish_step(room,when,free_at,service,opening)
        result[(step.id,room)]=projected_finish(plan,set(completed)|{step.id},end,free_at,service,opening,width) if isfinite(end) else inf
    return result
