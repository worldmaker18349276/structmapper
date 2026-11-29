#!/usr/bin/env python3
"""Bundle schemas listed by a schema-generator manifest into one directory."""
import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List, Sequence, Set, Tuple, Union, cast
from urllib.parse import unquote, urlsplit

from structmapper.dataclassmapper import JSON, find_external_refs, replace_external_refs


def _read_json(path: Path) -> JSON:
    if not path.is_file():
        raise FileNotFoundError(f"Schema file not found: {path}")
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc


def _resolve_ref(ref_path: str, base_dir: Path) -> Path:
    parsed = urlsplit(ref_path)
    if parsed.scheme == "file":
        path = Path(unquote(parsed.path))
    elif parsed.scheme:
        raise ValueError(f"Cannot aggregate non-file external $ref: {ref_path}")
    else:
        path = Path(unquote(ref_path))
        if not path.is_absolute():
            path = base_dir / path
    return path.resolve()


def _ref_path(ref: str) -> str:
    return ref.rsplit("#", 1)[0]


def _allocate_filename(source: Path, used: Dict[str, Path]) -> str:
    name = source.name
    if name != "manifest.json" and name not in used:
        used[name] = source
        return name

    stem, suffix = source.stem, source.suffix
    index = 2
    while True:
        candidate = f"{stem}_{index}{suffix}"
        if candidate != "manifest.json" and candidate not in used:
            used[candidate] = source
            return candidate
        index += 1


def _allocate_type_name(filename: str, types: Dict[str, str]) -> str:
    suffix = ".schema.json"
    base = filename[:-len(suffix)] if filename.endswith(suffix) else Path(filename).stem
    name = base
    index = 2
    while name in types and types[name] != filename:
        name = f"{base}_{index}"
        index += 1
    return name


def aggregate(
    manifest_paths: Union[Path, Sequence[Path]],
    output_dir: Path,
) -> Dict[str, object]:
    if isinstance(manifest_paths, Path):
        manifest_paths = [manifest_paths]
    manifest_paths = [Path(path).resolve() for path in manifest_paths]
    if not manifest_paths:
        raise ValueError("At least one input manifest is required")

    type_sources: Dict[str, Path] = {}
    external_refs: List[Tuple[str, Path]] = []
    manifest_dirs: Set[Path] = set()
    seen_manifests: Set[Path] = set()
    for manifest_path in manifest_paths:
        if manifest_path in seen_manifests:
            continue
        seen_manifests.add(manifest_path)
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Manifest not found: {manifest_path}")
        manifest = _read_json(manifest_path)
        if not isinstance(manifest, dict):
            raise ValueError(f"Invalid manifest {manifest_path}: expected a JSON object")

        manifest_dir = manifest_path.parent
        manifest_dirs.add(manifest_dir)
        types = manifest.get("types")
        if not isinstance(types, dict) or any(not isinstance(filename, str) for filename in types.values()):
            raise ValueError(f"Invalid manifest {manifest_path}: 'types' must map strings to filenames")
        for type_name, filename in types.items():
            source = (manifest_dir / cast(str, filename)).resolve()
            previous = type_sources.get(type_name)
            if previous is not None and previous != source:
                raise ValueError(
                    f"Conflicting schema entries for type {type_name!r}: {previous} and {source}"
                )
            type_sources[type_name] = source

        refs = manifest.get("refs", [])
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            raise ValueError(f"Invalid manifest {manifest_path}: 'refs' must be a list of strings")
        external_refs.extend((cast(str, ref), manifest_dir) for ref in refs)

    output_dir = output_dir.resolve()
    if output_dir in manifest_dirs:
        raise ValueError("Output directory must differ from every input manifest directory")
    source_to_filename: Dict[Path, str] = {}
    used_filenames: Dict[str, Path] = {"manifest.json": output_dir / "manifest.json"}
    schemas: Dict[Path, JSON] = {}
    dependencies: Dict[Path, Dict[str, Path]] = {}
    external_sources: List[Path] = []
    external_source_set: Set[Path] = set()
    queue: List[Path] = []

    def enqueue(source: Path, is_external: bool) -> None:
        source = source.resolve()
        if source not in source_to_filename:
            source_to_filename[source] = _allocate_filename(source, used_filenames)
            queue.append(source)
        if is_external and source not in external_source_set and source not in type_sources.values():
            external_source_set.add(source)
            external_sources.append(source)

    for source in type_sources.values():
        enqueue(source, False)
    for ref, manifest_dir in external_refs:
        ref_path = _ref_path(ref)
        if ref_path:
            enqueue(_resolve_ref(ref_path, manifest_dir), True)

    index = 0
    while index < len(queue):
        source = queue[index]
        index += 1
        schema = _read_json(source)
        schemas[source] = schema
        source_dependencies: Dict[str, Path] = {}
        for ref in find_external_refs(schema):
            ref_path = _ref_path(ref)
            if not ref_path:
                continue
            target = _resolve_ref(ref_path, source.parent)
            source_dependencies[ref_path] = target
            if target not in source_to_filename:
                enqueue(target, True)
        dependencies[source] = source_dependencies

    for source, schema in schemas.items():
        replacement_map = {
            ref_path: source_to_filename[target]
            for ref_path, target in dependencies[source].items()
        }
        replace_external_refs(schema, replacement_map)

    output_dir.mkdir(parents=True, exist_ok=True)
    for source, schema in schemas.items():
        (output_dir / source_to_filename[source]).write_text(
            json.dumps(schema, indent=2, sort_keys=False) + "\n"
        )

    aggregate_types = {
        type_name: source_to_filename[source]
        for type_name, source in type_sources.items()
    }
    for source in external_sources:
        filename = source_to_filename[source]
        aggregate_types[_allocate_type_name(filename, aggregate_types)] = filename

    aggregate_manifest: Dict[str, object] = {"types": aggregate_types, "refs": []}
    (output_dir / "manifest.json").write_text(
        json.dumps(aggregate_manifest, indent=2, sort_keys=False) + "\n"
    )
    return aggregate_manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest",
        required=True,
        action="append",
        type=Path,
        metavar="MANIFEST",
        help="Input manifest.json (repeat for multiple packages)",
    )
    parser.add_argument("--output", required=True, type=Path, help="Output directory")
    args = parser.parse_args()

    try:
        aggregate(args.manifest, args.output)
    except Exception as exc:
        print(f"schema_aggregate: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
