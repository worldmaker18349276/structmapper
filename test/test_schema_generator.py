import importlib.util
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


_GENERATOR_PATH = Path(__file__).parents[1] / "cmake" / "schema_generator.py"
_SPEC = importlib.util.spec_from_file_location("schema_generator", _GENERATOR_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_GENERATOR = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_GENERATOR)

_AGGREGATOR_PATH = Path(__file__).parents[1] / "cmake" / "schema_aggregate.py"
_AGGREGATOR_SPEC = importlib.util.spec_from_file_location("schema_aggregate", _AGGREGATOR_PATH)
assert _AGGREGATOR_SPEC is not None and _AGGREGATOR_SPEC.loader is not None
_AGGREGATOR = importlib.util.module_from_spec(_AGGREGATOR_SPEC)
_AGGREGATOR_SPEC.loader.exec_module(_AGGREGATOR)


class TestSchemaTools(unittest.TestCase):
    def test_ignores_refs_in_data_keywords(self):
        schema = {
            "properties": {
                "external": {"$ref": "external.schema.json"},
                "duplicate": {"$ref": "external.schema.json"},
                "value": {
                    "default": {"$ref": "default-data"},
                    "const": {"nested": {"$ref": "const-data"}},
                    "examples": [{"$ref": "example-data"}],
                    "enum": [{"$ref": "enum-data"}],
                },
            },
            "$defs": {
                "nested": {
                    "allOf": [{"$ref": "nested.schema.json"}],
                },
            },
        }

        refs = _GENERATOR.find_external_refs(schema)
        self.assertEqual(set(refs), {"external.schema.json", "nested.schema.json"})
        self.assertEqual(len(refs), 2)

    def test_aggregate_copies_and_rewrites_transitive_refs(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source"
            output = root / "aggregate"
            (source / "external").mkdir(parents=True)
            (source / "shared").mkdir()

            (source / "root.schema.json").write_text(json.dumps({
                "properties": {
                    "external": {"$ref": "external/one.schema.json#/definitions/Thing"},
                    "data": {"default": {"$ref": "not-a-reference.schema.json"}},
                }
            }))
            (source / "external" / "one.schema.json").write_text(json.dumps({
                "properties": {
                    "nested": {"$ref": "../shared/two.schema.json#/$defs/Child"},
                }
            }))
            (source / "shared" / "two.schema.json").write_text(json.dumps({"type": "string"}))
            (source / "manifest.json").write_text(json.dumps({
                "types": {"example:Root": "root.schema.json"},
                "refs": [str(source / "external" / "one.schema.json")],
            }))

            manifest = _AGGREGATOR.aggregate(source / "manifest.json", output)

            self.assertEqual(
                manifest["types"],
                {
                    "example:Root": "root.schema.json",
                    "one": "one.schema.json",
                    "two": "two.schema.json",
                },
            )
            self.assertEqual(manifest["refs"], [])
            self.assertEqual(
                json.loads((output / "root.schema.json").read_text())["properties"]["external"]["$ref"],
                "one.schema.json#/definitions/Thing",
            )
            self.assertEqual(
                json.loads((output / "one.schema.json").read_text())["properties"]["nested"]["$ref"],
                "two.schema.json#/$defs/Child",
            )
            self.assertEqual(
                json.loads((output / "root.schema.json").read_text())["properties"]["data"]["default"]["$ref"],
                "not-a-reference.schema.json",
            )

    def test_aggregate_merges_multiple_manifests(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / "first"
            second = root / "second"
            output = root / "aggregate"
            first.mkdir()
            second.mkdir()

            first_schema = first / "root.schema.json"
            first_schema.write_text(json.dumps({"type": "string"}))
            (first / "manifest.json").write_text(json.dumps({
                "types": {"example:First": first_schema.name},
            }))
            second_schema = second / "root.schema.json"
            second_schema.write_text(json.dumps({
                "$ref": f"{first_schema}#/properties/value",
            }))
            (second / "manifest.json").write_text(json.dumps({
                "types": {"example:Second": second_schema.name},
            }))

            manifest = _AGGREGATOR.aggregate(
                [first / "manifest.json", second / "manifest.json"],
                output,
            )

            self.assertEqual(
                manifest["types"],
                {
                    "example:First": "root.schema.json",
                    "example:Second": "root.schema_2.json",
                },
            )

            second_aggregate = json.loads((output / "root.schema_2.json").read_text())
            self.assertEqual(second_aggregate["$ref"], "root.schema.json#/properties/value")


if __name__ == "__main__":
    unittest.main()
