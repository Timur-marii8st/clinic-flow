import json
from pathlib import Path
from math import inf
import pytest
from pydantic import ValidationError

from app.routing.plan import Plan
from app.routing.lookahead import score_options,projected_finish
from app.routing.scenario import Scenario,Visit,generate,simulate_shift,compare_shifts

ROOT=Path(__file__).resolve().parents[1]


def test_lookahead_prefers_earlier_full_completion():
    plan=Plan.model_validate({'steps':[{'id':'a','label':'A','rooms':['fast','slow']},
                                     {'id':'b','label':'B','rooms':['fast']}]})
    service={'fast':60,'slow':30}
    free={'fast':100,'slow':0}
    # fast closes after t=160; doing B there first allows the other stage later.
    def opening(room,when):
        return when if room=='slow' or when<160 else None
    options=[(s,r) for s in plan.ready([]) for r in s.rooms]
    scores=score_options(plan,[],options,0,free,service,opening)
    assert scores['a','fast']==inf
    assert scores['a','slow']==160
    assert scores['b','fast']==190
    assert projected_finish(plan,[],0,free,service,opening)==160


def test_paired_shift_reproducibility_and_denominators():
    scenario=Scenario.model_validate_json((ROOT/'examples'/'shift.json').read_text())
    a=compare_shifts(scenario,[42,43])
    assert a==compare_shifts(scenario,[42,43])
    for rep in a['replicates']:
        results=rep['results']
        assert len({r['arrived'] for r in results})==1
        assert len({r['no_shows'] for r in results})==1
        for r in results:
            assert r['arrived']==r['completed']+r['unfinished']
            assert r['arrived']+r['no_shows']+r['arrived_after_horizon']==scenario.appointments+scenario.walk_ins
            assert sum(r['unfinished_phases'].values())==r['unfinished']
            assert sum(g['arrived'] for g in r['groups'].values())==r['arrived']
            assert sum(g['completed'] for g in r['groups'].values())==r['completed']
    with pytest.raises(ValueError):compare_shifts(scenario,[42,42])


def one_room(shifts,**overrides):
    data={'plan':{'steps':[{'id':'a','label':'A','rooms':['101']}]},
          'horizon_seconds':600,'intake_seconds':300,'appointments':1,'walk_ins':0,
          'rooms':[{'id':'101','service_seconds':60,'shifts':shifts}],**overrides}
    return Scenario.model_validate(data)


def test_shift_break_no_start_during_closed_and_censoring():
    s=one_room([{'start':100,'end':200},{'start':300,'end':600}])
    v=Visit(0,0,None,{'a':1.})
    result=simulate_shift(s,[v],'lookahead')
    assert result['completed']==1
    assert result['completed_visit_p90_seconds']==160
    assert result['stage_wait_p90_seconds']==100
    result=simulate_shift(s,[Visit(0,190,None,{'a':1.})],'fixed')
    assert result['completed_visit_p90_seconds']==60 # in-progress service finishes through break
    s=one_room([])
    result=simulate_shift(s,[v],'lookahead')
    assert result['unfinished']==1 and result['completed']==0
    assert result['completed_visit_p90_seconds'] is None
    assert result['elapsed_p90_lower_bound_seconds']==600
    assert result['unfinished_phases']['no_opening']==1


def test_early_booking_and_all_no_shows():
    s=one_room([{'start':0,'end':600}])
    result=simulate_shift(s,[Visit(0,10,100,{'a':1.})],'fixed')
    assert result['completed_visit_p90_seconds']==150
    assert result['stage_wait_p90_seconds']==0
    absent=one_room([{'start':0,'end':600}],no_show_probability=1.0)
    assert generate(absent,42)[0].arrival is None
    result=simulate_shift(absent,generate(absent,42),'fixed')
    assert result['no_shows']==1 and result['arrived']==0 and result['elapsed_p90_lower_bound_seconds'] is None
    with pytest.raises(ValidationError):one_room([{'start':0,'end':400},{'start':300,'end':600}])
