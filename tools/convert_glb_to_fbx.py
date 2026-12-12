import bpy, json, os, sys, struct
from pathlib import Path

source_dir = Path(os.environ.get("MODEL_SOURCE_DIR", ".")).resolve()
out_dir = Path(os.environ.get("MODEL_OUTPUT_DIR", "converted")).resolve()
out_dir.mkdir(parents=True, exist_ok=True)
temp_dir = out_dir / "_preprocessed"
temp_dir.mkdir(exist_ok=True)

def strip_basisu_textures(src, dst):
    data = src.read_bytes()
    if data[:4] != b"glTF":
        raise RuntimeError("Invalid GLB header")
    version, total_length = struct.unpack_from("<II", data, 4)
    if version != 2 or total_length != len(data):
        raise RuntimeError("Unsupported or truncated GLB")
    offset = 12
    chunks = []
    while offset < len(data):
        length, chunk_type = struct.unpack_from("<II", data, offset)
        offset += 8
        chunk = data[offset:offset + length]
        offset += length
        chunks.append((chunk_type, chunk))
    json_index = next((i for i, (kind, _) in enumerate(chunks) if kind == 0x4E4F534A), None)
    if json_index is None:
        raise RuntimeError("GLB JSON chunk missing")
    doc = json.loads(chunks[json_index][1].decode("utf-8").rstrip(" \\t\\r\\n\\0"))
    used = doc.get("extensionsUsed", [])
    if "KHR_texture_basisu" not in used:
        return src
    # Blender's bundled importer cannot decode this KTX2 extension; retain geometry and material factors.
    for material in doc.get("materials", []):
        for key in list(material.keys()):
            if key.endswith("Texture"):
                material.pop(key, None)
        pbr = material.get("pbrMetallicRoughness")
        if isinstance(pbr, dict):
            pbr.pop("baseColorTexture", None)
            pbr.pop("metallicRoughnessTexture", None)
        for ext in material.get("extensions", {}).values():
            if isinstance(ext, dict):
                for key in list(ext.keys()):
                    if key.endswith("Texture"):
                        ext.pop(key, None)
    doc.pop("textures", None)
    doc.pop("images", None)
    doc.pop("samplers", None)
    doc["extensionsUsed"] = [x for x in used if x != "KHR_texture_basisu"]
    doc["extensionsRequired"] = [x for x in doc.get("extensionsRequired", []) if x != "KHR_texture_basisu"]
    encoded = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    encoded += b" " * ((4 - len(encoded) % 4) % 4)
    chunks[json_index] = (0x4E4F534A, encoded)
    output = bytearray(b"glTF" + struct.pack("<II", 2, 0))
    for kind, chunk in chunks:
        output += struct.pack("<II", len(chunk), kind) + chunk
    struct.pack_into("<I", output, 8, len(output))
    dst.write_bytes(output)
    return dst

results = []
for src in sorted(source_dir.glob("*.glb")):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    try:
        prepared = strip_basisu_textures(src, temp_dir / src.name)
        bpy.ops.import_scene.gltf(filepath=str(prepared))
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
            "basisu_textures_stripped": prepared != src,
            "status": "converted"
        })
    except Exception as exc:
        results.append({"source": src.name, "status": "failed", "error": str(exc)})
        print(f"CONVERSION FAILED: {src.name}: {exc}", file=sys.stderr)
(out_dir / "conversion-report.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
print(json.dumps(results, indent=2))
if any(r["status"] != "converted" for r in results):
    raise SystemExit(1)
