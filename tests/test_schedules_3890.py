"""Horarios de la app oficial del 3890 (#14): «sin agua» = 0 y la zona del horario se conserva al
importarlo y volver a subirlo."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from conga_core import commands as cmd
from backend.schedules import plan_from_order

area = [{"Type": 1, "PointList": [{"PointX": 1, "PointY": 1}, {"PointX": 2, "PointY": 1},
                                  {"PointX": 2, "PointY": 2}, {"PointX": 1, "PointY": 2}]}]
order = {"orderid": 1795954623, "enable": 1, "repeat": 1, "weekday": 127, "day_time": 600,
         "mapid": 1786438547, "arealist": area, "virwallList": [],
         "roomPer": [{"room_id": 18, "windpower": 1, "waterlevel": 0, "cleanmode": 3}]}
plan = plan_from_order(order, 1786438547)
assert plan["rooms"][0]["water"] == "Off", plan                 # 0 = sin agua, no «Medio»
assert plan["arealist"] == area and plan["orderid"] == 1795954623, plan
assert plan["name"] == "App · " + plan["time"], plan          # sin order_name: «App · HH:MM» (#30)

for pt in ("CECOTECCRL20S-1001", "CECOTECCRL20S-2001"):
    o = cmd.build_order(plan, 1786438547, {}, None, pt)["order"]
    assert o["roomPer"][0]["waterlevel"] == 0, o                 # vuelve a subir con 0, no 10
    assert o["arealist"] == area and o["orderid"] == 1795954623, o
# en el resto de modelos «Off» sigue siendo 10
o = cmd.build_order(plan, 1, {}, None, "CECOTECCRL350-1001")["order"]
assert o["roomPer"][0]["waterlevel"] == 10 and o["arealist"] == area, o
print("OK horarios 3890")
