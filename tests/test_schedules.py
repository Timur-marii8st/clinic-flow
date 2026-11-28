from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
import pytest
from pydantic import ValidationError
from fastapi.testclient import TestClient

from app.queue import Queue,PostgresQueue,QueueError
from app.main import create_app
from app.scheduling.calendar import Calendar,Schedules,availability,next_start
from app.routing.service import Routing
from app.routing.eta import estimate
from app.domain.queue_policy import utc_iso

T=datetime(2026,1,1,8,tzinfo=timezone.utc)

def cal(start,end,windows):
    return {'valid_from':start,'valid_until':end,'windows':[{'start':a,'end':b} for a,b in windows]}


def test_calendar_validation_and_boundaries():
    end=T+timedelta(hours=8)
    lunch=T+timedelta(hours=4)
    after=lunch+timedelta(minutes=30)
    c=Calendar.model_validate(cal(T,end,[(T,lunch),(after,end)]))
    assert availability(c,T.timestamp())['state']=='open'
    assert availability(c,lunch.timestamp())['state']=='closed'
    assert next_start(c,lunch.timestamp())==after.timestamp()
    assert availability(c,after.timestamp())['can_start']
    assert availability(c,end.timestamp())['state']=='outside_horizon'
    assert next_start(c,end.timestamp()) is None
    assert availability(None,end.timestamp())['state']=='unconfigured'
    assert Calendar.model_validate(cal(T,end,[])).windows==[]
    with pytest.raises(ValidationError):Calendar.model_validate(cal(T,end,[(T,lunch),(lunch-timedelta(seconds=1),end)]))
    with pytest.raises(ValidationError):Calendar.model_validate(cal(T,end,[(T-timedelta(seconds=1),lunch)]))
    with pytest.raises(ValidationError):Calendar.model_validate(cal(T,T+timedelta(days=32),[]))
    with pytest.raises(ValidationError):Calendar.model_validate(cal(T.replace(tzinfo=None),end,[]))


@pytest.fixture(params=['sqlite','postgres'])
def setup(request,tmp_path):
    cfg={'database_url':request.getfixturevalue('postgres_url')} if request.param=='postgres' else {'db_path':tmp_path/'calendar.db'}
    q=PostgresQueue(cfg['database_url']) if request.param=='postgres' else Queue(cfg['db_path'])
    q.initialize()
    try:yield q,Schedules(q),cfg
    finally:q.close()


def current():
    return datetime.now(timezone.utc)


def test_closed_room_blocks_new_call_not_active_service(setup):
    q,s,_=setup
    t=q.walk_in('101')
    called=q.call_next('101','test-calendar-call-01')
    q.act('101',t['id'],'start')
    moment=current()
    body=cal(moment-timedelta(hours=1),moment+timedelta(hours=3),
             [(moment+timedelta(hours=1),moment+timedelta(hours=3))])
    s.set('101',0,body)
    q.act('101',t['id'],'finish')
    second=q.walk_in('101')
    assert not q.staff_view('101')[0]['eligible']
    assert q.call_next('101','test-calendar-call-01')==called
    with pytest.raises(QueueError):q.call_next('101','test-calendar-call-02')
    with pytest.raises(QueueError):s.set('101',0,body)
    s.set('101',1,cal(moment-timedelta(hours=1),moment+timedelta(hours=3),
                       [(moment-timedelta(minutes=1),moment+timedelta(hours=3))]))
    assert q.call_next('101')['id']==second['id']


def test_schedule_concurrent_version(setup):
    q,s,_=setup
    moment=current()
    body=cal(moment-timedelta(hours=1),moment+timedelta(hours=1),[])
    def update(_):
        try:return s.set('102',0,body)['version']
        except QueueError:return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(update,range(2)))
    assert results.count(1)==1 and results.count('conflict')==1
    assert s.get('102')['state']=='closed'


def test_route_future_opening_and_expired_calendar(setup):
    q,s,_=setup; r=Routing(q);moment=current()
    q.upsert_room('104','Alternative')
    plan={'steps':[{'id':'start','label':'Start','rooms':['101']},
                  {'id':'end','label':'End','rooms':['102','103','104'],'requires':['start']}]}
    r.create_template('plan','Plan',plan,0)
    t=q.walk_in('101')['id']
    r.attach('101',t,'plan',1,'start',q.staff_view('101')[0]['version'])
    q.call_next('101');q.act('101',t,'start')
    s.set('102',0,cal(moment-timedelta(hours=1),moment+timedelta(hours=2),[]))
    s.set('103',0,cal(moment-timedelta(hours=1),moment+timedelta(hours=2),
                      [(moment+timedelta(minutes=30),moment+timedelta(hours=2))]))
    s.set('104',0,cal(moment-timedelta(hours=2),moment-timedelta(hours=1),[]))
    opt=r.options('101',t)
    assert [c['room_id'] for c in opt['choices']]==['103']
    assert opt['choices'][0]['availability']['state']=='closed'
    with pytest.raises(QueueError):r.advance('101',t,'end','102',opt['version'])
    with pytest.raises(QueueError):r.advance('101',t,'end','104',opt['version'])
    r.advance('101',t,'end','103',opt['version'])
    assert q.history(t)['ticket']['room_id']=='103'
    with pytest.raises(QueueError):q.call_next('103')


def test_eta_accounts_for_known_break(setup):
    q,s,_=setup; moment=current().replace(microsecond=0)
    for n in range(5):
        t=q.walk_in('102')['id'];q.call_next('102');q.act('102',t,'start');q.act('102',t,'finish')
        end=utc_iso(moment-timedelta(minutes=2+n*5))
        start=utc_iso(moment-timedelta(minutes=4+n*5))
        with q.connection(write=True) as con:
            con.execute('UPDATE queue_legs SET entered_at=?,started_at=?,ended_at=? WHERE ticket_id=?',(start,start,end,t))
    q.walk_in('102')
    s.set('102',0,cal(moment-timedelta(hours=1),moment+timedelta(hours=2),
                      [(moment-timedelta(hours=1),moment+timedelta(seconds=30)),
                       (moment+timedelta(minutes=10),moment+timedelta(hours=2))]))
    with q.connection() as con:
        result=estimate(con,'102',utc_iso(moment))
    assert result['samples']==5 and result['eta_seconds']==600
    assert result['method']=='calendar_workload'


def test_schedule_api_legacy_auth(setup):
    q,s,cfg=setup
    with TestClient(create_app(**cfg,staff_password='test-only')) as c:
        auth=('staff','test-only')
        assert c.get('/api/staff/101/schedule').status_code==401
        assert c.get('/api/staff/101/schedule',auth=auth).json()['state']=='unconfigured'
        moment=current()
        calendar=Calendar.model_validate(cal(moment-timedelta(hours=1),moment+timedelta(hours=1),[])).canonical()
        body={'expected_version':0,'calendar':calendar}
        assert c.post('/api/staff/101/schedule',json=body,auth=auth).status_code==200
        assert c.post('/api/staff/101/schedule',json=body,auth=auth).status_code==409
        assert c.get('/api/staff/101/schedule',auth=auth).json()['can_start'] is False
