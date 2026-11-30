"""Every member of the official ASM schema of a spec must be modeled.

The official REC examples only use part of each schema, so a round trip of the
examples (``verify_deserialization.py``) cannot notice a member that the spec
forgot: GC ``2026.09.0-beta3`` had no ``measurement identifier``, sample
``description`` or ``asymmetry factor measured at 5 % height`` (issue #21).
These tests compare member names with the official schema named by each
spec's ``$asm.manifest`` instead, read from the separate ASM checkout.

The helpers of :mod:`allotrope_gen.coverage` are tested first on small
synthetic schemas, so they run without the checkout.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from allotrope_gen import coverage
from allotrope_gen.asm import require_asm_repository
from allotrope_gen.config import SPECS

from verify_deserialization import KNOWN_EXAMPLE_DEVIATIONS


# ---------------------------------------------------------------------------
# Helpers on synthetic schemas
# ---------------------------------------------------------------------------

_CORE = "http://example.org/core.schema"


def _official(properties: dict) -> dict:
    """Wrap *properties* in an embedded schema with one ``$defs`` document."""
    return {
        "$id": "http://example.org/technique.embed.schema",
        "properties": properties,
        "$defs": {
            _CORE: {
                "$id": _CORE,
                "$defs": {
                    "tStringValue": {
                        "oneOf": [{"type": "string"}, {"properties": {"value": {}, "@type": {}}}]
                    },
                    "document": {
                        "properties": {
                            "identifier": {
                                "$asm.pattern": "value datum",
                                "$ref": f"{_CORE}#/$defs/tStringValue",
                            },
                            "child document": {"$ref": "#/$defs/document"},
                        }
                    },
                },
            }
        },
    }


def test_official_paths_follow_refs_arrays_and_compositions() -> None:
    """``$ref`` (absolute and document-relative), items and allOf are transparent."""
    schema = _official(
        {
            "aggregate document": {
                "allOf": [
                    {"$ref": f"{_CORE}#/$defs/document"},
                    {
                        "properties": {
                            "item document": {
                                "type": "array",
                                "items": {"properties": {"µm value": {"$asm.pattern": "quantity datum"}}},
                            }
                        }
                    },
                ]
            }
        }
    )

    paths = coverage.official_property_paths(schema)

    assert ("aggregate document", "identifier") in paths
    assert ("aggregate document", "item document", "µm value") in paths
    # A reference being expanded is not followed again: recursion stops at the
    # member, whose definition is the one already compared.
    assert ("aggregate document", "child document") in paths
    assert ("aggregate document", "child document", "identifier") not in paths


def test_official_paths_stop_at_datum_members() -> None:
    """The inner ``value``/``@type`` of a value datum are modeled by commons."""
    schema = _official(
        {"identifier": {"$asm.pattern": "value datum", "$ref": f"{_CORE}#/$defs/tStringValue"}}
    )

    assert coverage.official_property_paths(schema) == {("identifier",)}


def test_official_paths_decode_percent_encoded_refs() -> None:
    """Unit schemas are referenced as ``#/$defs/%CE%BCm``."""
    schema = _official({"length": {"$ref": f"{_CORE}#/$defs/%CE%BCm"}})
    schema["$defs"][_CORE]["$defs"]["μm"] = {"properties": {"unit": {}}}

    assert ("length", "unit") in coverage.official_property_paths(schema)


def test_spec_paths_follow_commons_refs(tmp_path: Path) -> None:
    """References into commons files count as modeled members."""
    (tmp_path / "core.yaml").write_text(
        "components:\n"
        "  schemas:\n"
        "    Shared:\n"
        "      properties:\n"
        "        identifier: {type: string}\n",
        encoding="utf-8",
    )
    spec = tmp_path / "technique.yaml"
    spec.write_text(
        "components:\n"
        "  schemas:\n"
        "    root:\n"
        "      properties:\n"
        "        $asm.manifest: {type: string, default: http://purl.allotrope.org/manifests/t/REC/2026/09/t.manifest}\n"
        "        aggregate document: {$ref: '#/components/schemas/aggregate'}\n"
        "    aggregate:\n"
        "      properties:\n"
        "        shared document:\n"
        "          type: array\n"
        "          items: {$ref: ./core.yaml#/components/schemas/Shared}\n",
        encoding="utf-8",
    )

    assert coverage.spec_property_paths(spec) == {
        ("$asm.manifest",),
        ("aggregate document",),
        ("aggregate document", "shared document"),
        ("aggregate document", "shared document", "identifier"),
    }
    assert coverage.spec_manifest(spec).endswith("/t.manifest")


def test_missing_paths_report_outermost_member_only() -> None:
    """A missing document is reported once, not once per descendant."""
    official = {("a",), ("a", "b"), ("a", "b", "c"), ("d",), ("$asm.manifest",), ("$asm.manifest", "@id")}
    modeled = {("a",), ("$asm.manifest",)}

    assert coverage.missing_paths(official, modeled) == {("a", "b"), ("d",)}


def test_official_schema_path_follows_manifest(tmp_path: Path) -> None:
    """The manifest file names the technique schema; its embed sibling is used."""
    manifest = tmp_path / "manifests/t/REC/2026/09/t.manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps({"json-schemas": ["http://purl.allotrope.org/json-schemas/adm/t/REC/2026/09/t.tabular.schema"]}),
        encoding="utf-8",
    )

    path = coverage.official_schema_path(
        "http://purl.allotrope.org/manifests/t/REC/2026/09/t.manifest", tmp_path
    )

    assert path == tmp_path / "json-schemas/adm/t/REC/2026/09/t.tabular.embed.schema.json"
    with pytest.raises(ValueError):
        coverage.official_schema_path("http://example.org/other", tmp_path)


def test_schema_usages_record_member_values_only(tmp_path: Path) -> None:
    """Array items and ``$ref`` chains are values; ``allOf`` parts are not."""
    (tmp_path / "core.yaml").write_text(
        "components:\n"
        "  schemas:\n"
        "    Shared:\n"
        "      properties:\n"
        "        identifier: {type: string}\n"
        "    Base:\n"
        "      properties:\n"
        "        value: {type: number}\n"
        "    Seconds:\n"
        "      allOf: [{$ref: '#/components/schemas/Base'}]\n",
        encoding="utf-8",
    )
    spec = tmp_path / "technique.yaml"
    spec.write_text(
        "components:\n"
        "  schemas:\n"
        "    root:\n"
        "      properties:\n"
        "        $asm.manifest: {type: string, default: http://purl.allotrope.org/manifests/t.manifest}\n"
        "        aggregate document: {$ref: '#/components/schemas/aggregate'}\n"
        "    aggregate:\n"
        "      properties:\n"
        "        shared document:\n"
        "          type: array\n"
        "          items: {$ref: ./core.yaml#/components/schemas/Shared}\n"
        "        duration: {$ref: ./core.yaml#/components/schemas/Seconds}\n",
        encoding="utf-8",
    )

    assert coverage.spec_schema_usages(spec) == {
        ("technique.yaml", "aggregate"): {("aggregate document",)},
        ("core.yaml", "Shared"): {("aggregate document", "shared document")},
    }


def test_definitions_by_schema_are_the_member_sets_below_usages() -> None:
    """Two usages with the same members below are one definition; datums have none."""
    official = {
        ("a",), ("a", "x"), ("a", "x", "id"),
        ("b",), ("b", "x"), ("b", "x", "id"),
        ("a", "time"),
    }
    usages = {
        ("core.yaml", "X"): {("a", "x"), ("b", "x")},
        ("t.yaml", "A"): {("a",)},
        ("common.yaml", "Value"): {("a", "time")},
    }

    assert coverage.definitions_by_schema(official, usages) == {
        ("core.yaml", "X"): {frozenset({("id",)})},
        ("t.yaml", "A"): {frozenset({("x",), ("x", "id"), ("time",)})},
        ("common.yaml", "Value"): set(),
    }


# ---------------------------------------------------------------------------
# Specs against the official schemas (ASM checkout required)
# ---------------------------------------------------------------------------


def _official_paths(spec: str) -> set[coverage.PropertyPath]:
    """Return the member paths of the official schema targeted by *spec*."""
    repository = require_asm_repository()
    schema_path = coverage.official_schema_path(coverage.spec_manifest(SPECS[spec]), repository)
    assert schema_path.is_file(), f"Official schema of {spec} not found at {schema_path}"
    return coverage.official_property_paths(json.loads(schema_path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("spec", sorted(SPECS))
def test_spec_models_every_official_member(spec: str) -> None:
    """A member missing from the spec is dropped when ASM files are read."""
    missing = coverage.missing_paths(_official_paths(spec), coverage.spec_property_paths(SPECS[spec]))

    assert not missing, f"{spec}.yaml does not model:\n" + "\n".join(
        "  " + " > ".join(path) for path in sorted(missing)
    )


@pytest.mark.parametrize("spec", sorted(KNOWN_EXAMPLE_DEVIATIONS))
def test_known_example_deviations_are_not_declared_by_the_schema(spec: str) -> None:
    """Only undeclared example members may be removed before the round trip.

    A declared member listed there hides a missing field from
    ``verify_deserialization.py``: the GC sample ``description`` was listed
    as undeclared although the core hierarchy declares it (issue #21).
    """
    official = _official_paths(spec)
    declared = [
        (parent, member)
        for parent, member, _ in KNOWN_EXAMPLE_DEVIATIONS[spec]
        if any(path[-2:] == (parent, member) for path in official)
    ]

    assert not declared, f"declared by the official {spec} schema: {declared}"


def _definitions_of_every_spec() -> dict[coverage.SchemaRef, set[coverage.Definition]]:
    """Return the official definitions each schema models, over every spec."""
    definitions: dict[coverage.SchemaRef, set[coverage.Definition]] = {}
    for spec in sorted(SPECS):
        usages = coverage.spec_schema_usages(SPECS[spec])
        for schema, found in coverage.definitions_by_schema(_official_paths(spec), usages).items():
            definitions.setdefault(schema, set()).update(found)
    return definitions


def _describe(definition: coverage.Definition) -> str:
    return ", ".join(sorted(path[0] for path in definition if len(path) == 1))


def test_each_official_definition_is_modeled_once() -> None:
    """A definition that several schemas model must be one commons schema.

    The official GC, LC and DSC schemas take ``data system document``,
    ``device document``, ``peak`` … from shared ASM schemas; each spec
    had its own copy, so every package published its own class for the same
    data.  Move the schema to ``core.yaml`` (every technique) or
    ``chromatography.yaml`` (GC and LC) and reference it from each spec.
    Definitions are compared by member names only: check that the units and
    enums of their datums agree before sharing (see
    :func:`allotrope_gen.coverage.definitions_by_schema`).
    """
    schemas_by_definition: dict[coverage.Definition, set[coverage.SchemaRef]] = {}
    for schema, definitions in _definitions_of_every_spec().items():
        for definition in definitions:
            schemas_by_definition.setdefault(definition, set()).add(schema)
    duplicated = [
        f"  {sorted(schemas)} model the same members: {_describe(definition)}"
        for definition, schemas in schemas_by_definition.items()
        if len(schemas) > 1
    ]

    assert not duplicated, "one official definition, several schemas:\n" + "\n".join(sorted(duplicated))


def test_each_schema_models_one_official_definition() -> None:
    """A schema used for two official definitions accepts members one of them lacks.

    GC used its measurement-level processed data document (with ``peak list``)
    where the official schema has the core one; use the schema of each
    definition instead.
    """
    mixed = [
        f"  {schema}: {len(definitions)} definitions"
        for schema, definitions in _definitions_of_every_spec().items()
        if len(definitions) > 1
    ]

    assert not mixed, "schemas modeling several official definitions:\n" + "\n".join(sorted(mixed))
