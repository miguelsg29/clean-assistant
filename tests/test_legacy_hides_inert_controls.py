"""En la generación legacy, los controles que el robot no admite no se ofrecen en la interfaz.

Legacy rechaza `set_preference` de la mopa y no guarda las zonas «sin fregona» ni «limpieza x2»
(ver conga_core/legacy/robot.py): el selector de mopa y esos dos botones llevan `nolegacy`, que
`body.legacy .nolegacy` oculta."""
import os, re, sys
from html.parser import HTMLParser
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
html = open(os.path.join(ROOT, "backend", "static", "index.html"), encoding="utf-8").read()

ok = 0
def check(c, msg):
    global ok
    assert c, msg
    ok += 1

class P(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []          # (descripción, clases)
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if a.get("data-cmd") == "mop":
            self.found.append(("selector de mopa", cls))
        if tag == "button" and a.get("data-kind") in ("nomop", "clean2"):
            self.found.append((f"botón de zona {a['data-kind']}", cls))

p = P(); p.feed(html)
check(len(p.found) == 3, p.found)
for what, cls in p.found:
    check("nolegacy" in cls, f"{what} debe llevar nolegacy: {cls}")
check(re.search(r"body\.legacy\s+\.nolegacy[^{]*\{[^}]*display:none", html), "regla CSS que oculta .nolegacy en legacy")
# lo que sí funciona en legacy sigue visible
m = re.search(r'<button class="btn zadd"[^>]*data-kind="nogo"', html)
check(m, "la zona prohibida sigue visible en legacy")
print(f"ok ({ok} comprobaciones)")
