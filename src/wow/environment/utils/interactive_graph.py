import json
import networkx as nx
from pathlib import Path
from .graph_utils import create_dependency_graph


def create_interactive_graph(json_file_path: str, output_path: str) -> None:
    """Generate interactive HTML visualization from tool_graph.json."""

    # Use existing function to create graph
    G = create_dependency_graph(json_file_path)

    # Calculate positions using grid layout
    color_map = {'post': '#4CAF50', 'put': '#2196F3', 'patch': '#FF9800', 'delete': '#F44336'}
    tool_types_order = ['post', 'put', 'patch', 'delete']
    nodes_by_type = {t: sorted([n for n in G.nodes() if G.nodes[n].get('tool_type') == t]) for t in tool_types_order}

    nodes_per_row = 4
    x_spacing, y_spacing, region_x_offset = 3.0, 2.5, 14
    region_x_starts = [i * region_x_offset for i in range(4)]
    pos = {}

    for col_idx, tool_type in enumerate(tool_types_order):
        nodes = nodes_by_type[tool_type]
        if not nodes:
            continue
        num_rows = (len(nodes) + nodes_per_row - 1) // nodes_per_row
        grid_height = num_rows * y_spacing
        y_offset = -grid_height / 2 + y_spacing / 2
        for idx, node in enumerate(nodes):
            row, col = idx // nodes_per_row, idx % nodes_per_row
            pos[node] = (region_x_starts[col_idx] + col * x_spacing, y_offset + row * y_spacing)

    # Scale up positions and calculate bounds
    scale = 80
    nodes_data = [{"id": n, "x": pos[n][0]*scale, "y": pos[n][1]*scale, "type": G.nodes[n].get('tool_type'), "color": color_map.get(G.nodes[n].get('tool_type'), '#9E9E9E')} for n in G.nodes()]
    edges_data = [{"source": e[0], "target": e[1]} for e in G.edges()]

    # Calculate bounds with padding
    min_x = min(n["x"] for n in nodes_data) - 150
    max_x = max(n["x"] for n in nodes_data) + 150
    min_y = min(n["y"] for n in nodes_data) - 200
    max_y = max(n["y"] for n in nodes_data) + 100
    width = max_x - min_x
    height = max_y - min_y

    html = f'''<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"><title>Tool Dependency Graph</title>
<style>body{{margin:0;font-family:sans-serif;background:#fff;overflow:auto}}
svg{{width:100%;height:100vh;display:block}}
.node{{cursor:pointer;transition:opacity .3s}}.node circle{{stroke:#333;stroke-width:2.5}}
.node text{{fill:#fff;font-size:12px;font-weight:bold;text-anchor:middle;pointer-events:none}}
.edge{{stroke:#555;stroke-width:2;fill:none;opacity:.6;transition:opacity .3s}}
.dimmed{{opacity:.15!important}}
marker path{{transition:opacity .3s}}
.header{{fill:#fff;font-size:16px;font-weight:bold;text-anchor:middle}}
.header-bg{{stroke:#333;stroke-width:2.5}}</style>
</head>
<body>
<svg id="graph" viewBox="{min_x} {min_y} {width} {height}">
<defs><marker id="arrow" markerWidth="12" markerHeight="12" refX="11" refY="6" orient="auto" markerUnits="userSpaceOnUse">
<path d="M0,0 L0,12 L12,6 z" fill="#555"/></marker></defs>
<g id="edges"></g><g id="nodes"></g><g id="headers"></g>
</svg>
<script>
const nodes={json.dumps(nodes_data)},edges={json.dumps(edges_data)};
const scale={scale};
const headers=[
{{x:{region_x_starts[0]*scale},y:{min_y+50},text:"CREATE (POST)",color:"#4CAF50"}},
{{x:{region_x_starts[1]*scale},y:{min_y+50},text:"UPDATE (PUT)",color:"#2196F3"}},
{{x:{region_x_starts[2]*scale},y:{min_y+50},text:"MODIFY (PATCH)",color:"#FF9800"}},
{{x:{region_x_starts[3]*scale},y:{min_y+50},text:"DELETE",color:"#F44336"}}
];
const nodeMap=new Map(nodes.map(n=>[n.id,n]));
let selected=null;

const edgesG=document.getElementById('edges');
const nodeRadius=45;
const arrowOffset=12;
edges.forEach(e=>{{
    const s=nodeMap.get(e.source),t=nodeMap.get(e.target);
    const line=document.createElementNS('http://www.w3.org/2000/svg','path');

    if(e.source===e.target){{
        // Self-loop: large circular arc above the node
        const loopSize=nodeRadius*3;
        const sx=s.x-nodeRadius*0.5,sy=s.y-nodeRadius*0.866;
        const tx=s.x+nodeRadius*0.5,ty=s.y-nodeRadius*0.866;
        const cx1=s.x-loopSize*0.8,cy1=s.y-loopSize;
        const cx2=s.x+loopSize*0.8,cy2=s.y-loopSize;
        line.setAttribute('d',`M${{sx}},${{sy}} C${{cx1}},${{cy1}} ${{cx2}},${{cy2}} ${{tx}},${{ty}}`);
    }}else{{
        // Regular edge
        const dx=t.x-s.x,dy=t.y-s.y;
        const dist=Math.sqrt(dx*dx+dy*dy);
        const ux=dx/dist,uy=dy/dist;
        const sx=s.x+ux*nodeRadius,sy=s.y+uy*nodeRadius;
        const tx=t.x-ux*(nodeRadius+arrowOffset),ty=t.y-uy*(nodeRadius+arrowOffset);
        const cx=(sx+tx)/2+dy*0.15,cy=(sy+ty)/2-dx*0.15;
        line.setAttribute('d',`M${{sx}},${{sy}} Q${{cx}},${{cy}} ${{tx}},${{ty}}`);
    }}

    line.setAttribute('class','edge');
    line.setAttribute('marker-end','url(#arrow)');
    line.dataset.source=e.source;
    line.dataset.target=e.target;
    edgesG.appendChild(line);
}});

const nodesG=document.getElementById('nodes');
nodes.forEach(n=>{{
    const g=document.createElementNS('http://www.w3.org/2000/svg','g');
    g.setAttribute('class','node');
    g.setAttribute('transform',`translate(${{n.x}},${{n.y}})`);
    const circle=document.createElementNS('http://www.w3.org/2000/svg','circle');
    circle.setAttribute('r','45');
    circle.setAttribute('fill',n.color);
    g.appendChild(circle);
    const text=document.createElementNS('http://www.w3.org/2000/svg','text');
    const words=n.id.split('_');
    const startY=-(words.length-1)*0.6;
    words.forEach((word,i)=>{{
        const tspan=document.createElementNS('http://www.w3.org/2000/svg','tspan');
        tspan.textContent=word;
        tspan.setAttribute('x','0');
        tspan.setAttribute('dy',i===0?`${{startY}}em`:'1.2em');
        text.appendChild(tspan);
    }});
    g.appendChild(text);
    g.onclick=()=>{{
        if(selected===n.id){{selected=null;document.querySelectorAll('.dimmed').forEach(el=>el.classList.remove('dimmed'));return}}
        selected=n.id;
        const connected=new Set([n.id]);
        edges.forEach(e=>{{if(e.source===n.id)connected.add(e.target);if(e.target===n.id)connected.add(e.source)}});
        document.querySelectorAll('.node').forEach(node=>{{if(!connected.has(node.__data__))node.classList.add('dimmed')}});
        document.querySelectorAll('.edge').forEach(edge=>{{
            if(edge.dataset.source!==n.id&&edge.dataset.target!==n.id)edge.classList.add('dimmed');
        }});
    }};
    g.__data__=n.id;
    nodesG.appendChild(g);
}});

const headersG=document.getElementById('headers');
headers.forEach(h=>{{
    const rect=document.createElementNS('http://www.w3.org/2000/svg','rect');
    rect.setAttribute('x',h.x-80);
    rect.setAttribute('y',h.y-15);
    rect.setAttribute('width','160');
    rect.setAttribute('height','30');
    rect.setAttribute('rx','10');
    rect.setAttribute('fill',h.color);
    rect.setAttribute('class','header-bg');
    headersG.appendChild(rect);
    const text=document.createElementNS('http://www.w3.org/2000/svg','text');
    text.setAttribute('x',h.x);
    text.setAttribute('y',h.y+5);
    text.setAttribute('class','header');
    text.textContent=h.text;
    headersG.appendChild(text);
}});
</script>
</body>
</html>'''

    with open(output_path, 'w') as f:
        f.write(html)
    print(f"Interactive graph saved to {output_path}")