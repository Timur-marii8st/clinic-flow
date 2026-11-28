"""Create a NEW synthetic SQLite presentation DB, never a live database.

The 18 completed service records are deliberately fabricated for demo ETA and
analytics. No personal data, no existing DB changes, no live MIS access.
"""
import argparse
from datetime import datetime,timedelta,timezone
from pathlib import Path
import tempfile

from app.queue import Queue
from app.routing.service import Routing
from app.scheduling.calendar import Schedules
from app.domain.queue_policy import utc_iso
from scripts.demo_backup import sqlite_copy

ROOT=Path(__file__).resolve().parents[1]
PLAN={'steps':[{'id':'start','label':'Входной этап','rooms':['101']},
               {'id':'a','label':'Процедура A','rooms':['102','103'],'requires':['start']},
               {'id':'b','label':'Процедура B','rooms':['103'],'requires':['start']},
               {'id':'end','label':'Итоговый этап','rooms':['101'],'requires':['a','b']}]}


def prepare(destination):
    destination=Path(destination)
    if destination.exists() or destination.is_symlink():raise FileExistsError(destination)
    moment=datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory() as tmp:
        source=Path(tmp)/'seed.db'
        q=Queue(source);q.initialize()
        try:
            Routing(q).create_template('demo-route','Учебный маршрут',PLAN,0)
            s=Schedules(q)
            for i,room in enumerate(('101','102','103')):
                start=moment-timedelta(minutes=10)
                close=moment+timedelta(hours=8)
                pause=moment+timedelta(hours=3,minutes=i*15)
                s.set(room,0,{'valid_from':start,'valid_until':close,'windows':[
                    {'start':start,'end':pause},{'start':pause+timedelta(minutes=30),'end':close}]})
            with q.connection(write=True) as con:
                for i,room in enumerate(('101','102','103')):
                    for n in range(6):
                        end=moment-timedelta(minutes=10+12*n)
                        started=end-timedelta(seconds=(180,240,300)[i]+n*10)
                        entered=started-timedelta(seconds=60+15*n)
                        at,st,et=map(utc_iso,(entered,started,end))
                        row=con.execute("""INSERT INTO tickets(room_id,source,status,created_at,checked_in_at,updated_at)
                            VALUES (?,'walk_in','done',?,?,?) RETURNING id""",(room,at,at,et)).fetchone()
                        con.execute("""INSERT INTO queue_legs(ticket_id,room_id,entered_at,called_at,started_at,ended_at,outcome)
                            VALUES (?,?,?,?,?,?,'done')""",(row['id'],room,at,st,st,et))
                        q._event(con,row['id'],'demo_seed_history',None,'done',et)
            sqlite_copy(source,destination)
        finally:q.close()
    return destination


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--confirm-synthetic',action='store_true',required=True)
    args=parser.parse_args()
    path=prepare(args.output)
    print('New synthetic database:',path)
    print('18 synthetic completed records, three calendars, one route, DEMO-101/102/103 booked.')
    print('Set CLINIC_DB_PATH to this path and start the LOCAL demo profile.')

if __name__=='__main__':main()
