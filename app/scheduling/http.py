from fastapi import Request
from pydantic import BaseModel,ConfigDict,Field
from .calendar import Calendar,Schedules


class ScheduleBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_version:int=Field(ge=0,strict=True)
    calendar:Calendar


def install_schedule_routes(app,queue,staff_deps,mutate):
    schedules=Schedules(queue)

    @app.get('/api/staff/{room_id}/schedule',dependencies=staff_deps)
    def get_schedule(room_id:str):
        return schedules.get(room_id)

    @app.post('/api/staff/{room_id}/schedule',dependencies=staff_deps)
    async def set_schedule(room_id:str,data:ScheduleBody,request:Request):
        return await mutate(request,schedules.set,room_id,data.expected_version,data.calendar)
