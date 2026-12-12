"""backend/static/index.html: datos de origen externo (robot / API) nunca sin escapar en un innerHTML.

Los nombres de habitación, horarios, mapas y el historial vienen del robot o de la API. Si se concatenan
en un `innerHTML` sin `esc(...)`, un valor con marcado se ejecuta en el navegador de quien abra la interfaz.
Esta prueba vigila las expresiones de esos campos dentro de las asignaciones a innerHTML: cada una tiene que
estar dentro de una llamada `esc(...)`. (Los textos que van con `textContent` no hacen falta.)

Se comprobó además de extremo a extremo con jsdom: antes del arreglo, 8 de 9 cargas con marcado acababan como
elementos en el DOM; después, ninguna.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
html = open(os.path.join(ROOT, "backend", "static", "index.html"), encoding="utf-8").read()

# campos con datos externos (acceso a propiedad o función que devuelve un nombre)
TAINTED = [r"\br\.name\b", r"\bo\.order_name\b", r"\bp\.time\b", r"\bh\.(?:sched|map_name|date|time_hm|day|area|duration|message)\b",
           r"\bh\.rooms\b", r"\broomName\(", r"\bfanLabel\("]

assert "function esc(" in html and "window.esc=esc" in html, "falta el helper esc() exportado a window"


def statements():
    """Asignaciones a innerHTML: desde la línea con `innerHTML=` hasta la que termina en `;` o en `}`."""
    lines = html.split("\n")
    i = 0
    while i < len(lines):
        if re.search(r"innerHTML\s*=(?!=)", lines[i]):
            j = i
            while not lines[j].rstrip().endswith((";", "}")) and j < i + 12:
                j += 1
            yield i + 1, "\n".join(lines[i:j + 1])
            i = j
        i += 1


def inside_esc(text, pos):
    """¿Está `text[pos]` dentro de una llamada esc( ... )? Recorre hacia atrás los paréntesis abiertos."""
    depth = 0
    k = pos - 1
    while k >= 0:
        c = text[k]
        if c == ")":
            depth += 1
        elif c == "(":
            if depth == 0:
                if re.search(r"\besc$", text[:k]):
                    return True
            else:
                depth -= 1
        k -= 1
    return False


bad = []
n = 0
for lineno, stmt in statements():
    n += 1
    for pat in TAINTED:
        for m in re.finditer(pat, stmt):
            if re.match(r"\s*\?", stmt[m.end():]):      # `h.area ? esc(h.area) : ...`: solo es la condición
                continue
            if not inside_esc(stmt, m.start()):
                bad.append(f"index.html:{lineno}: {m.group(0)!r} sin esc() en un innerHTML")
assert not bad, "datos externos sin escapar:\n  " + "\n  ".join(bad)
print(f"OK: {n} asignaciones a innerHTML revisadas, ningún dato externo sin esc()")
