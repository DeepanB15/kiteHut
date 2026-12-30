"""Standalone, offline HTML graph visualization (``graph.html``).

* One self-contained file: inline CSS/JS/data, no network access (enforced by
  a restrictive Content-Security-Policy), no external libraries.
* Deterministic: the layout is computed here in Python (grid of files with
  symbols on rings around them), so the output is byte-stable for a graph.
* Safe: node labels come from source code, so the page renders them with
  ``textContent``/canvas text only, and the embedded JSON escapes ``<``.
* Relationship certainty is preserved: confirmed edges are drawn as solid
  lines; ambiguous relationships are drawn as dashed lines to their candidate
  targets; unresolved/external/dynamic relationships are never drawn as
  confirmed edges and are listed in the detail panel with their status.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Dict, List, Optional

from app.code_graph.models import (
    CodeGraph,
    EdgeKind,
    RelationshipResolution,
    ResolutionKind,
    SymbolKind,
)
from app.knowledge.constants import DEFAULT_MAX_VIZ_NODES, GENERATED_MARKER
from app.knowledge.index import GraphIndex, kind_label


@dataclass
class VisualizationOptions:
    max_nodes: int = DEFAULT_MAX_VIZ_NODES


def _viz_kind(kind: SymbolKind) -> str:
    if kind == SymbolKind.CLASS:
        return "class"
    if kind in (SymbolKind.METHOD, SymbolKind.ASYNC_METHOD):
        return "method"
    return "function"


def build_viz_data(graph: CodeGraph, options: Optional[VisualizationOptions] = None) -> dict:
    """Return the node/edge payload embedded in the page (also used by tests)."""
    opts = options or VisualizationOptions()
    idx = GraphIndex.from_graph(graph)
    files = sorted(graph.files, key=lambda f: f.relative_path)

    # Bound the drawing: all files first (capped), then classes, functions, methods.
    budget = max(0, opts.max_nodes)
    shown_files = files[:budget]
    budget -= len(shown_files)
    shown_ids = {f.id for f in shown_files}
    priority = {"class": 0, "function": 1, "method": 2}
    symbols = [s for s in idx.declared_symbols() if s.file_id in shown_ids]
    symbols.sort(key=lambda s: (priority[_viz_kind(s.kind)], -idx.incoming_calls(s.id), s.relative_path, s.start_line))
    shown_symbols = symbols[:budget]
    keep_syms = {s.id for s in shown_symbols}

    per_file: Dict[str, List] = {f.id: [] for f in shown_files}
    for s in sorted(shown_symbols, key=lambda s: (s.start_line, s.qualified_name)):
        per_file[s.file_id].append(s)

    # Layout: grid of file cells; symbols on concentric rings around each file.
    def ring_radius(n: int) -> float:
        radius, placed, ring = 0.0, 0, 0
        while placed < n:
            ring += 1
            radius = 16.0 + 13.0 * ring
            placed += 7 + 5 * ring
        return radius

    max_r = max([ring_radius(len(v)) for v in per_file.values()] or [0.0])
    cell = 2 * max_r + 50.0
    cols = max(1, math.ceil(math.sqrt(max(1, len(shown_files)))))

    nodes: List[dict] = []
    node_index: Dict[str, int] = {}
    for i, f in enumerate(shown_files):
        cx, cy = (i % cols) * cell, (i // cols) * cell
        node_index[f.id] = len(nodes)
        nodes.append({"k": "file", "n": f.relative_path.rsplit("/", 1)[-1], "q": f.relative_path,
                      "p": f.relative_path, "l": 1, "e": max(1, f.line_count), "x": round(cx, 1), "y": round(cy, 1), "r": 9,
                      "kind": "file"})
        syms = per_file[f.id]
        pos, ring, k = 0, 1, 0
        while pos < len(syms):
            cap = 7 + 5 * ring
            batch = syms[pos:pos + cap]
            radius = 16.0 + 13.0 * ring
            for j, s in enumerate(batch):
                ang = 2 * math.pi * j / len(batch) + 0.35 * ring
                node_index[s.id] = len(nodes)
                nodes.append({"k": _viz_kind(s.kind), "n": s.name, "q": s.qualified_name, "p": s.relative_path,
                              "l": s.start_line, "e": s.end_line,
                              "x": round(cx + radius * math.cos(ang), 1), "y": round(cy + radius * math.sin(ang), 1), "r": 4,
                              "kind": _viz_kind(s.kind), "f": node_index[f.id]})
            pos += cap
            ring += 1

    # Confirmed (resolved) edges: imports, calls, inherits. Source locations from the edge.
    edges: List[dict] = []
    seen_pairs: set = set()
    for edge in graph.edges:
        if edge.resolution != ResolutionKind.RESOLVED:
            continue
        if edge.source_id not in node_index or edge.target_id not in node_index:
            continue
        kind_value = edge.kind.value if hasattr(edge.kind, "value") else str(edge.kind)
        if kind_value not in ("imports", "calls", "inherits"):
            continue
        pair = (edge.source_id, edge.target_id, kind_value)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        edges.append({
            "s": node_index[edge.source_id],
            "t": node_index[edge.target_id],
            "k": kind_value,
            "res": "resolved",
            "p": edge.source_file,
            "l": edge.start_line,
            "e": edge.end_line,
            "conf": edge.confidence.value if hasattr(edge.confidence, "value") else str(edge.confidence),
        })

    # Symbols hang off their file implicitly (placement); also expose "defines" for details via f.
    for s in shown_symbols:
        nodes[node_index[s.id]]["f"] = node_index[s.file_id]

    # Uncertain relationship observations (non-resolved). These are NOT confirmed edges.
    uncertain: List[dict] = []
    for rel in getattr(graph, "relationships", []) or []:
        resolution = rel.resolution.value if hasattr(rel.resolution, "value") else str(rel.resolution)
        if resolution == "resolved":
            continue
        src_idx = node_index.get(rel.source_id)
        if src_idx is None:
            continue
        tgt_indices: List[int] = []
        for tid in list(getattr(rel, "candidate_ids", []) or []) + ([rel.target_id] if getattr(rel, "target_id", None) else []):
            if tid in node_index:
                tgt_indices.append(node_index[tid])
        kind_value = rel.kind.value if hasattr(rel.kind, "value") else str(rel.kind)
        uncertain.append({
            "s": src_idx,
            "k": kind_value,
            "res": resolution,
            "expr": rel.target_expression,
            "targets": tgt_indices,
            "reason": rel.reason,
            "detail": rel.detail,
            "p": rel.relative_path,
            "l": rel.start_line,
            "e": rel.end_line,
        })

    # Comprehensive relationship observations (resolved + uncertain) so no
    # observation is discarded from the visualization payload.
    relationships: List[dict] = []
    for rel in getattr(graph, "relationships", []) or []:
        resolution = rel.resolution.value if hasattr(rel.resolution, "value") else str(rel.resolution)
        src_idx = node_index.get(rel.source_id)
        if src_idx is None:
            continue
        tgt_indices: List[int] = []
        for tid in list(getattr(rel, "candidate_ids", []) or []) + ([rel.target_id] if getattr(rel, "target_id", None) else []):
            if tid in node_index:
                tgt_indices.append(node_index[tid])
        kind_value = rel.kind.value if hasattr(rel.kind, "value") else str(rel.kind)
        relationships.append({
            "s": src_idx,
            "k": kind_value,
            "res": resolution,
            "expr": rel.target_expression,
            "targets": tgt_indices,
            "target_id": rel.target_id,
            "candidate_ids": list(getattr(rel, "candidate_ids", []) or []),
            "reason": rel.reason,
            "detail": rel.detail,
            "p": rel.relative_path,
            "l": rel.start_line,
            "e": rel.end_line,
        })

    total = len(files) + len(idx.declared_symbols())
    return {
        "repository": graph.repository.name,
        "fingerprint": graph.source_digest[:16],
        "shown": len(nodes),
        "total": total,
        "nodes": nodes,
        "edges": edges,
        "uncertain": uncertain,
        "relationships": relationships,
    }


def _json_for_script(data: dict) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    # Keep the payload inert inside <script>: no tag/comment openers, no JS line terminators.
    return (text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def render_html(graph: CodeGraph, options: Optional[VisualizationOptions] = None) -> str:
    data = build_viz_data(graph, options)
    return _TEMPLATE.replace("__MARKER__", GENERATED_MARKER).replace("__DATA__", _json_for_script(data))


_TEMPLATE = r"""<!DOCTYPE html>
<!-- __MARKER__ -->
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>KiteHut graph</title>
<style>
:root{--bg:#0f1419;--panel:#171d24;--fg:#e6e9ee;--muted:#8b95a3;--line:#2a323c;--file:#4da3ff;--class:#f2b84b;--function:#5fd1a0;--method:#c98bf0;--sel:#ff6b6b;--confirmed:#5fd1a0;--ambiguous:#f2b84b;--unresolved:#8b95a3;--external:#4da3ff;--dynamic:#c98bf0}
@media (prefers-color-scheme: light){:root{--bg:#f6f7f9;--panel:#fff;--fg:#1a2028;--muted:#5d6876;--line:#d6dbe2;--file:#1f6fd1;--class:#b8791a;--function:#16875f;--method:#8a3fc0;--sel:#d93636;--confirmed:#16875f;--ambiguous:#b8791a;--unresolved:#5d6876;--external:#1f6fd1;--dynamic:#8a3fc0}}
*{box-sizing:border-box}html,body{margin:0;height:100%;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif}
#app{display:grid;grid-template-columns:260px 1fr 340px;grid-template-rows:auto 1fr;height:100%}
header{grid-column:1/4;padding:8px 14px;border-bottom:1px solid var(--line);background:var(--panel);display:flex;gap:16px;align-items:baseline;flex-wrap:wrap}
header h1{margin:0;font-size:15px}header span{color:var(--muted)}
aside{background:var(--panel);padding:12px;overflow:auto}#left{border-right:1px solid var(--line)}#right{border-left:1px solid var(--line)}
aside h2{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:14px 0 6px}
label{display:flex;gap:8px;align-items:center;margin:4px 0;cursor:pointer}
input[type=search]{width:100%;padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg)}
button{padding:5px 10px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);cursor:pointer}
.dot{width:10px;height:10px;border-radius:50%;display:inline-block}
#stage{position:relative;overflow:hidden}canvas{width:100%;height:100%;display:block;cursor:grab}canvas.drag{cursor:grabbing}
.kv{color:var(--muted)}.path{word-break:break-all;font-family:ui-monospace,monospace;font-size:12px}
ul{padding-left:18px;margin:4px 0}li{margin:2px 0}li a{color:var(--file);cursor:pointer;text-decoration:underline}
#empty,#error{position:absolute;inset:0;display:none;align-items:center;justify-content:center;color:var(--muted);flex-direction:column;gap:8px;text-align:center;padding:24px}
#empty.show,#error.show{display:flex}
.badge{display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;border:1px solid var(--line)}
.legend-row{display:flex;align-items:center;gap:6px;margin:2px 0;font-size:12px}
.legend-line{display:inline-block;width:20px;height:2px}
@media (max-width:900px){#app{grid-template-columns:1fr;grid-template-rows:auto auto 1fr auto}header{grid-column:1}#left,#right{border:0}}
</style>
</head>
<body>
<div id="app">
<header><h1>KiteHut graph</h1><span id="repo"></span><span id="counts"></span><span id="trunc"></span><span id="uncertain-count"></span></header>
<aside id="left">
<input id="q" type="search" placeholder="Search symbols and files" aria-label="Search symbols and files">
<h2>Show nodes</h2>
<label><input type="checkbox" data-node="file" checked><span class="dot" style="background:var(--file)"></span>Files</label>
<label><input type="checkbox" data-node="class" checked><span class="dot" style="background:var(--class)"></span>Classes</label>
<label><input type="checkbox" data-node="function" checked><span class="dot" style="background:var(--function)"></span>Functions</label>
<label><input type="checkbox" data-node="method" checked><span class="dot" style="background:var(--method)"></span>Methods</label>
<h2>Show relationships</h2>
<label><input type="checkbox" data-edge="imports" checked>Imports</label>
<label><input type="checkbox" data-edge="calls" checked>Calls</label>
<label><input type="checkbox" data-edge="inherits" checked>Inheritance</label>
<h2>Certainty</h2>
<label><input type="checkbox" data-cert="confirmed" checked>Confirmed</label>
<label><input type="checkbox" data-cert="ambiguous" checked>Ambiguous</label>
<label><input type="checkbox" data-cert="unresolved" checked>Unresolved</label>
<label><input type="checkbox" data-cert="external" checked>External</label>
<label><input type="checkbox" data-cert="dynamic" checked>Dynamic</label>
<h2>View</h2><button id="reset" type="button">Reset view</button> <button id="fitbtn" type="button">Fit</button>
<p class="kv">Drag to pan, scroll to zoom, click a node or edge for details. Confirmed relationships are solid lines.</p>
<h2>Legend</h2>
<div class="legend-row"><span class="dot" style="background:var(--file)"></span>File / module</div>
<div class="legend-row"><span class="dot" style="background:var(--class)"></span>Class</div>
<div class="legend-row"><span class="dot" style="background:var(--function)"></span>Function</div>
<div class="legend-row"><span class="dot" style="background:var(--method)"></span>Method</div>
<div class="legend-row"><span class="legend-line" style="background:var(--confirmed)"></span>Confirmed</div>
<div class="legend-row"><span class="legend-line" style="background:var(--ambiguous);border-top:2px dashed var(--ambiguous);background:none;height:0"></span>Ambiguous</div>
<div class="legend-row"><span class="legend-line" style="background:none;border-top:2px dotted var(--unresolved)"></span>Unresolved</div>
<div class="legend-row"><span class="legend-line" style="background:none;border-top:2px dotted var(--external)"></span>External</div>
<div class="legend-row"><span class="legend-line" style="background:none;border-top:2px dotted var(--dynamic)"></span>Dynamic</div>
</aside>
<main id="stage"><canvas id="c" aria-label="Repository graph" role="img" tabindex="0"></canvas><div id="empty">No Python files were discovered in this repository.</div><div id="error">Graph data could not be rendered.</div></main>
<aside id="right"><h2>Details</h2><div id="details" class="kv">Select a node or edge.</div></aside>
</div>
<script id="data" type="application/json">__DATA__</script>
<script>
"use strict";
(function(){
var D = null;
try { D = JSON.parse(document.getElementById("data").textContent); }
catch(e){ document.getElementById("error").classList.add("show"); return; }
if(!D || !Array.isArray(D.nodes)){ document.getElementById("error").classList.add("show"); return; }
var nodes = D.nodes, edges = D.edges || [], uncertain = D.uncertain || [];
var out = nodes.map(function(){return [];}); var inc = nodes.map(function(){return [];});
edges.forEach(function(e,i){ if(e.s>=0&&e.s<nodes.length&&e.t>=0&&e.t<nodes.length){ out[e.s].push(i); inc[e.t].push(i); }});
var uBySrc = nodes.map(function(){return [];});
uncertain.forEach(function(u,i){ if(u.s>=0&&u.s<nodes.length){ uBySrc[u.s].push(i); }});
var cs = getComputedStyle(document.documentElement);
function col(n){return cs.getPropertyValue("--"+n).trim();}
var cv = document.getElementById("c"), ctx = cv.getContext("2d");
var view = {x:0,y:0,k:1}, sel = null, selType = null, hl = null, drag = null;
var showNode = {file:true,"class":true,"function":true,method:true};
var showEdge = {imports:true,calls:true,inherits:true};
var showCert = {confirmed:true,ambiguous:true,unresolved:true,external:true,dynamic:true};
document.getElementById("repo").textContent = D.repository || "";
document.getElementById("counts").textContent = (D.shown||nodes.length) + " of " + (D.total||nodes.length) + " nodes \u00b7 fingerprint " + (D.fingerprint||"");
if ((D.shown||nodes.length) < (D.total||nodes.length)) document.getElementById("trunc").textContent = "Showing a bounded subset; full data is in graph/repository.json.";
var uc = uncertain.length;
if (uc) document.getElementById("uncertain-count").textContent = uc + " uncertain relationship" + (uc===1?"":"s");
if (!nodes.length) document.getElementById("empty").classList.add("show");

function resize(){var r=cv.getBoundingClientRect(),d=window.devicePixelRatio||1;cv.width=Math.max(1,r.width*d);cv.height=Math.max(1,r.height*d);ctx.setTransform(d,0,0,d,0,0);draw();}
function fit(){
  if(!nodes.length){view={x:0,y:0,k:1};return;}
  var x0=1e9,y0=1e9,x1=-1e9,y1=-1e9;
  nodes.forEach(function(n){ if(!showNode[n.k])return; x0=Math.min(x0,n.x);y0=Math.min(y0,n.y);x1=Math.max(x1,n.x);y1=Math.max(y1,n.y);});
  if(x0===1e9){view={x:0,y:0,k:1};return;}
  var r=cv.getBoundingClientRect(),w=Math.max(1,x1-x0+120),h=Math.max(1,y1-y0+120);
  var k=Math.min(r.width/w,r.height/h,2.5);
  view={k:k,x:r.width/2-((x0+x1)/2)*k,y:r.height/2-((y0+y1)/2)*k};
}
function visible(i){return showNode[nodes[i].k];}
function inView(i){var n=nodes[i];var sxv=n.x*view.k+view.x, syv=n.y*view.k+view.y;var r=cv.getBoundingClientRect();return sxv>-60 && sxv<r.width+60 && syv>-60 && syv<r.height+60;}
function sx(n){return n.x*view.k+view.x;} function sy(n){return n.y*view.k+view.y;}
function nodeColor(n){return col(n.k==="file"?"file":n.k==="class"?"class":n.k==="method"?"method":"function");}
function edgeColor(e){
  if(e.res==="ambiguous") return col("ambiguous");
  if(e.res==="unresolved") return col("unresolved");
  if(e.res==="external") return col("external");
  if(e.res==="dynamic") return col("dynamic");
  if(e.k==="imports") return col("file");
  if(e.k==="inherits") return col("class");
  return col("function");
}
function edgeDash(e){
  if(e.res==="ambiguous") return [6,4];
  if(e.res==="unresolved") return [2,4];
  if(e.res==="external") return [2,2];
  if(e.res==="dynamic") return [8,3,2,3];
  return [];
}
function drawEdge(e, on){
  var a=nodes[e.s],b=nodes[e.t];
  if(!a||!b) return;
  if(!showEdge[e.k]) return;
  if(!visible(e.s)||!visible(e.t)) return;
  if(!inView(e.s)&&!inView(e.t)) return;
  var st=edgeStyle(e,on);
  ctx.strokeStyle=st.color;
  ctx.globalAlpha=st.alpha;
  ctx.lineWidth=st.width;
  ctx.setLineDash(st.dash);
  ctx.beginPath();ctx.moveTo(sx(a),sy(a));ctx.lineTo(sx(b),sy(b));ctx.stroke();
  ctx.setLineDash([]);
}
function edgeStyle(e,on){
  var alpha = on?0.95:(sel?0.06:0.28);
  var width = on?1.8:0.9;
  if(e.res!=="resolved"){ alpha = on?0.9:(sel?0.04:0.5); }
  return {color:edgeColor(e),dash:edgeDash(e),alpha:alpha,width:width};
}
function draw(){
  var r=cv.getBoundingClientRect();ctx.clearRect(0,0,r.width,r.height);
  var neigh=null;
  if(sel&&sel.type==="node"&&sel.id>=0){neigh={};neigh[sel.id]=1;(out[sel.id]||[]).concat(inc[sel.id]||[]).forEach(function(i){var e=edges[i];if(e){neigh[e.s]=1;neigh[e.t]=1;}});}
  // confirmed edges
  edges.forEach(function(e,i){
    var on = sel&&sel.type==="edge"&&sel.id===i;
    if(sel&&sel.type==="node"){ on = (e.s===sel.id||e.t===sel.id); }
    drawEdge(e,on);
  });
  // ambiguous uncertain lines
  if(showCert.ambiguous){
    uncertain.forEach(function(u){
      if(u.res!=="ambiguous") return;
      if(!showEdge[u.k]) return;
      if(!showCert[u.res]) return;
      if(!visible(u.s)) return;
      (u.targets||[]).forEach(function(ti){
        if(ti<0||ti>=nodes.length) return;
        if(!visible(ti)) return;
        if(!inView(u.s)&&!inView(ti)) return;
        var a=nodes[u.s],b=nodes[ti];
        ctx.strokeStyle=col("ambiguous");
        ctx.globalAlpha = sel?0.15:0.45;
        ctx.lineWidth=1.1;
        ctx.setLineDash([6,4]);
        ctx.beginPath();ctx.moveTo(sx(a),sy(a));ctx.lineTo(sx(b),sy(b));ctx.stroke();
        ctx.setLineDash([]);
      });
    });
  }
  ctx.globalAlpha=1;
  // nodes
  nodes.forEach(function(n,i){
    if(!visible(i)) return;
    if(!inView(i) && sel===null) return;
    var dim = false;
    if(sel&&sel.type==="node"&&sel.id>=0){ dim = (sel.id!==i && !(neigh&&neigh[i])); }
    if(hl && !hl[i]) dim = true;
    ctx.globalAlpha = dim?0.15:1;
    ctx.fillStyle = nodeColor(n);
    var s=sx(n),t=sy(n),rad=Math.max(2,n.r*Math.min(view.k,2.2));
    ctx.beginPath();
    if(n.k==="file"){ctx.rect(s-rad,t-rad,rad*2,rad*2);}else{ctx.arc(s,t,rad,0,6.2832);}
    ctx.fill();
    if(sel&&sel.type==="node"&&sel.id===i){ctx.strokeStyle=col("sel");ctx.lineWidth=2;ctx.stroke();}
    if(sel&&sel.type==="edge"){ /* highlight endpoints */ }
    if((n.k==="file"&&view.k>0.3)||view.k>1.5|| (sel&&sel.type==="node"&&sel.id===i)){
      ctx.globalAlpha = dim?0.25:1;
      ctx.fillStyle=col("fg");
      ctx.font="11px system-ui,sans-serif";
      ctx.fillText(n.n,s+rad+3,t+3);
    }
  });
  ctx.globalAlpha=1;
  // highlight selected edge endpoints
  if(sel&&sel.type==="edge"&&sel.id>=0&&sel.id<edges.length){
    var e=edges[sel.id];
    [e.s,e.t].forEach(function(i){var n=nodes[i];if(!n)return;var s=sx(n),t=sy(n),rad=Math.max(3,n.r*Math.min(view.k,2.2)+2);ctx.strokeStyle=col("sel");ctx.lineWidth=2;ctx.beginPath();ctx.arc(s,t,rad,0,6.2832);ctx.stroke();});
  }
}
function pickNode(px,py){
  var best=-1,bd=1e9;
  nodes.forEach(function(n,i){
    if(!visible(i)) return;
    var dx=sx(n)-px,dy=sy(n)-py,d=dx*dx+dy*dy,rad=Math.max(5,n.r*Math.min(view.k,2.2))+4;
    if(d<=rad*rad&&d<bd){bd=d;best=i;}
  });
  return best;
}
function distPointToSeg(px,py,x1,y1,x2,y2){
  var dx=x2-x1,dy=y2-y1;
  if(dx===0&&dy===0) return Math.hypot(px-x1,py-y1);
  var t=((px-x1)*dx+(py-y1)*dy)/(dx*dx+dy*dy);
  t=Math.max(0,Math.min(1,t));
  return Math.hypot(px-(x1+t*dx), py-(y1+t*dy));
}
function pickEdge(px,py){
  var best=-1,bd=8; // 8px threshold
  edges.forEach(function(e,i){
    if(!showEdge[e.k]) return;
    if(!visible(e.s)||!visible(e.t)) return;
    var a=nodes[e.s],b=nodes[e.t];
    var d=distPointToSeg(px,py,sx(a),sy(a),sx(b),sy(b));
    if(d<bd){bd=d;best=i;}
  });
  // ambiguous uncertain
  if(best<0 && showCert.ambiguous){
    uncertain.forEach(function(u,ui){
      if(u.res!=="ambiguous") return;
      if(!showEdge[u.k]) return;
      if(!visible(u.s)) return;
      (u.targets||[]).forEach(function(ti){
        if(ti<0||ti>=nodes.length) return;
        if(!visible(ti)) return;
        var a=nodes[u.s],b=nodes[ti];
        var d=distPointToSeg(px,py,sx(a),sy(a),sx(b),sy(b));
        if(d<bd){bd=d;best=-(ui+1);}
      });
    });
  }
  return best;
}
function pick(px,py){
  var ni=pickNode(px,py);
  if(ni>=0) return {type:"node",id:ni};
  var ei=pickEdge(px,py);
  if(ei>=0) return {type:"edge",id:ei};
  if(ei<0) return {type:"uambiguous",id:-(ei+1)};
  return null;
}

function badge(text,cls){var b=document.createElement("span");b.className="badge";b.textContent=text;if(cls)b.style.borderColor=cls;b.style.color=cls;return b;}

function li(parent,i,note){
  var l=document.createElement("li"),a=document.createElement("a");
  a.textContent=nodes[i].q; a.addEventListener("click",function(){select({type:"node",id:i});});
  l.appendChild(a);
  if(note){l.appendChild(document.createTextNode(" "+note));}
  parent.appendChild(l);
}
function section(box,title,idxs,pickEnd,note){
  var h=document.createElement("div");h.className="kv";h.style.fontWeight="600";h.textContent=title+" ("+idxs.length+")";box.appendChild(h);
  var ul=document.createElement("ul");
  idxs.slice(0,40).forEach(function(i){li(ul,pickEnd(edges[i]),note);});
  box.appendChild(ul);
  if(idxs.length>40){var m=document.createElement("div");m.className="kv";m.textContent="\u2026 "+(idxs.length-40)+" more";box.appendChild(m);}
}

function select(s){
  sel=s;
  var box=document.getElementById("details");box.textContent="";
  if(!s){box.textContent="Select a node or edge.";box.className="kv";draw();return;}
  box.className="";
  if(s.type==="node"){
    var i=s.id; var n=nodes[i];
    var t=document.createElement("div");t.style.fontWeight="600";t.textContent=n.q;box.appendChild(t);
    var k=document.createElement("div");k.className="kv";k.textContent=(n.kind||n.k)+" \u00b7 "+(n.p||"");box.appendChild(k);
    var p=document.createElement("div");p.className="path";p.textContent=(n.p||"")+(n.k==="file"?"":(":"+n.l+(n.e&&n.e!==n.l?"-"+n.e:"")));box.appendChild(p);
    // confirmed outgoing/incoming
    var outEdges = (out[i]||[]).map(function(ei){return ei;});
    var inEdges = (inc[i]||[]).map(function(ei){return ei;});
    var kinds = ["imports","calls","inherits"];
    kinds.forEach(function(kk){
      if(!showEdge[kk]) return;
      var o = outEdges.filter(function(ei){return edges[ei]&&edges[ei].k===kk;});
      var inn = inEdges.filter(function(ei){return edges[ei]&&edges[ei].k===kk;});
      if(o.length){ section(box, "Outgoing "+kk, o, function(e){return e.t;}, ""); }
      if(inn.length){ section(box, "Incoming "+kk, inn, function(e){return e.s;}, ""); }
    });
    // uncertain
    var uOut = uBySrc[i]||[];
    if(uOut.length){
      var uh=document.createElement("div");uh.className="kv";uh.style.fontWeight="600";uh.textContent="Uncertain relationships ("+uOut.length+")";box.appendChild(uh);
      var ul=document.createElement("ul");
      uOut.forEach(function(ui){
        var u=uncertain[ui];
        if(!showCert[u.res]) return;
        var l=document.createElement("li");
        var b=badge(u.res, col(u.res==="ambiguous"?"ambiguous":u.res==="unresolved"?"unresolved":u.res==="external"?"external":"dynamic"));
        l.appendChild(b);
        l.appendChild(document.createTextNode(" "+u.k+" \u2192 "+(u.expr||"")));
        var d=document.createElement("div");d.className="kv";d.style.fontSize="11px";
        d.textContent=(u.p||"")+":"+u.l+(u.e&&u.e!==u.l?"-"+u.e:"")+(u.reason?" \u00b7 "+u.reason:"");
        l.appendChild(d);
        if(u.targets&&u.targets.length){
          var tdiv=document.createElement("div");tdiv.className="kv";tdiv.style.fontSize="11px";tdiv.textContent="Candidates:";
          u.targets.forEach(function(ti){ if(ti<0||ti>=nodes.length) return; var a=document.createElement("a");a.textContent=nodes[ti].q;a.addEventListener("click",function(){select({type:"node",id:ti});});tdiv.appendChild(document.createTextNode(" "));tdiv.appendChild(a);});
          l.appendChild(tdiv);
        }
        if(u.detail){var dd=document.createElement("div");dd.className="kv";dd.style.fontSize="11px";dd.textContent=u.detail;l.appendChild(dd);}
        ul.appendChild(l);
      });
      box.appendChild(ul);
    }
    // incoming uncertain (this node is candidate/target)
    var uIn=[];
    uncertain.forEach(function(u,ui){ if((u.targets||[]).indexOf(i)>=0){ uIn.push(ui); }});
    if(uIn.length){
      var uh2=document.createElement("div");uh2.className="kv";uh2.style.fontWeight="600";uh2.textContent="Incoming uncertain ("+uIn.length+")";box.appendChild(uh2);
      var ul2=document.createElement("ul");
      uIn.forEach(function(ui){
        var u=uncertain[ui];
        if(!showCert[u.res]) return;
        var l=document.createElement("li");
        var b=badge(u.res, col(u.res==="ambiguous"?"ambiguous":u.res==="unresolved"?"unresolved":u.res==="external"?"external":"dynamic"));
        l.appendChild(b);
        var a=document.createElement("a");a.textContent=nodes[u.s]?nodes[u.s].q:"?";a.addEventListener("click",function(){select({type:"node",id:u.s});});
        l.appendChild(document.createTextNode(" "+u.k+" from "));l.appendChild(a);
        ul2.appendChild(l);
      });
      box.appendChild(ul2);
    }
  } else if(s.type==="edge"){
    var ei=s.id;
    if(ei<0||ei>=edges.length){ box.textContent="Edge not found."; draw(); return; }
    var e=edges[ei];
    var a=nodes[e.s], b=nodes[e.t];
    var t=document.createElement("div");t.style.fontWeight="600";t.textContent=(a?a.q:"?")+" \u2192 "+(b?b.q:"?");box.appendChild(t);
    var k=document.createElement("div");k.className="kv";k.textContent=e.k+" \u00b7 "+e.res;box.appendChild(k);
    var p=document.createElement("div");p.className="path";p.textContent=(e.p||"")+":"+ (e.l||"") + (e.e&&e.e!==e.l?"-"+e.e:"");box.appendChild(p);
    var c=document.createElement("div");c.className="kv";c.textContent="Confidence: "+(e.conf||"");box.appendChild(c);
    // jump links
    var nav=document.createElement("div");nav.style.marginTop="8px";
    if(a){var la=document.createElement("a");la.textContent="Source node";la.addEventListener("click",function(){select({type:"node",id:e.s});});nav.appendChild(la);}
    nav.appendChild(document.createTextNode(" "));
    if(b){var lb=document.createElement("a");lb.textContent="Target node";lb.addEventListener("click",function(){select({type:"node",id:e.t});});nav.appendChild(lb);}
    box.appendChild(nav);
  } else if(s.type==="uambiguous"){
    var ui=s.id;
    if(ui<0||ui>=uncertain.length){ box.textContent="Relationship not found."; draw(); return; }
    var u=uncertain[ui];
    var t=document.createElement("div");t.style.fontWeight="600";t.textContent=(nodes[u.s]?nodes[u.s].q:"?")+" \u2192 "+(u.expr||"");box.appendChild(t);
    var b=badge(u.res, col(u.res==="ambiguous"?"ambiguous":u.res==="unresolved"?"unresolved":u.res==="external"?"external":"dynamic"));
    box.appendChild(b);
    var k=document.createElement("div");k.className="kv";k.textContent=u.k+" \u00b7 "+(u.reason||"");box.appendChild(k);
    var p=document.createElement("div");p.className="path";p.textContent=(u.p||"")+":"+u.l+(u.e&&u.e!==u.l?"-"+u.e:"");box.appendChild(p);
    if(u.detail){var dd=document.createElement("div");dd.className="kv";dd.textContent=u.detail;box.appendChild(dd);}
    if(u.targets&&u.targets.length){
      var th=document.createElement("div");th.className="kv";th.style.fontWeight="600";th.textContent="Candidates:";box.appendChild(th);
      var ul=document.createElement("ul");
      u.targets.forEach(function(ti){ if(ti<0||ti>=nodes.length) return; li(ul,ti,"");});
      box.appendChild(ul);
    }
  }
  if(s&&s.type==="node"&&s.id>=0){
    var r=cv.getBoundingClientRect();var n=nodes[s.id];view.x=r.width/2-n.x*view.k;view.y=r.height/2-n.y*view.k;
  }
  draw();
}

cv.addEventListener("mousedown",function(e){drag={x:e.clientX,y:e.clientY,vx:view.x,vy:view.y,moved:false};cv.classList.add("drag");});
window.addEventListener("mousemove",function(e){if(!drag)return;var dx=e.clientX-drag.x,dy=e.clientY-drag.y;if(Math.abs(dx)+Math.abs(dy)>3)drag.moved=true;view.x=drag.vx+dx;view.y=drag.vy+dy;draw();});
window.addEventListener("mouseup",function(e){
  if(!drag)return;var moved=drag.moved;drag=null;cv.classList.remove("drag");
  if(!moved){var r=cv.getBoundingClientRect();var pt=pick(e.clientX-r.left,e.clientY-r.top);if(pt)select(pt);}
});
cv.addEventListener("wheel",function(e){
  e.preventDefault();var r=cv.getBoundingClientRect(),px=e.clientX-r.left,py=e.clientY-r.top;
  var f=Math.exp(-e.deltaY*0.0015),nk=Math.min(12,Math.max(0.02,view.k*f)),real=nk/view.k;
  view.x=px-(px-view.x)*real;view.y=py-(py-view.y)*real;view.k=nk;draw();
},{passive:false});
cv.addEventListener("keydown",function(e){
  if(e.key==="+"||e.key==="="){view.k=Math.min(12,view.k*1.2);draw();e.preventDefault();}
  else if(e.key==="-"){view.k=Math.max(0.02,view.k/1.2);draw();e.preventDefault();}
  else if(e.key==="ArrowLeft"){view.x+=40;draw();e.preventDefault();}
  else if(e.key==="ArrowRight"){view.x-=40;draw();e.preventDefault();}
  else if(e.key==="ArrowUp"){view.y+=40;draw();e.preventDefault();}
  else if(e.key==="ArrowDown"){view.y-=40;draw();e.preventDefault();}
  else if(e.key==="0"){fit();draw();e.preventDefault();}
});
Array.prototype.forEach.call(document.querySelectorAll("[data-node]"),function(el){el.addEventListener("change",function(){showNode[el.dataset.node]=el.checked;draw();});});
Array.prototype.forEach.call(document.querySelectorAll("[data-edge]"),function(el){el.addEventListener("change",function(){showEdge[el.dataset.edge]=el.checked;draw();});});
Array.prototype.forEach.call(document.querySelectorAll("[data-cert]"),function(el){el.addEventListener("change",function(){showCert[el.dataset.cert]=el.checked;draw();});});
document.getElementById("reset").addEventListener("click",function(){sel=null;hl=null;document.getElementById("q").value="";fit();select(null);});
document.getElementById("fitbtn").addEventListener("click",function(){fit();draw();});
document.getElementById("q").addEventListener("input",function(e){
  var v=e.target.value.trim().toLowerCase();
  if(!v){hl=null;draw();return;}
  hl={};var first=-1;nodes.forEach(function(n,i){if((n.q||"").toLowerCase().indexOf(v)>=0||(n.p||"").toLowerCase().indexOf(v)>=0){hl[i]=1;if(first<0)first=i;}});
  if(first>=0){var r=cv.getBoundingClientRect();view.x=r.width/2-nodes[first].x*view.k;view.y=r.height/2-nodes[first].y*view.k;}
  draw();
});
window.addEventListener("resize",resize);
resize();fit();draw();
})();
</script>
</body>
</html>
"""
