"""El icono del robot recorre su camino en vez de ir recto (funciones de index.html, con node)."""
import os, re, shutil, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
html = open(os.path.join(ROOT, "backend", "static", "index.html"), encoding="utf-8").read()
src = html[html.index("  function wayAlong("):html.index("  var RBT_TN=0")]
node = shutil.which("node")
if not node:
    print("OK (sin node: no se comprueba)")
    sys.exit(0)
js = src + r"""
const eq=(a,b)=>{ if(JSON.stringify(a)!==JSON.stringify(b)) throw new Error(JSON.stringify(a)+" != "+JSON.stringify(b)); };
const T=[[0,0],[10,0],[10,10],[20,10]];
let w=wayAlong(T,{x:0,y:0},{x:20,y:10},40);
eq(w,{cut:1,way:[[10,0],[10,10],[20,10]]}); eq(wayLength({x:0,y:0},w.way),30);
eq(wayPoint({x:0,y:0},w.way,15),{x:10,y:5,passed:1});        // dobla la esquina, no la corta
eq(wayPoint({x:0,y:0},w.way,99),{x:20,y:10,passed:3});
eq(wayAlong([],{x:1,y:1},{x:5,y:5},40),{cut:0,way:[[5,5]]});              // sin camino: recto
eq(wayAlong(T,{x:300,y:300},{x:310,y:300},40),{cut:4,way:[[310,300]]});   // el camino va por otro lado
eq(wayAlong(T,{x:10,y:10},{x:21,y:10},40).way,[[20,10],[21,10]]);         // y termina donde está el robot
const L=[]; for(let i=0;i<100;i++) L.push([i%2?0:30,i]);                  // solo busca en el tramo final
if(wayAlong(L,{x:0,y:1},{x:0,y:99},10).cut<90) throw new Error("ha retrocedido");
"""
r = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30)
assert r.returncode == 0, r.stderr[-800:]
print("OK el icono sigue el camino del robot")
