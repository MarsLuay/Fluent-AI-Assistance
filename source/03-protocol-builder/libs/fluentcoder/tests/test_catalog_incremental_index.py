"""Incremental catalog indexing tests."""

from __future__ import annotations

import math
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

# Avoid the package-level ensure_index() trying to rebuild against a real FC install.
os.environ.setdefault("FLUENTCODER_NO_AUTO_REBUILD", "1")
os.environ.setdefault("FLUENTCODER_FC_INSTALL", str(Path(__file__).resolve().parent / "_missing_fc_install"))

REPO_ROOT = Path(__file__).resolve().parent.parent

from fluentcoder import xml_compat as ET
from fluentcoder.catalog.indexer import (
    _relative_install_path,
    _source_content_fingerprint,
    build_index,
    fingerprint_matches,
)
from fluentcoder.catalog.xcmp import (
    XcmpArrangement,
    XcmpComponent,
    XwspWorkspace,
    _direct_child,
    _direct_children,
    _find,
    _findall,
    _float_text,
    _int_text,
    _local,
    _text,
    _vec3,
)
from tecan_common import native_acceleration


def _make_install(root: Path, *, component_text: str = "<Component/>") -> Path:
    install = root / "install"
    components = install / "SystemSpecific" / "Worktable" / "Components"
    workspaces = install / "SystemSpecific" / "Worktable" / "Workspaces"
    sites = install / "SystemSpecific" / "Worktable" / "Sites"
    components.mkdir(parents=True)
    workspaces.mkdir(parents=True)
    sites.mkdir(parents=True)
    (components / "deck.xcmp").write_text(component_text, encoding="utf-8")
    (workspaces / "layout.xwsp").write_text("<Workspace/>", encoding="utf-8")
    return install


def _arrangement() -> XcmpArrangement:
    return XcmpArrangement(
        sites_in_x=1,
        sites_in_y=1,
        sites_in_z=1,
        site_spacing_mm=(0.0, 0.0, 0.0),
        position_in_parent_mm=(0.0, 0.0, 0.0),
    )


def _fake_workspace(path: Path) -> XwspWorkspace:
    return XwspWorkspace(guid=f"{path.stem}-guid", name=path.stem.title(), file_path=path)


class CatalogIncrementalIndexTests(unittest.TestCase):
    def test_catalog_xml_helpers_match_native_and_python_paths(self):
        root = ET.Element("{urn:synthetic}Root")
        root.append(ET.Comment("ignored"))
        first = ET.SubElement(root, "{urn:synthetic}Item")
        first.text = " 42 \t"
        group = ET.SubElement(root, "Group")
        nested = ET.SubElement(group, "Item")
        second = ET.SubElement(root, "Item")
        integer = ET.SubElement(root, "Integer")
        integer.text = "١٢"
        large_integer = ET.SubElement(root, "LargeInteger")
        large_integer.text = "9223372036854775808"
        decimal = ET.SubElement(root, "Decimal")
        decimal.text = "1.25e2"
        negative_zero = ET.SubElement(root, "NegativeZero")
        negative_zero.text = "-0.0"
        nan = ET.SubElement(root, "Nan")
        nan.text = "nan"

        def collect():
            return {
                "local": _local(first.tag),
                "first": _find(root, "Item"),
                "all": _findall(root, "Item"),
                "direct": _direct_children(root, "Item"),
                "direct_first": _direct_child(root, "Item"),
                "text": _text(first),
                "unicode_integer": _int_text(integer),
                "large_integer": _int_text(large_integer),
                "decimal": _float_text(decimal),
                "negative_zero": _float_text(negative_zero),
            }

        with mock.patch.dict(os.environ, {"TECAN_DISABLE_RUST_ACCELERATION": "1"}):
            expected = collect()
            expected_nan = _float_text(nan)
        with mock.patch.dict(os.environ, {"TECAN_DISABLE_RUST_ACCELERATION": "0"}), ExitStack() as stack:
                calls = {
                    name: stack.enter_context(
                        mock.patch.object(
                            native_acceleration,
                            name,
                            wraps=getattr(native_acceleration, name),
                        )
                    )
                    for name in (
                        "xml_local_name",
                        "xml_first_element_by_name",
                        "xml_elements_by_name",
                        "xml_direct_elements_by_name",
                        "xml_first_direct_element_by_name",
                        "xml_clean_text",
                        "parse_i64_text",
                        "parse_f64_decimal_text",
                    )
                }
                actual = collect()
                actual_nan = _float_text(nan)
                for name, call in calls.items():
                    self.assertGreater(call.call_count, 0, name)
        self.assertEqual(actual, expected)
        self.assertEqual(actual["all"], [first, nested, second])
        self.assertEqual(actual["direct"], [first, second])
        self.assertIs(actual["first"], first)
        self.assertIs(actual["direct_first"], first)
        self.assertEqual(actual["text"], "42")
        self.assertEqual(actual["unicode_integer"], 12)
        self.assertEqual(actual["large_integer"], 9223372036854775808)
        self.assertEqual(actual["decimal"], 125.0)
        self.assertEqual(math.copysign(1.0, actual["negative_zero"]), -1.0)
        self.assertEqual(math.copysign(1.0, expected["negative_zero"]), -1.0)
        self.assertTrue(math.isnan(expected_nan))
        self.assertTrue(math.isnan(actual_nan))

    def test_catalog_vectors_use_native_only_for_exact_supported_axes(self):
        complete = ET.Element("Vector")
        for axis, text in (("X", "1.5"), ("Y", "-0.0"), ("Z", "3e2")):
            ET.SubElement(complete, axis).text = text

        lowercase = ET.Element("Vector")
        for axis, text in (("x", "1"), ("y", "2"), ("z", "3")):
            ET.SubElement(lowercase, axis).text = text

        invalid_duplicate = ET.Element("Vector")
        ET.SubElement(invalid_duplicate, "X").text = "4"
        ET.SubElement(invalid_duplicate, "X").text = "invalid"
        ET.SubElement(invalid_duplicate, "Y").text = "5"
        ET.SubElement(invalid_duplicate, "Z").text = "6"

        special_float = ET.Element("Vector")
        ET.SubElement(special_float, "X").text = "nan"
        ET.SubElement(special_float, "Y").text = "2"
        ET.SubElement(special_float, "Z").text = "3"
        vectors = [complete, lowercase, invalid_duplicate, special_float]

        with mock.patch.dict(os.environ, {"TECAN_DISABLE_RUST_ACCELERATION": "1"}):
            expected = [_vec3(vector) for vector in vectors]
        with mock.patch.dict(os.environ, {"TECAN_DISABLE_RUST_ACCELERATION": "0"}), mock.patch.object(
                native_acceleration,
                "xml_vec3_case_sensitive",
                wraps=native_acceleration.xml_vec3_case_sensitive,
            ) as native_call:
                actual = [_vec3(vector) for vector in vectors]
                self.assertEqual(native_call.call_count, len(vectors))
        self.assertEqual(actual[:3], expected[:3])
        self.assertEqual(actual[0], (1.5, -0.0, 300.0))
        self.assertEqual(actual[1], expected[1])
        self.assertEqual(actual[2], (4.0, 5.0, 6.0))
        self.assertTrue(math.isnan(expected[3][0]))
        self.assertTrue(math.isnan(actual[3][0]))
        self.assertEqual(actual[3][1:], expected[3][1:])
        self.assertEqual(math.copysign(1.0, actual[0][1]), -1.0)

    def test_stat_fingerprint_ignores_mtime_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = _make_install(Path(tmp))
            db_path = Path(tmp) / "index.db"
            with mock.patch("fluentcoder.catalog.indexer.load_xcmp") as load_xcmp, mock.patch(
                "fluentcoder.catalog.indexer.load_xwsp", side_effect=_fake_workspace
            ):
                load_xcmp.side_effect = lambda path: XcmpComponent(
                    guid=f"{path.stem}-guid",
                    name=path.stem.title(),
                    file_path=path,
                    arrangement=_arrangement(),
                )
                build_index(install_path=install, db_path=db_path)
                self.assertTrue(fingerprint_matches(install, db_path))

                future = time.time() + 120
                for path in install.rglob("*"):
                    if path.is_file():
                        os.utime(path, (future, future))

                self.assertTrue(fingerprint_matches(install, db_path))

    def test_build_index_skips_unchanged_component_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = _make_install(Path(tmp))
            db_path = Path(tmp) / "index.db"
            load_calls = 0

            def counting_load_xcmp(path: Path) -> XcmpComponent:
                nonlocal load_calls
                load_calls += 1
                return XcmpComponent(
                    guid=f"{path.stem}-guid",
                    name=path.stem.title(),
                    file_path=path,
                    arrangement=_arrangement(),
                )

            with mock.patch("fluentcoder.catalog.indexer.load_xcmp", side_effect=counting_load_xcmp), mock.patch(
                "fluentcoder.catalog.indexer.load_xwsp", side_effect=_fake_workspace
            ):
                first = build_index(install_path=install, db_path=db_path)
                self.assertEqual(first["components"], 1)
                self.assertEqual(load_calls, 1)

                load_calls = 0
                second = build_index(install_path=install, db_path=db_path)
                self.assertEqual(second["components"], 1)
                self.assertEqual(load_calls, 0)

    def test_build_index_reparses_changed_component(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = _make_install(Path(tmp))
            db_path = Path(tmp) / "index.db"
            load_calls = 0

            def counting_load_xcmp(path: Path) -> XcmpComponent:
                nonlocal load_calls
                load_calls += 1
                return XcmpComponent(
                    guid=f"{path.stem}-guid",
                    name=path.stem.title(),
                    file_path=path,
                    arrangement=_arrangement(),
                )

            with mock.patch("fluentcoder.catalog.indexer.load_xcmp", side_effect=counting_load_xcmp), mock.patch(
                "fluentcoder.catalog.indexer.load_xwsp", side_effect=_fake_workspace
            ):
                build_index(install_path=install, db_path=db_path)
                self.assertEqual(load_calls, 1)

                component_path = install / "SystemSpecific" / "Worktable" / "Components" / "deck.xcmp"
                component_path.write_text("<Component changed='yes'/>", encoding="utf-8")

                load_calls = 0
                build_index(install_path=install, db_path=db_path)
                self.assertEqual(load_calls, 1)

    def test_content_fingerprint_changes_with_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = _make_install(Path(tmp), component_text="<Component v='1'/>")
            path = install / "SystemSpecific" / "Worktable" / "Components" / "deck.xcmp"
            first = _source_content_fingerprint(path, install)
            path.write_text("<Component v='2'/>", encoding="utf-8")
            second = _source_content_fingerprint(path, install)
            self.assertNotEqual(first, second)


    def test_relative_install_path_preserves_pathlib_semantics(self):
        self.assertEqual(
            _relative_install_path(Path("/tmp/install/components/item.xcmp"), Path("/tmp/install")),
            "components/item.xcmp",
        )
        self.assertEqual(
            _relative_install_path(Path("/tmp/file.xcmp"), Path("/")),
            "tmp/file.xcmp",
        )
        self.assertEqual(_relative_install_path(Path("/"), Path("/")), ".")
        self.assertEqual(
            _relative_install_path(Path("install/components/item.xcmp"), Path("install")),
            "components/item.xcmp",
        )
        self.assertEqual(_relative_install_path(Path("install"), Path("install")), ".")
        with self.assertRaises(ValueError):
            _relative_install_path(Path("/tmp/install-other/item.xcmp"), Path("/tmp/install"))

    def test_native_component_index_matches_python_fallback(self):
        fixture_install = REPO_ROOT / "tests" / "fixtures" / "synthetic_catalog" / "install"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            python_db = root / "python-index.db"
            native_db = root / "native-index.db"

            with mock.patch.dict(os.environ, {"TECAN_DISABLE_RUST_ACCELERATION": "1"}):
                python_counts = build_index(install_path=fixture_install, db_path=python_db)
            with mock.patch.dict(os.environ, {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
                native_counts = build_index(install_path=fixture_install, db_path=native_db)

            def component_rows(db_path: Path):
                with sqlite3.connect(db_path) as connection:
                    return connection.execute(
                        """SELECT guid, name, category, file_path, grid_x, grid_y,
                                  dim_x_mm, dim_y_mm, dim_z_mm, site_count,
                                  functional_group, component_kind, component_subtype
                           FROM components
                           ORDER BY guid, file_path"""
                    ).fetchall()

            self.assertEqual(python_counts, native_counts)
            self.assertEqual(component_rows(python_db), component_rows(native_db))


    def test_native_component_index_resolves_component_symlinks(self):
        fixture_component = (
            REPO_ROOT
            / "tests"
            / "fixtures"
            / "synthetic_catalog"
            / "install"
            / "SystemSpecific"
            / "Worktable"
            / "Components"
            / "282879d2-431a-571f-8cbe-f89a6af9b2b0.xcmp"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install"
            components = install / "SystemSpecific" / "Worktable" / "Components"
            components.mkdir(parents=True)
            linked_component = components / "linked.xcmp"
            try:
                linked_component.symlink_to(fixture_component)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            python_db = root / "python-index.db"
            native_db = root / "native-index.db"
            with mock.patch.dict(os.environ, {"TECAN_DISABLE_RUST_ACCELERATION": "1"}):
                build_index(install_path=install, db_path=python_db)
            with mock.patch.dict(os.environ, {"TECAN_DISABLE_RUST_ACCELERATION": "0"}):
                build_index(install_path=install, db_path=native_db)

            def component_paths(db_path: Path):
                with sqlite3.connect(db_path) as connection:
                    return connection.execute(
                        "SELECT file_path FROM components ORDER BY file_path"
                    ).fetchall()

            self.assertEqual(component_paths(python_db), component_paths(native_db))

if __name__ == "__main__":
    unittest.main()

