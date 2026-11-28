"""Dated availability, half-open intervals [start,end), canonical UTC.

Unconfigured rooms retain demo behavior. A configured calendar has an
explicit coverage interval; no new call outside coverage or working windows.
An in-progress service is never interrupted by a break or closing time.
"""
from datetime import datetime, timedelta, timezone
import json

from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator

from app.domain.queue_policy import QueueError, now, utc_iso
from app.auth.store import audit


def aware(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('Timezone offset required')
    return value.astimezone(timezone.utc)


class Window(BaseModel):
    model_config=ConfigDict(extra='forbid',frozen=True)
    start: datetime
    end: datetime

    @field_validator('start','end')
    @classmethod
    def utc(cls,value):
        return aware(value)

    @model_validator(mode='after')
    def ordered(self):
        if self.end<=self.start:raise ValueError('Window end must follow start')
        return self


class Calendar(BaseModel):
    model_config=ConfigDict(extra='forbid',frozen=True)
    valid_from: datetime
    valid_until: datetime
    windows: list[Window]=Field(default_factory=list,max_length=124)

    @field_validator('valid_from','valid_until')
    @classmethod
    def utc(cls,value):
        return aware(value)

    @model_validator(mode='after')
    def check(self):
        if not timedelta(0)<self.valid_until-self.valid_from<=timedelta(days=31):
            raise ValueError('Calendar coverage must be within 31 days')
        previous=self.valid_from
        for w in self.windows:
            if w.start<previous or w.end>self.valid_until:
                raise ValueError('Windows must be sorted, non-overlapping and within coverage')
            previous=w.end
        return self

    def canonical(self):
        return {'valid_from':utc_iso(self.valid_from),'valid_until':utc_iso(self.valid_until),
                'windows':[{'start':utc_iso(w.start),'end':utc_iso(w.end)} for w in self.windows]}


def read_calendar(con,room):
    row=con.execute('SELECT version,calendar,updated_at FROM room_schedules WHERE room_id=?',(room,)).fetchone()
    if not row:return None,0,None
    return Calendar.model_validate_json(row['calendar']),row['version'],row['updated_at']


def next_start(calendar,ts):
    """Return earliest allowed start (epoch seconds); None = no known opening."""
    if calendar is None:return ts
    for w in calendar.windows:
        if ts<w.end.timestamp():
            return max(ts,w.start.timestamp())
    return None


def availability(calendar,ts):
    candidate=next_start(calendar,ts)
    if calendar is None:
        return {'state':'unconfigured','can_start':True,'next_open_at':None,'closes_at':None}
    current=next((w for w in calendar.windows if w.start.timestamp()<=ts<w.end.timestamp()),None)
    state='open' if current else 'closed' if calendar.valid_from.timestamp()<=ts<calendar.valid_until.timestamp() else 'outside_horizon'
    return {'state':state,'can_start':current is not None,
            'next_open_at':utc_iso(datetime.fromtimestamp(candidate,timezone.utc)) if candidate is not None and not current else None,
            'closes_at':utc_iso(current.end) if current else None}


def room_status(con,room,at=None):
    cal,version,_=read_calendar(con,room)
    return {'room_id':room,'version':version,**availability(cal,(at or datetime.now(timezone.utc)).timestamp())}


def require_open(con,room,ts):
    cal,_,_=read_calendar(con,room)
    if not availability(cal,datetime.fromisoformat(ts).timestamp())['can_start']:
        raise QueueError('Кабинет сейчас закрыт по расписанию. Новый вызов недоступен.',409)


def require_known_opening(con,room,ts):
    cal,_,_=read_calendar(con,room)
    if next_start(cal,datetime.fromisoformat(ts).timestamp()) is None:
        raise QueueError('Нет известного времени открытия кабинета. Уточните расписание.',409)


class Schedules:
    def __init__(self,queue):self.queue=queue

    def get(self,room):
        with self.queue.connection() as con:
            self.queue._room(con,room)
            cal,version,updated=read_calendar(con,room)
            return {'room_id':room,'version':version,'updated_at':updated,
                    'calendar':cal.canonical() if cal else None,
                    **availability(cal,datetime.now(timezone.utc).timestamp())}

    def set(self,room,expected_version,calendar):
        cal=Calendar.model_validate(calendar)
        with self.queue.connection(write=True) as con:
            self.queue._room(con,room)
            _,version,_=read_calendar(con,room)
            if version!=expected_version:
                raise QueueError('Расписание изменилось. Обновите версию.',409)
            ts=now()
            con.execute("""INSERT INTO room_schedules(room_id,version,calendar,updated_at) VALUES (?,?,?,?)
                ON CONFLICT(room_id) DO UPDATE SET version=excluded.version,calendar=excluded.calendar,updated_at=excluded.updated_at""",
                (room,version+1,json.dumps(cal.canonical(),separators=(',',':')),ts))
            audit(con,'schedule_update','room',room,{'version':version+1,'windows':len(cal.windows)})
            return {'room_id':room,'version':version+1,'updated_at':ts,'calendar':cal.canonical(),
                    **availability(cal,datetime.fromisoformat(ts).timestamp())}
