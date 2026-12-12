import bpy, json, os, sys, struct, subprocess, shutil
from pathlib import Path
from mathutils import Vector

source_dir = Path(os.environ.get("MODEL_SOURCE_DIR", ".")).resolve()
out_dir = Path(os.environ.get("MODEL_OUTPUT_DIR", "converted")).resolve()
out_dir.mkdir(parents=True, exist_ok=True)
temp_dir = out_dir / "_preprocessed"
temp_dir.mkdir(exist_ok=True)

def glb_chunks(data):
    if data[:4] != b"glTF":
        raise RuntimeError("Invalid GLB header")
    version, total_length = struct.unpack_from("<II", data, 4)
    if version != 2 or total_length != len(data):
        raise RuntimeError("Unsupported or truncated GLB")
    offset, chunks = 12, []
    while offset < len(data):
        length, chunk_type = struct.unpack_from("<II", data, offset)
        offset += 8
        chunks.append((chunk_type, data[offset:offset + length]))
        offset += length
    return chunks

def extract_view(doc, binary, view_index):
    view = doc["bufferViews"][view_index]
    start = view.get("byteOffset", 0)
    return binary[start:start + view["byteLength"]]

def prepare_ktx2_glb(src, dst):
    data = src.read_bytes()
    chunks = glb_chunks(data)
    json_index = next((i for i, (kind, _) in enumerate(chunks) if kind == 0x4E4F534A), None)
    bin_index = next((i for i, (kind, _) in enumerate(chunks) if kind == 0x004E4942), None)
    if json_index is None:
        raise RuntimeError("GLB JSON chunk missing")
    doc = json.loads(chunks[json_index][1].decode("utf-8").rstrip(" \\t\\r\\n\\0"))
    used = doc.get("extensionsUsed", [])
    if "KHR_texture_basisu" not in used:
        return src, 0

    if not shutil.which("basisu"):
        raise RuntimeError("Basis Universal 'basisu' transcoder is not installed")
    if bin_index is None:
        raise RuntimeError("GLB binary chunk missing for embedded KTX2 images")
    binary = chunks[bin_index][1]
    texture_dir = temp_dir / (src.stem + "_textures")
    texture_dir.mkdir(parents=True, exist_ok=True)
    decoded_count = 0

    for tex_index, texture in enumerate(doc.get("textures", [])):
        ext = texture.get("extensions", {}).get("KHR_texture_basisu")
        if not ext:
            continue
        image_index = ext["source"]
        image = doc["images"][image_index]
        if "bufferView" not in image:
            raise RuntimeError(f"Texture image {image_index} is not embedded in a GLB bufferView")
        ktx_path = texture_dir / f"image_{image_index}.ktx2"
        ktx_path.write_bytes(extract_view(doc, binary, image["bufferView"]))
        before = set(texture_dir.glob("*.png"))
        subprocess.run(["basisu", "-unpack", "-no_ktx", str(ktx_path)], cwd=str(texture_dir), check=True)
        generated = sorted(set(texture_dir.glob("*.png")) - before)
        if not generated:
            raise RuntimeError(f"Basis Universal produced no PNG for {ktx_path.name}")
        # Use the highest-resolution base-level RGBA output, not a mip level.
        candidates = [p for p in generated if "_0.png" in p.name]
        png_path = candidates[0] if candidates else generated[0]
        final_name = f"texture_{image_index}.png"
        final_path = texture_dir / final_name
        if png_path != final_path:
            shutil.copy2(png_path, final_path)
        image.pop("bufferView", None)
        image.pop("mimeType", None)
        image["uri"] = f"{src.stem}_textures/{final_name}"
        texture["source"] = image_index
        texture.get("extensions", {}).pop("KHR_texture_basisu", None)
        if not texture.get("extensions"):
            texture.pop("extensions", None)
        decoded_count += 1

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
    return dst, decoded_count

results = []
model_manifests = []
for src in sorted(source_dir.glob("*.glb")):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    try:
        prepared, decoded_textures = prepare_ktx2_glb(src, temp_dir / src.name)
        bpy.ops.import_scene.gltf(filepath=str(prepared))
        mesh_objects = [o for o in bpy.context.scene.objects if o.type == "MESH"]
        if not mesh_objects:
            raise RuntimeError("Import produced no mesh objects")
        texture_images = [i for i in bpy.data.images if i.source == "FILE" or i.packed_file]
        if decoded_textures and len(texture_images) < decoded_textures:
            raise RuntimeError(f"Expected {decoded_textures} decoded textures, Blender loaded only {len(texture_images)}")
        for obj in mesh_objects:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = mesh_objects[0]

        scene_objects = []
        for obj in sorted(bpy.context.scene.objects, key=lambda item: item.name.lower()):
            world_corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box] if obj.type == "MESH" else []
            world_min = [min(v[i] for v in world_corners) for i in range(3)] if world_corners else None
            world_max = [max(v[i] for v in world_corners) for i in range(3)] if world_corners else None
            lower = obj.name.lower()
            role = (
                "wheel" if any(token in lower for token in ("wheel", "tyre", "tire", "reifen")) else
                "dump_body" if any(token in lower for token in ("bed", "tipper", "dump", "cargo_box", "body")) else
                "hydraulic" if any(token in lower for token in ("hydraulic", "hoist", "cylinder", "ram", "piston")) else
                "steering" if any(token in lower for token in ("steering", "steer")) else
                "chassis" if any(token in lower for token in ("chassis", "frame", "axle")) else
                "other"
            )
            scene_objects.append({
                "name": obj.name,
                "type": obj.type,
                "parent": obj.parent.name if obj.parent else None,
                "role_hint": role,
                "local_location": [round(float(v), 6) for v in obj.location],
                "local_rotation_euler": [round(float(v), 6) for v in obj.rotation_euler],
                "local_scale": [round(float(v), 6) for v in obj.scale],
                "world_matrix": [[round(float(value), 6) for value in row] for row in obj.matrix_world],
                "dimensions": [round(float(v), 6) for v in obj.dimensions],
                "world_bounds_min": [round(float(v), 6) for v in world_min] if world_min else None,
                "world_bounds_max": [round(float(v), 6) for v in world_max] if world_max else None,
                "vertices": len(obj.data.vertices) if obj.type == "MESH" else 0,
                "polygons": len(obj.data.polygons) if obj.type == "MESH" else 0,
                "materials": [slot.material.name if slot.material else None for slot in obj.material_slots]
            })

        model_manifests.append({
            "source": src.name,
            "fbx": src.stem + ".fbx",
            "scene_objects": scene_objects,
            "mesh_object_count": len(mesh_objects),
            "material_count": len(bpy.data.materials),
            "loaded_image_count": len(texture_images)
        })

        dest = out_dir / (src.stem + ".fbx")
        bpy.ops.export_scene.fbx(
            filepath=str(dest), use_selection=False, object_types={"MESH", "EMPTY"},
            apply_unit_scale=True, apply_scale_options="FBX_SCALE_ALL",
            add_leaf_bones=False, bake_anim=False, path_mode="COPY",
            embed_textures=True, mesh_smooth_type="FACE"
        )
        if not dest.exists() or dest.stat().st_size == 0:
            raise RuntimeError("FBX export produced an empty file")

        base_object_count = len(bpy.context.scene.objects)
        base_mesh_count = len(mesh_objects)
        base_material_count = len(bpy.data.materials)
        base_texture_count = len(texture_images)
        lod_results = []
        official_lod_dir = source_dir / "official-lods"

        if src.stem == "dump-truck-v1-lod0" and official_lod_dir.exists():
            for lod_name in ("LOD1", "LOD2"):
                lod_src = official_lod_dir / ("dump-truck-v1-" + lod_name.lower() + ".glb")
                if not lod_src.exists():
                    raise RuntimeError("Official Tevy " + lod_name + " source file is missing: " + str(lod_src))

                bpy.ops.wm.read_factory_settings(use_empty=True)
                prepared_lod, decoded_lod_textures = prepare_ktx2_glb(
                    lod_src, temp_dir / lod_src.name)
                bpy.ops.import_scene.gltf(filepath=str(prepared_lod))
                lod_mesh_objects = [o for o in bpy.context.scene.objects if o.type == "MESH"]
                if not lod_mesh_objects:
                    raise RuntimeError("Official Tevy " + lod_name + " imported no mesh objects.")

                lod_triangles = sum(
                    max(0, len(poly.vertices) - 2)
                    for obj in lod_mesh_objects for poly in obj.data.polygons
                )
                lod_dest = out_dir / (src.stem + "_" + lod_name + ".fbx")
                bpy.ops.export_scene.fbx(
                    filepath=str(lod_dest), use_selection=False, object_types={"MESH", "EMPTY"},
                    apply_unit_scale=True, apply_scale_options="FBX_SCALE_ALL",
                    add_leaf_bones=False, bake_anim=False, path_mode="COPY",
                    embed_textures=True, mesh_smooth_type="FACE"
                )
                if not lod_dest.exists() or lod_dest.stat().st_size == 0:
                    raise RuntimeError("Official LOD FBX export produced an empty file: " + lod_dest.name)
                lod_results.append({
                    "name": lod_name, "fbx": lod_dest.name,
                    "fbx_bytes": lod_dest.stat().st_size,
                    "triangles": lod_triangles, "source": "official",
                    "textures_transcoded": decoded_lod_textures,
                    "textures_embedded": True
                })
        else:
            for lod_name, ratio in (("LOD1", 0.5), ("LOD2", 0.2)):
                bpy.ops.object.select_all(action="SELECT")
                bpy.ops.object.duplicate()
                duplicates = list(bpy.context.selected_objects)
                lod_triangles = 0

                for obj in duplicates:
                    original_name = obj.name
                    if len(original_name) > 4 and original_name[-4] == "." and original_name[-3:].isdigit():
                        original_name = original_name[:-4]
                    obj.name = original_name + "_" + lod_name

                    if obj.type != "MESH":
                        continue
                    obj.data = obj.data.copy()
                    if len(obj.data.polygons) > 50:
                        modifier = obj.modifiers.new("HH_" + lod_name + "_Decimate", "DECIMATE")
                        modifier.ratio = ratio
                        bpy.ops.object.select_all(action="DESELECT")
                        obj.select_set(True)
                        bpy.context.view_layer.objects.active = obj
                        bpy.ops.object.modifier_apply(modifier=modifier.name)
                    for polygon in obj.data.polygons:
                        lod_triangles += max(0, len(polygon.vertices) - 2)

                bpy.ops.object.select_all(action="DESELECT")
                for obj in duplicates:
                    obj.select_set(True)
                mesh_duplicate = next((obj for obj in duplicates if obj.type == "MESH"), None)
                if mesh_duplicate is None:
                    raise RuntimeError("LOD generation produced no mesh objects for " + lod_name)
                bpy.context.view_layer.objects.active = mesh_duplicate
                lod_dest = out_dir / (src.stem + "_" + lod_name + ".fbx")
                bpy.ops.export_scene.fbx(
                    filepath=str(lod_dest), use_selection=True, object_types={"MESH", "EMPTY"},
                    apply_unit_scale=True, apply_scale_options="FBX_SCALE_ALL",
                    add_leaf_bones=False, bake_anim=False, path_mode="AUTO",
                    embed_textures=False, mesh_smooth_type="FACE"
                )
                if not lod_dest.exists() or lod_dest.stat().st_size == 0:
                    raise RuntimeError("LOD FBX export produced an empty file: " + lod_dest.name)
                lod_results.append({
                    "name": lod_name, "fbx": lod_dest.name,
                    "fbx_bytes": lod_dest.stat().st_size,
                    "triangles": lod_triangles, "decimate_ratio": ratio,
                    "source": "generated"
                })
                for obj in duplicates:
                    bpy.data.objects.remove(obj, do_unlink=True)

        results.append({
            "source": src.name, "fbx": dest.name, "fbx_bytes": dest.stat().st_size,
            "objects": base_object_count,
            "mesh_objects": base_mesh_count,
            "materials": base_material_count,
            "textures_loaded": base_texture_count,
            "ktx2_textures_transcoded_to_png": decoded_textures,
            "lods": lod_results,
            "status": "converted"
        })
    except Exception as exc:
        results.append({"source": src.name, "status": "failed", "error": str(exc)})
        print(f"CONVERSION FAILED: {src.name}: {exc}", file=sys.stderr)
(out_dir / "conversion-report.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
(out_dir / "model-manifest.json").write_text(json.dumps({
    "schema_version": 1,
    "coordinate_system": "Blender world coordinates in metres before FBX axis conversion",
    "models": model_manifests
}, indent=2), encoding="utf-8")
print(json.dumps(results, indent=2))
if not results or any(r["status"] != "converted" for r in results):
    raise SystemExit(1)
