import pytest
from app.queue import Queue
from app.scheduling.calendar import Schedules
from app.routing.service import Routing
from app.routing.eta import estimate
from scripts.prepare_demo import prepare


def test_new_demo_only(tmp_path):
    p=tmp_path/'presentation.db'
    prepare(p)
    q=Queue(p);q.initialize()
    try:
        assert sum(r['completed'] for r in q.analytics())==18
        assert Schedules(q).get('101')['can_start']
        assert Routing(q).templates()[0]['id']=='demo-route'
        assert q.staff_view('101')==[]
        with q.connection() as con:assert estimate(con,'102')['samples']==6
        with pytest.raises(FileExistsError):prepare(p)
        t=q.check_in('DEMO-101');assert t['status']=='waiting'
        r=Routing(q)
        r.attach('101',t['id'],'demo-route',1,'start',q.staff_view('101')[0]['version'])
        q.call_next('101');q.act('101',t['id'],'start')
        choices=r.options('101',t['id'])['choices']
        assert choices and all(c['rank_method']=='route_lookahead' for c in choices)
        assert all(c['projected_route_seconds'] is not None for c in choices)
    finally:q.close()
