import bpy, json, os, sys, struct, subprocess, shutil
from pathlib import Path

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
        dest = out_dir / (src.stem + ".fbx")
        bpy.ops.export_scene.fbx(
            filepath=str(dest), use_selection=False, object_types={"MESH", "EMPTY"},
            apply_unit_scale=True, apply_scale_options="FBX_SCALE_ALL",
            add_leaf_bones=False, bake_anim=False, path_mode="COPY",
            embed_textures=True, mesh_smooth_type="FACE"
        )
        if not dest.exists() or dest.stat().st_size == 0:
            raise RuntimeError("FBX export produced an empty file")
        results.append({
            "source": src.name, "fbx": dest.name, "fbx_bytes": dest.stat().st_size,
            "objects": len(bpy.context.scene.objects),
            "mesh_objects": len(mesh_objects),
            "materials": len(bpy.data.materials),
            "textures_loaded": len(texture_images),
            "ktx2_textures_transcoded_to_png": decoded_textures,
            "status": "converted"
        })
    except Exception as exc:
        results.append({"source": src.name, "status": "failed", "error": str(exc)})
        print(f"CONVERSION FAILED: {src.name}: {exc}", file=sys.stderr)
(out_dir / "conversion-report.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
print(json.dumps(results, indent=2))
if not results or any(r["status"] != "converted" for r in results):
    raise SystemExit(1)
