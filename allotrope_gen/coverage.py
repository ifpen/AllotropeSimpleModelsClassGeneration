"""Compare the members a spec models with those of its official ASM schema.

A spec is a simplified projection of the official REC JSON Schema named by its
``$asm.manifest``: values are flattened (``tStringValue`` becomes a string,
quantity values become commons ``*QuantityValue`` classes), but every member the
official schema declares must have a field, otherwise data written by ASM
producers is silently dropped when it is read into the generated models.

Members are compared as *paths* of property names from the document root, for
example ``("gas chromatography aggregate document", "gas chromatography
document", "measurement aggregate document", "measurement document",
"measurement identifier")``. Arrays are transparent and ``allOf``/``anyOf``/
``oneOf`` branches are merged, so the comparison only depends on names, not on
how the spec composes its components.

The same paths tell which schemas model the same official definition: the
members below a path form the *definition* at that path.  A definition that
several techniques share (``data system document`` comes from the ASM
hierarchy schema; ``peak`` from the chromatography schemas) must be modeled
by one commons schema, and a schema must not stand for two definitions
(:func:`definitions_by_schema`).

The official schemas are read from the separate ASM checkout
(:mod:`allotrope_gen.asm`); they are never copied into this repository.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote

from .schema import load_yaml, root_schema

#: ``$asm.pattern`` values of members that hold a single datum.  Their inner
#: structure (``value``/``unit``/``@type`` of a value, ``cube-structure`` of a
#: datacube) is modeled by commons classes, so paths stop there.
LEAF_PATTERNS: frozenset[str] = frozenset(
    {"value datum", "quantity datum", "class datum", "category datum", "any datum", "datacube"}
)

_MANIFEST_BASE = "http://purl.allotrope.org/manifests/"
_SCHEMA_BASE = "http://purl.allotrope.org/json-schemas/"
_COMPOSITIONS = ("allOf", "anyOf", "oneOf", "items", "prefixItems", "if", "then", "else")

PropertyPath = tuple[str, ...]

#: A named schema: ``(file name, schema name)``, e.g. ``("core.yaml", "DeviceDocument")``.
SchemaRef = tuple[str, str]

#: The members below an official member, as paths relative to it.
Definition = frozenset[PropertyPath]


def spec_manifest(spec_path: Path) -> str:
    """Return the ``$asm.manifest`` default of the spec's root schema."""
    root = root_schema(load_yaml(spec_path)["components"]["schemas"])[1]
    return root["properties"]["$asm.manifest"]["default"]


def official_schema_path(manifest: str, repository: Path) -> Path:
    """Return the embedded JSON Schema of *manifest* in the ASM checkout.

    The manifest file lists the technique schema
    (``.../gas-chromatography.tabular.schema``); its ``.embed.schema.json``
    sibling inlines every referenced core, cube and unit schema under
    ``$defs``, so it can be walked without network access.
    """
    if not manifest.startswith(_MANIFEST_BASE):
        raise ValueError(f"Not an ASM manifest IRI: {manifest}")
    manifest_file = repository / "manifests" / f"{manifest.removeprefix(_MANIFEST_BASE)}.json"
    schema_iri = json.loads(manifest_file.read_text(encoding="utf-8"))["json-schemas"][0]
    relative = schema_iri.removeprefix(_SCHEMA_BASE).removesuffix(".schema")
    return repository / "json-schemas" / f"{relative}.embed.schema.json"


def official_property_paths(schema: dict) -> set[PropertyPath]:
    """Return every member path declared by an embedded official schema.

    ``$ref`` targets are resolved in the schema itself or in its ``$defs``
    (keyed by ``$id``); a reference already being expanded on the current path
    is not followed again, which stops recursive structures.
    """
    store = {key: value for key, value in schema.get("$defs", {}).items()}
    store[schema["$id"]] = schema
    paths: set[PropertyPath] = set()

    def resolve(ref: str, base: str) -> tuple[dict, str]:
        uri, _, fragment = ref.partition("#")
        uri = uri or base
        node = store[uri]
        for part in unquote(fragment).strip("/").split("/"):
            if part:
                node = node[part.replace("~1", "/").replace("~0", "~")]
        return node, uri

    def walk(node: object, path: PropertyPath, base: str, expanding: frozenset) -> None:
        if isinstance(node, list):
            for child in node:
                walk(child, path, base, expanding)
            return
        if not isinstance(node, dict):
            return
        ref = node.get("$ref")
        if isinstance(ref, str):
            uri, _, fragment = ref.partition("#")
            key = (uri or base, fragment)
            if key not in expanding:
                target, target_base = resolve(ref, base)
                walk(target, path, target_base, expanding | {key})
        for name, child in node.get("properties", {}).items():
            child_path = (*path, name)
            paths.add(child_path)
            if not _is_leaf(child):
                walk(child, child_path, base, expanding)
        for keyword in _COMPOSITIONS:
            if keyword in node:
                walk(node[keyword], path, base, expanding)

    walk(schema, (), schema["$id"], frozenset())
    return paths


def spec_property_paths(spec_path: Path) -> set[PropertyPath]:
    """Return every member path reachable from the spec's root schema.

    References into the commons files (``./core.yaml#/...``) are followed
    relative to the spec's directory, so commons members count as modeled.
    """
    directory = spec_path.parent
    documents: dict[str, dict] = {}
    paths: set[PropertyPath] = set()

    def document(name: str) -> dict:
        if name not in documents:
            documents[name] = load_yaml(directory / name)
        return documents[name]

    def walk(node: object, path: PropertyPath, current: str, expanding: frozenset) -> None:
        if isinstance(node, list):
            for child in node:
                walk(child, path, current, expanding)
            return
        if not isinstance(node, dict):
            return
        ref = node.get("$ref")
        if isinstance(ref, str):
            file_part, _, fragment = ref.partition("#")
            name = file_part.removeprefix("./") if file_part else current
            if (name, fragment) not in expanding:
                target: object = document(name)
                for part in fragment.strip("/").split("/"):
                    target = target[part]  # type: ignore[index]
                walk(target, path, name, expanding | {(name, fragment)})
        for prop, child in node.get("properties", {}).items():
            child_path = (*path, prop)
            paths.add(child_path)
            walk(child, child_path, current, expanding)
        for keyword in ("allOf", "anyOf", "oneOf", "items"):
            if keyword in node:
                walk(node[keyword], path, current, expanding)

    root = root_schema(load_yaml(spec_path)["components"]["schemas"])[1]
    walk(root, (), spec_path.name, frozenset())
    return paths


def spec_schema_usages(spec_path: Path) -> dict[SchemaRef, set[PropertyPath]]:
    """Return the member paths at which each named object schema is used.

    A schema is *used* at a path when it is the member's value there, through
    ``$ref`` and array ``items`` (``processed data document`` items).  Schemas
    reached through ``allOf``/``anyOf``/``oneOf`` are building blocks of the
    member's value, not its value, and are not recorded.  Only schemas with
    ``properties`` are recorded: the others are datum values or aliases.
    """
    directory = spec_path.parent
    documents: dict[str, dict] = {}
    usages: dict[SchemaRef, set[PropertyPath]] = defaultdict(set)

    def document(name: str) -> dict:
        if name not in documents:
            documents[name] = load_yaml(directory / name)
        return documents[name]

    def walk(node: object, path: PropertyPath, current: str, expanding: frozenset,
             is_value: bool) -> None:
        if isinstance(node, list):
            for child in node:
                walk(child, path, current, expanding, is_value)
            return
        if not isinstance(node, dict):
            return
        ref = node.get("$ref")
        if isinstance(ref, str):
            file_part, _, fragment = ref.partition("#")
            name = file_part.removeprefix("./") if file_part else current
            if (name, fragment) not in expanding:
                target: object = document(name)
                for part in fragment.strip("/").split("/"):
                    target = target[part]  # type: ignore[index]
                has_properties = isinstance(target, dict) and "properties" in target
                if is_value and has_properties and path:
                    usages[(name, fragment.rsplit("/", 1)[-1])].add(path)
                walk(target, path, name, expanding | {(name, fragment)},
                     is_value and not has_properties)
        for prop, child in node.get("properties", {}).items():
            walk(child, (*path, prop), current, expanding, True)
        if "items" in node:
            walk(node["items"], path, current, expanding, is_value)
        for keyword in ("allOf", "anyOf", "oneOf"):
            if keyword in node:
                walk(node[keyword], path, current, expanding, False)

    root = root_schema(load_yaml(spec_path)["components"]["schemas"])[1]
    walk(root, (), spec_path.name, frozenset(), False)
    return dict(usages)


def definitions_by_schema(
    official: set[PropertyPath], usages: dict[SchemaRef, set[PropertyPath]]
) -> dict[SchemaRef, set[Definition]]:
    """Return the official definitions each schema models at its usage paths.

    The definition at a path is the set of official member paths below it,
    relative to it.  Datum members have none and are skipped, as are usage
    paths the official schema does not declare.

    Only member *names* are compared: two definitions with the same members
    but different units or enums for a datum count as one.  Before sharing a
    schema that :func:`definitions_by_schema` reports as duplicated, check
    that the datum constraints of the official definitions agree too.
    """
    below: dict[PropertyPath, set[PropertyPath]] = defaultdict(set)
    for path in official:
        for n in range(1, len(path)):
            below[path[:n]].add(path[n:])
    return {
        schema: {frozenset(below[path]) for path in paths if below.get(path)}
        for schema, paths in usages.items()
    }


def missing_paths(official: set[PropertyPath], modeled: set[PropertyPath]) -> set[PropertyPath]:
    """Return the outermost official paths that the spec does not model.

    Members below a missing member are not repeated: adding the parent is what
    is needed.  ``$asm.manifest`` is the manifest IRI string in the models, so
    the members of the manifest document itself are ignored.
    """
    missing = {path for path in official - modeled if path[0] != "$asm.manifest"}
    return {path for path in missing if not any(path[:n] in missing for n in range(1, len(path)))}


def _is_leaf(node: object) -> bool:
    """Return whether a member schema holds a single datum (see LEAF_PATTERNS)."""
    if not isinstance(node, dict):
        return False
    if node.get("$asm.pattern") in LEAF_PATTERNS:
        return True
    return any(
        isinstance(branch, dict) and branch.get("$asm.pattern") in LEAF_PATTERNS
        for branch in node.get("allOf", [])
    )
