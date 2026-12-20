from __future__ import annotations

import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from tecan_common import native_acceleration
from tecan_reader import project_model
from tecan_reader.project_model import (
    CANONICAL_PROJECT_MODEL_SCHEMA_VERSION,
    CanonicalProjectModel,
    SourceProvenance,
    build_completeness_metadata,
    normalize_record,
)


class ProjectModelTests(unittest.TestCase):
    def test_completeness_count_keys_use_native_sort_for_unicode(self) -> None:
        if not native_acceleration.available() or not all(
            hasattr(native_acceleration._native, name)
            for name in ("sort_string_keys", "sorted_unique_strings")
        ):
            self.skipTest("optional Rust mapping sorter is not built")
        arguments = {
            "script_limit": None,
            "object_limit": None,
            "eligible_member_counts": {"scripts": 4, "objects": 3},
            "summarized_counts": {"scripts": 4, "objects": 3},
            "oversized_members": ("zeta", "alpha", "zeta"),
        }
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            project_model, "_native_sort_string_keys", return_value=None
        ), patch.object(
            project_model, "_native_sorted_unique_strings", return_value=None
        ):
            expected = build_completeness_metadata(**arguments)
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "sort_string_keys",
            wraps=native_acceleration._native.sort_string_keys,
        ) as rust_call, patch.object(
            native_acceleration._native,
            "sorted_unique_strings",
            wraps=native_acceleration._native.sorted_unique_strings,
        ) as unique_rust_call:
            actual = build_completeness_metadata(**arguments)
            self.assertEqual(rust_call.call_count, 2)
            unique_rust_call.assert_called_once_with(
                [list(arguments["oversized_members"])]
            )
        self.assertEqual(actual, expected)
        self.assertEqual(actual["oversized_members"], ["alpha", "zeta"])
        self.assertEqual(
            list(actual["eligible_member_counts"]), ["objects", "scripts"]
        )

        unicode_arguments = {
            **arguments,
            "eligible_member_counts": {"é": 1, "a": 2},
            "summarized_counts": {"é": 1, "a": 2},
            "oversized_members": ("é", "a", "é"),
        }
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
            native_sorted = native_acceleration.sort_string_keys(
                unicode_arguments["eligible_member_counts"]
            )
            self.assertIsNotNone(native_sorted)
            self.assertEqual(list(native_sorted), ["a", "é"])
            self.assertEqual(
                native_acceleration.sorted_unique_strings([["é", "a", "é"]]),
                ["a", "é"],
            )
            unicode_result = build_completeness_metadata(**unicode_arguments)
            self.assertEqual(
                unicode_result["eligible_member_counts"], {"a": 2, "é": 1}
            )
            self.assertEqual(unicode_result["oversized_members"], ["a", "é"])

    def test_required_unique_string_sort_retains_unsupported_fallbacks(self) -> None:
        if not native_acceleration.available() or not hasattr(
            native_acceleration._native, "sorted_unique_strings"
        ):
            self.skipTest("optional Rust unique-string sorter is not built")
        values = ["zeta", "alpha", "zeta"]
        expected = sorted(set(values))
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "sorted_unique_strings",
            wraps=native_acceleration._native.sorted_unique_strings,
        ) as rust_call:
            actual = project_model._sorted_unique_strings(values)
            rust_call.assert_called_once_with([values])
        self.assertEqual(actual, expected)

        surrogate_values = ["\ud800", "a", "a"]
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "sorted_unique_strings",
            wraps=native_acceleration._native.sorted_unique_strings,
        ) as rust_call:
            surrogate_actual = project_model._sorted_unique_strings(
                surrogate_values
            )
            rust_call.assert_called_once_with([surrogate_values])
        self.assertEqual(surrogate_actual, sorted(set(surrogate_values)))

        with patch.object(native_acceleration, "_native", None):
            self.assertEqual(project_model._sorted_unique_strings(values), expected)

    def test_native_string_key_sort_matches_python_unicode_order(self) -> None:
        if not native_acceleration.available() or not hasattr(
            native_acceleration._native, "sort_string_keys"
        ):
            self.skipTest("optional Rust mapping sorter is not built")
        marker = object()
        mapping = {
            "𝄞": marker,
            "é": "accented",
            "a": "ascii",
            "Ω": "greek",
            "e\u0301": "combining",
            "😀": "emoji",
            "Å": "ring",
            "ß": "sharp-s",
        }
        expected = dict(sorted(mapping.items()))
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
            actual = native_acceleration.sort_string_keys(mapping)
        self.assertIsNotNone(actual)
        self.assertEqual(list(actual), list(expected))
        self.assertEqual(actual, expected)
        self.assertIs(actual["𝄞"], marker)
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "sort_string_keys",
            wraps=native_acceleration._native.sort_string_keys,
        ) as rust_call:
            required_actual = project_model._sorted_string_mapping(mapping)
            rust_call.assert_called_once_with(mapping)
        self.assertEqual(list(required_actual), list(expected))
        self.assertIs(required_actual["𝄞"], marker)
        with patch.object(native_acceleration, "_native", None):
            self.assertEqual(project_model._sorted_string_mapping(mapping), expected)

        surrogate_mapping = {chr(0xD800): "surrogate", "a": "ascii"}
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
            self.assertIsNone(native_acceleration.sort_string_keys(surrogate_mapping))
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "sort_string_keys",
            wraps=native_acceleration._native.sort_string_keys,
        ) as rust_call:
            surrogate_actual = project_model._sorted_string_mapping(
                surrogate_mapping
            )
            rust_call.assert_called_once_with(surrogate_mapping)
        self.assertEqual(surrogate_actual, dict(sorted(surrogate_mapping.items())))

    def test_inspection_counter_aggregation_uses_native_stable_order(self) -> None:
        if not native_acceleration.available() or not hasattr(
            native_acceleration._native, "most_common_string_counts"
        ):
            self.skipTest("optional Rust counter ordering is not built")
        commands = {f"Command{index:02d}": 1 for index in range(42)}
        scripts = [
            {
                "object_name": "First",
                "family_counts": {"Zeta": 2, "Alpha": 2, "Beta": 1},
                "command_counts": commands,
                "warnings": ["WarnA", "WarnB", "WarnA"],
            },
            {
                "object_name": "Second",
                "family_counts": {"Beta": 1},
                "command_counts": {"Command00": 1},
                "warnings": ["WarnB"],
            },
        ]
        model = CanonicalProjectModel(
            source_archive="input.zeia",
            adapter_id="test",
            detection={"status": "supported"},
            scripts=scripts,
            objects=[],
            worklists=[],
            errors=[],
            source_metadata={},
        )
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            project_model, "_native_most_common_string_counts", return_value=None
        ):
            expected = model.inspection_report()
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "most_common_string_counts",
            wraps=native_acceleration._native.most_common_string_counts,
        ) as rust_call:
            actual = model.inspection_report()
            self.assertEqual(rust_call.call_count, 3)
        self.assertEqual(actual, expected)
        self.assertEqual(
            list(actual["family_counts"].items()),
            [("Zeta", 2), ("Alpha", 2), ("Beta", 2)],
        )
        self.assertEqual(
            list(actual["command_counts"]),
            [f"Command{index:02d}" for index in range(40)],
        )
        self.assertEqual(list(actual["warning_counts"].items()), [("WarnA", 2), ("WarnB", 2)])

        unicode_counts = Counter({"é": 2, "a": 1})
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
            native_unicode_counts = native_acceleration.most_common_string_counts(
                dict(unicode_counts)
            )
            self.assertIsNotNone(native_unicode_counts)
            self.assertEqual(
                list(native_unicode_counts.items()),
                list(unicode_counts.most_common()),
            )
            self.assertIsNone(
                native_acceleration.most_common_string_counts({chr(0xD800): 1})
            )
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "most_common_string_counts",
            wraps=native_acceleration._native.most_common_string_counts,
        ) as rust_call:
            required_unicode_counts = project_model._most_common_counts(
                unicode_counts
            )
            rust_call.assert_called_once_with(dict(unicode_counts), None)
        self.assertEqual(required_unicode_counts, dict(unicode_counts.most_common()))
        with patch.object(native_acceleration, "_native", None):
            self.assertEqual(
                project_model._most_common_counts(unicode_counts),
                dict(unicode_counts.most_common()),
            )

        surrogate_counts = Counter({chr(0xD800): 1, "a": 1})
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "most_common_string_counts",
            wraps=native_acceleration._native.most_common_string_counts,
        ) as rust_call:
            surrogate_actual = project_model._most_common_counts(surrogate_counts)
            rust_call.assert_called_once_with(dict(surrogate_counts), None)
        self.assertEqual(surrogate_actual, dict(surrogate_counts.most_common()))

    def test_model_json_compact_rust_and_python_fallback(self) -> None:
        if not native_acceleration.available() or not hasattr(
            native_acceleration._native, "canonical_json_compact"
        ):
            self.skipTest("optional Rust compact JSON serializer is not built")
        model = CanonicalProjectModel(
            source_archive="input.zeia",
            adapter_id="test",
            detection={"name": "café", "flags": [True, None]},
            scripts=[],
            objects=[],
            worklists=[],
            errors=[],
            source_metadata={"nested": {"z": 1, "a": "μ"}},
        )
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            project_model,
            "_native_canonical_json_compact",
            return_value=None,
        ):
            expected = json.dumps(
                model.to_dict(),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "canonical_json_compact",
            wraps=native_acceleration._native.canonical_json_compact,
        ) as rust_call:
            actual = model.to_json()
            rust_call.assert_called_once()
        self.assertEqual(actual, expected)
        self.assertNotIn(": ", actual)
        with patch.object(native_acceleration, "_native", None):
            self.assertEqual(model.to_json(), expected)

        nonfinite_model = CanonicalProjectModel(
            source_archive="input.zeia",
            adapter_id="test",
            detection={"measurement": float("nan")},
            scripts=[],
            objects=[],
            worklists=[],
            errors=[],
            source_metadata={},
        )
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            project_model,
            "_native_canonical_json_compact",
            return_value=None,
        ):
            nonfinite_expected = json.dumps(
                nonfinite_model.to_dict(),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
            self.assertIsNone(
                native_acceleration.canonical_json_compact(
                    nonfinite_model.to_dict()
                )
            )
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "canonical_json_compact",
            wraps=native_acceleration._native.canonical_json_compact,
        ) as rust_call:
            self.assertEqual(nonfinite_model.to_json(), nonfinite_expected)
            rust_call.assert_called_once()

    def test_native_project_model_entry_path_matches_selection_and_fallback(self) -> None:
        if not native_acceleration.available() or not hasattr(
            native_acceleration._native, "project_model_entry_path"
        ):
            self.skipTest("optional Rust project-model path selector is not built")
        records = [
            {"entry": "Scripts\\main.xscr", "source": "ignored.xscr"},
            {"entry": "", "source": "Scripts\\fallback.xscr"},
            {"entry": None, "source": "Scripts\\source.xscr"},
            {},
            {"entry": "", "source": ""},
        ]
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            project_model, "_native_project_model_entry_path", return_value=None
        ):
            expected = [project_model._entry_path(record) for record in records]
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "project_model_entry_path",
            wraps=native_acceleration._native.project_model_entry_path,
        ) as rust_call:
            actual = [project_model._entry_path(record) for record in records]
            self.assertEqual(rust_call.call_count, len(records))
        self.assertEqual(actual, expected)
        with patch.object(native_acceleration, "_native", None):
            self.assertEqual(
                [project_model._entry_path(record) for record in records], expected
            )
        self.assertEqual(
            actual,
            [
                "Scripts/main.xscr",
                "Scripts/fallback.xscr",
                "Scripts/source.xscr",
                "",
                "",
            ],
        )

        class StringSubclass(str):
            pass

        unsupported = [
            {"entry": False, "source": "Scripts\\false-fallback.xscr"},
            {"entry": 0, "source": "Scripts\\zero-fallback.xscr"},
            {"entry": StringSubclass("Scripts\\subclass.xscr")},
            {"entry": Path("Scripts\\path.xscr")},
        ]
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            project_model, "_native_project_model_entry_path", return_value=None
        ):
            expected_fallback = [
                project_model._entry_path(record) for record in unsupported
            ]
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
            self.assertTrue(
                all(
                    native_acceleration.project_model_entry_path(record) is None
                    for record in unsupported
                )
            )
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "project_model_entry_path",
            wraps=native_acceleration._native.project_model_entry_path,
        ) as rust_call:
            actual_fallback = [
                project_model._entry_path(record) for record in unsupported
            ]
            self.assertEqual(rust_call.call_count, len(unsupported))
        self.assertEqual(actual_fallback, expected_fallback)
        self.assertEqual(
            actual_fallback,
            [
                "Scripts/false-fallback.xscr",
                "Scripts/zero-fallback.xscr",
                "Scripts/subclass.xscr",
                "Scripts/path.xscr",
            ],
        )

    def test_native_project_model_identifiers_match_python_order_and_fallback(self) -> None:
        if not native_acceleration.available() or not hasattr(
            native_acceleration._native, "project_model_identifiers"
        ):
            self.skipTest("optional Rust project-model selector is not built")
        record = {
            "guid": "guid-a",
            "script_guid": "",
            "component_guid": "component-a",
            "site_guid": None,
            "workspace_guid": "workspace-a",
            "type_id": "type-a",
            "object_name": "Object",
            "checksum": "sum-a",
            "base_worktable_name": "Worktable",
            "base_worktable_guid": "guid-b",
            "extra": "ignored",
        }
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            project_model, "_native_project_model_identifiers", return_value=None
        ):
            expected = project_model._identifiers(record)
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "project_model_identifiers",
            wraps=native_acceleration._native.project_model_identifiers,
        ) as rust_call:
            actual = project_model._identifiers(record)
            rust_call.assert_called_once_with(record)
        self.assertEqual(actual, expected)
        with patch.object(native_acceleration, "_native", None):
            self.assertEqual(project_model._identifiers(record), expected)
        self.assertEqual(
            list(actual),
            [
                "guid",
                "component_guid",
                "workspace_guid",
                "type_id",
                "object_name",
                "checksum",
                "base_worktable_name",
                "base_worktable_guid",
            ],
        )

        class StringSubclass(str):
            pass

        unsupported = {
            "guid": "guid-c",
            "script_guid": 42,
            "component_guid": False,
            "workspace_guid": StringSubclass("workspace-c"),
            "type_id": 0,
            "base_worktable_name": None,
        }
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
            self.assertIsNone(native_acceleration.project_model_identifiers(unsupported))
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}), patch.object(
            native_acceleration._native,
            "project_model_identifiers",
            wraps=native_acceleration._native.project_model_identifiers,
        ) as rust_call:
            fallback = project_model._identifiers(unsupported)
            rust_call.assert_called_once_with(unsupported)
        self.assertEqual(
            fallback,
            {
                "guid": "guid-c",
                "script_guid": "42",
                "component_guid": "False",
                "workspace_guid": "workspace-c",
                "type_id": "0",
            },
        )

    def test_provenance_is_json_serializable_and_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            record = normalize_record(
                {
                    "source": "Scripts/main.xscr",
                    "object_name": "Main",
                    "checksum": "abc",
                    "source_metadata": {"unknown_fields": {"NewField": ["value"]}},
                },
                kind="script",
                source_archive=Path(tmp) / "input.zeia",
            )
            model = CanonicalProjectModel(
                source_archive=str((Path(tmp) / "input.zeia").resolve()),
                adapter_id="test",
                detection={"status": "supported"},
                scripts=[record],
                objects=[],
                worklists=[],
                errors=[],
                source_metadata={"entry_count": 1, "extension_counts": {".xscr": 1}},
            )

            first = model.to_json()
            second = model.to_json()
            payload = json.loads(first)

        self.assertEqual(first, second)
        self.assertEqual(payload["schema_version"], CANONICAL_PROJECT_MODEL_SCHEMA_VERSION)
        self.assertEqual(payload["scripts"][0]["provenance"]["entry_path"], "Scripts/main.xscr")
        self.assertEqual(
            payload["scripts"][0]["provenance"]["original_identifiers"]["object_name"],
            "Main",
        )
        self.assertEqual(
            payload["scripts"][0]["source_metadata"]["unknown_fields"]["NewField"],
            ["value"],
        )

    def test_native_record_normalization_matches_python_contract(self) -> None:
        if not native_acceleration.available() or not hasattr(
            native_acceleration._native, "normalize_project_record"
        ):
            self.skipTest("Rust project-record normalizer is not built")

        shared_metadata = {"nested": ["preserved"]}
        record = {
            "source": r"Scripts\main.xscr",
            "object_name": "Main",
            "checksum": "abc",
            "source_metadata": shared_metadata,
            "other": shared_metadata,
        }
        source_archive = Path(tempfile.gettempdir()) / "input.zeia"
        with patch.object(
            project_model,
            "_native_normalize_project_record",
            return_value=None,
        ):
            expected = normalize_record(
                record,
                kind="script",
                source_archive=source_archive,
            )

        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}), patch.object(
            native_acceleration._native,
            "normalize_project_record",
            wraps=native_acceleration._native.normalize_project_record,
        ) as native_call:
            actual = normalize_record(
                record,
                kind="script",
                source_archive=source_archive,
            )
            native_call.assert_called_once()

        self.assertEqual(actual, expected)
        self.assertEqual(record["source"], r"Scripts\main.xscr")
        self.assertEqual(actual["source"], "Scripts/main.xscr")
        self.assertEqual(actual["provenance"]["source_archive"], str(source_archive.resolve()))
        self.assertIsNot(actual["source_metadata"], actual["other"])
        self.assertIsNot(actual["source_metadata"], shared_metadata)
        self.assertEqual(actual["source_metadata"]["nested"], ["preserved"])

    def test_native_normalizer_falls_back_for_python_coercions(self) -> None:
        record = {
            "source": "Scripts/main.xscr",
            "type_id": 0,
            "source_metadata": {"unknown": "retained"},
        }
        source_archive = str(Path(tempfile.gettempdir()) / "input.zeia")
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
            self.assertIsNone(
                native_acceleration.normalize_project_record(
                    record,
                    kind="object",
                    source_archive=source_archive,
                )
            )
            normalized = normalize_record(
                record,
                kind="object",
                source_archive=source_archive,
            )
        self.assertEqual(
            normalized["provenance"]["original_identifiers"]["type_id"],
            "0",
        )
        self.assertEqual(normalized["source_metadata"]["unknown"], "retained")


    def test_source_identifier_sorting_uses_native_unicode_sort(self) -> None:
        if not native_acceleration.available() or not hasattr(
            native_acceleration._native, "sort_string_keys"
        ):
            self.skipTest("optional Rust mapping sorter is not built")
        provenance = SourceProvenance(
            source_archive="input.zeia",
            entry_path="Scripts/main.xscr",
            original_identifiers={"guid": "abc", "object_name": "Main"},
        )
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "1"}):
            expected = provenance.to_dict()
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}), patch.object(
            project_model,
            "_native_sort_string_keys",
            wraps=native_acceleration.sort_string_keys,
        ) as native_call:
            actual = provenance.to_dict()
            native_call.assert_called_once()
        self.assertEqual(actual, expected)
        self.assertEqual(list(actual["original_identifiers"]), ["guid", "object_name"])

        unicode_provenance = SourceProvenance(
            source_archive="input.zeia",
            entry_path="Scripts/main.xscr",
            original_identifiers={"é": "value", "a": "first"},
        )
        with patch.dict("os.environ", {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
            native_sorted = native_acceleration.sort_string_keys(
                unicode_provenance.original_identifiers
            )
            self.assertIsNotNone(native_sorted)
            self.assertEqual(list(native_sorted), ["a", "é"])
            self.assertEqual(
                list(unicode_provenance.to_dict()["original_identifiers"]),
                ["a", "é"],
            )

    def test_source_provenance_shape(self) -> None:
        provenance = SourceProvenance(
            source_archive="input.zeia",
            entry_path="Scripts/main.xscr",
            original_identifiers={"guid": "abc", "object_name": "Main"},
        )
        self.assertEqual(
            provenance.to_dict(),
            {
                "source_archive": "input.zeia",
                "entry_path": "Scripts/main.xscr",
                "original_identifiers": {"guid": "abc", "object_name": "Main"},
            },
        )


if __name__ == "__main__":
    unittest.main()
