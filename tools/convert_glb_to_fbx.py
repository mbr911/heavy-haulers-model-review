import bpy, json, os, sys
from pathlib import Path

source_dir = Path(os.environ.get("MODEL_SOURCE_DIR", ".")).resolve()
out_dir = Path(os.environ.get("MODEL_OUTPUT_DIR", "converted")).resolve()
out_dir.mkdir(parents=True, exist_ok=True)
results = []
for src in sorted(source_dir.glob("*.glb")):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    try:
        bpy.ops.import_scene.gltf(filepath=str(src))
        mesh_objects = [o for o in bpy.context.scene.objects if o.type == "MESH"]
        if not mesh_objects:
            raise RuntimeError("Import produced no mesh objects")
        for obj in mesh_objects:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = mesh_objects[0]
        dest = out_dir / (src.stem + ".fbx")
        bpy.ops.export_scene.fbx(
            filepath=str(dest), use_selection=False, object_types={"MESH", "EMPTY"},
            apply_unit_scale=True, apply_scale_options="FBX_SCALE_ALL",
            add_leaf_bones=False, bake_anim=False, path_mode="COPY",
            embed_textures=True, mesh_smooth_type="FACE"
        )
        results.append({
            "source": src.name, "fbx": dest.name, "fbx_bytes": dest.stat().st_size,
            "objects": len(bpy.context.scene.objects),
            "mesh_objects": len(mesh_objects),
            "materials": len(bpy.data.materials),
            "textures": len([i for i in bpy.data.images if i.source == "FILE" or i.packed_file]),
            "status": "converted"
        })
    except Exception as exc:
        results.append({"source": src.name, "status": "failed", "error": str(exc)})
        print(f"CONVERSION FAILED: {src.name}: {exc}", file=sys.stderr)
(out_dir / "conversion-report.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
print(json.dumps(results, indent=2))
if any(r["status"] != "converted" for r in results):
    raise SystemExit(1)
