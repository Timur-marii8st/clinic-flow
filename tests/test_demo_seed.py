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
        assert q.check_in('DEMO-101')['status']=='waiting'
    finally:q.close()
