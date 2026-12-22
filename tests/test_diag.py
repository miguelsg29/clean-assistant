"""El informe de diagnóstico no lleva datos privados, y sigue sirviendo para diagnosticar."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from backend import diag

secrets = {"Sala": "habitación", "Mi casa": "mapa", "123456789": "robot", "s3creta": "clave", "Sala grande": "habitación"}
log = [
    "2026-05-20 09:00:01 [robot] conexión desde 192.168.1.50",
    "2026-05-20 09:00:02   [robot] mapa: Piso de Ana 120x90 (5 hab.)",
    "2026-05-20 09:00:03   [provision] identidad capturada: {'did': 987654, 'sn': 'AB12CD', 'mac': 'aa:bb:cc:dd:ee:ff'}",
    '2026-05-20 09:00:04   [cloud][nube->robot] setPlanData6090 {"mapName": "Piso de Ana", "roomInfo": [{"roomID": 10, "roomName": "Cuarto de Ana"}], "mapid": 1792680307}',
    "2026-05-20 09:00:05   [robot] estado -> cleaning (workMode=36 charge=0 bat 87) Sala grande, Sala",
    "2026-05-20 09:00:06 [MQTT] ejecutar plan 'Noche de Ana' (3 hab.)",
    "2026-05-20 09:00:07 LOGIN de otro robot (SN 5004X0000002; el configurado) clave s3creta eyJhbGciOi.eyJ2.x correo ana@ejemplo.com",
    "2026-05-20 09:00:08   [robot] faultCode=522 (Falta la mopa: colócala) mapa 1792680307",
]
t = diag.build({"versión": "0.39.0", "robot": "Conga 8090 (CECOTECCRL350-1001)"}, secrets, log)
for private in ("192.168.1.50", "Ana", "987654", "AB12CD", "aa:bb", "Sala", "grande", "5004X", "s3creta", "eyJ", "ejemplo.com",
                "1792680307"):
    assert private not in t, (private, t)
for useful in ("0.39.0", "CECOTECCRL350-1001", "2026-05-20 09:00:05", "workMode=36", "faultCode=522", "120x90 (5 hab.)",
               "setPlanData6090", "<habitación>", '"roomID": 10', "bat 87"):
    assert useful in t, (useful, t)
assert t.count("<num1>") == 2, "el mismo número lleva la misma marca"
print("OK informe sin datos privados")
