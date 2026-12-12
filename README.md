# heavy-haulers-model-review
3D truck models for Heavy Haulers technical review

Automated static GLB inspection and GLB-to-FBX preparation workflows are configured. Reports and converted assets are retained as workflow artifacts.


Model conversion workflow now installs the system NumPy package required by Blender's glTF importer.

Conversion runner pinned to Blender 5.2.5 LTS because Blender 4.0 does not support EXT_meshopt_compression.
