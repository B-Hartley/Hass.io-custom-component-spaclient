"""Build a deterministic manual-install ZIP of the physical-evidence fork."""
import ast
import json
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = {
    "__init__.py", "manifest.json", "version.py", "spaclient.py", "status.py",
    "diagnostics.py", "climate.py", "config_flow.py", "const.py",
    "binary_sensor.py", "light.py", "sensor.py", "switch.py", "time.py",
    "strings.json", "translations/en.json",
}


def build(root=ROOT):
    root = Path(root)
    component = root / "custom_components" / "spaclient"
    manifest = json.loads((component / "manifest.json").read_text(encoding="utf-8"))
    version = manifest.get("version", "")
    if manifest.get("domain") != "spaclient" or not re.fullmatch(r"\d+\.\d+\.\d+\.dev\d+", version):
        raise ValueError("Not a versioned Spa Client development fork")
    if manifest.get("documentation") != "https://github.com/B-Hartley/Hass.io-custom-component-spaclient":
        raise ValueError("Manifest does not identify the Hot Tub Manager fork")
    tree = ast.parse((component / "version.py").read_text(encoding="utf-8"))
    values = [ast.literal_eval(node.value) for node in tree.body
              if isinstance(node, ast.Assign) and any(
                  isinstance(target, ast.Name) and target.id == "CLIENT_VERSION"
                  for target in node.targets)]
    if values != [version]:
        raise ValueError("Manifest and runtime versions differ")
    transport = ast.parse((component / "spaclient.py").read_text(encoding="utf-8"))
    methods = {node.name for node in ast.walk(transport)
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if not {"get_control_status_snapshot", "get_connection_diagnostics"} <= methods:
        raise ValueError("Physical-evidence contract missing")
    files = {}
    for path in component.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink: {path}")
        relative = path.relative_to(component)
        if path.is_file() and not any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
            if path.suffix in {".py", ".json", ".yaml", ".png", ".svg"}:
                files[relative.as_posix()] = path
    missing = REQUIRED - files.keys()
    if missing:
        raise ValueError(f"Missing integration files: {sorted(missing)}")
    out = root / "dist" / f"spaclient-fork-{version}.zip"
    out.parent.mkdir(exist_ok=True)
    with ZipFile(out, "w", compression=ZIP_DEFLATED) as archive:
        for name, path in sorted(files.items()):
            entry = ZipInfo("custom_components/spaclient/" + name, (2026, 1, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, path.read_bytes())
    return out


if __name__ == "__main__":
    print(build())
