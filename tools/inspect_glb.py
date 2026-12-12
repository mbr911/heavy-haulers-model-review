import json, struct
from pathlib import Path

def inspect(path):
    raw = path.read_bytes()
    magic, version, total = struct.unpack_from("<4sII", raw, 0)
    if magic != b"glTF" or version != 2 or total != len(raw):
        raise ValueError(f"{path.name}: invalid GLB 2.0 container")
    offset, doc = 12, None
    while offset < len(raw):
        length, kind = struct.unpack_from("<II", raw, offset)
        chunk = raw[offset + 8:offset + 8 + length]
        if kind == 0x4E4F534A:
            doc = json.loads(chunk.decode("utf-8").rstrip(" \x00"))
            break
        offset += 8 + length
    if doc is None:
        raise ValueError(f"{path.name}: missing JSON chunk")
    accessors = doc.get("accessors", [])
    meshes, total_vertices, total_triangles = [], 0, 0
    for mi, mesh in enumerate(doc.get("meshes", [])):
        primitives, mv, mt = [], 0, 0
        for pi, prim in enumerate(mesh.get("primitives", [])):
            pos = prim.get("attributes", {}).get("POSITION")
            vertices = accessors[pos].get("count", 0) if pos is not None else 0
            idx = prim.get("indices")
            triangles = accessors[idx].get("count", 0) // 3 if idx is not None else (vertices // 3 if prim.get("mode", 4) == 4 else 0)
            bounds = None
            if pos is not None:
                a = accessors[pos]
                bounds = {"min": a.get("min"), "max": a.get("max")}
            mv += vertices
            mt += triangles
            primitives.append({"primitive": pi, "vertices": vertices, "triangles": triangles, "position_bounds": bounds,
                               "material": prim.get("material"), "mode": prim.get("mode", 4)})
        total_vertices += mv
        total_triangles += mt
        meshes.append({"name": mesh.get("name", f"mesh_{mi}"), "vertices": mv, "triangles": mt, "primitives": primitives})
    nodes = doc.get("nodes", [])
    mesh_instances = {}
    node_rows = []
    for ni, node in enumerate(nodes):
        mesh_idx = node.get("mesh")
        if mesh_idx is not None:
            mesh_instances.setdefault(str(mesh_idx), []).append(node.get("name", f"node_{ni}"))
        node_rows.append({"index": ni, "name": node.get("name", f"node_{ni}"), "mesh": mesh_idx,
                          "children": node.get("children", []), "translation": node.get("translation"),
                          "rotation": node.get("rotation"), "scale": node.get("scale"), "matrix": node.get("matrix")})
    return {
        "file": path.name, "bytes": len(raw), "valid_glb_2": True, "asset": doc.get("asset", {}),
        "scene_count": len(doc.get("scenes", [])), "node_count": len(nodes),
        "mesh_count": len(doc.get("meshes", [])), "primitive_count": sum(len(m.get("primitives", [])) for m in doc.get("meshes", [])),
        "vertex_count_accessor_sum": total_vertices, "triangle_count": total_triangles,
        "material_count": len(doc.get("materials", [])), "texture_count": len(doc.get("textures", [])),
        "image_count": len(doc.get("images", [])), "image_sources": doc.get("images", []),
        "image_mime_types": sorted({i.get("mimeType", "uri") for i in doc.get("images", [])}),
        "animation_count": len(doc.get("animations", [])),
        "animation_names": [a.get("name", f"animation_{i}") for i,a in enumerate(doc.get("animations", []))],
        "extensions_used": doc.get("extensionsUsed", []), "mesh_instances": mesh_instances,
        "meshes": meshes, "nodes": node_rows,
        "materials": [{"name": m.get("name"), "alphaMode": m.get("alphaMode", "OPAQUE"),
                       "doubleSided": m.get("doubleSided", False),
                       "pbrMetallicRoughness": m.get("pbrMetallicRoughness", {})}
                      for m in doc.get("materials", [])]
    }

files = sorted(Path(".").glob("*.glb"))
if not files:
    raise SystemExit("No GLB files found in repository root")
results = [inspect(p) for p in files]
out = Path("model-review")
out.mkdir(exist_ok=True)
(out / "static-model-review.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
lines = ["# Static GLB review", "", "Automated GLB 2.0 container and scene-graph inspection. This does not claim Unity import or device verification.", ""]
for r in results:
    lines += [f"## {r['file']}", "", f"- File size: {r['bytes']:,} bytes ({r['bytes']/1048576:.2f} MiB)",
              f"- Generator / copyright: {r['asset'].get('generator')} / {r['asset'].get('copyright')}",
              f"- GLB 2.0 container: valid", f"- Nodes / meshes / primitives: {r['node_count']} / {r['mesh_count']} / {r['primitive_count']}",
              f"- Accessor vertex total: {r['vertex_count_accessor_sum']:,}", f"- Triangle total: {r['triangle_count']:,}",
              f"- Materials / textures / images: {r['material_count']} / {r['texture_count']} / {r['image_count']}",
              f"- Image formats: {', '.join(r['image_mime_types']) or 'none'}",
              f"- Animations: {r['animation_count']} ({', '.join(r['animation_names']) or 'none'})",
              f"- Extensions: {', '.join(r['extensions_used']) or 'none'}", "", "### Meshes"]
    for m in r["meshes"]:
        lines.append(f"- {m['name']}: {m['vertices']:,} vertices, {m['triangles']:,} triangles, {len(m['primitives'])} primitives")
    lines += ["", "### Named nodes"]
    for n in r["nodes"]:
        lines.append(f"- [{n['index']}] {n['name']} — mesh={n['mesh']}, children={n['children']}, translation={n['translation']}, scale={n['scale']}")
    lines.append("")
(out / "STATIC_REVIEW.md").write_text("\n".join(lines), encoding="utf-8")
print("\n".join(lines))
