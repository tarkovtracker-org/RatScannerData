"""Offline checks for the pinned decoder and RatEye's generated data contract."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch

import PIL
from PIL import Image

from scripts import build_data, validate_archive

ROOT = Path(__file__).resolve().parent.parent


def image_bytes(
    mode: str,
    color: tuple[int, ...],
    image_format: str = "PNG",
    size: tuple[int, int] = (64, 64),
) -> bytes:
    output = io.BytesIO()
    Image.new(mode, size, color).save(output, format=image_format, lossless=True)
    return output.getvalue()


class DecoderTests(unittest.TestCase):
    def test_runtime_and_development_use_the_patched_pillow_pin(self) -> None:
        requirement = (ROOT / "requirements.txt").read_text()
        match = re.search(r"^pillow==(\d+\.\d+\.\d+)\s", requirement, re.MULTILINE)
        self.assertIsNotNone(match)
        assert match is not None
        version = match.group(1)
        self.assertGreaterEqual(tuple(map(int, version.split("."))), (13, 0, 0))
        self.assertEqual(PIL.__version__, version)
        self.assertIn("-r requirements.txt", (ROOT / "requirements-dev.txt").read_text())

    def test_png_and_webp_preserve_pixels_dimensions_and_transparency(self) -> None:
        """Exercise both decoders without changing the rendered RGBA pixels."""
        for image_format in ("PNG", "WEBP"):
            with self.subTest(image_format=image_format):
                png, width, height, transparent = build_data.png_from_image(
                    image_bytes("RGBA", (10, 20, 30, 128), image_format), "fixture"
                )
                self.assertEqual((width, height, transparent), (64, 64, True))
                with Image.open(io.BytesIO(png)) as rendered:
                    self.assertEqual(rendered.format, "PNG")
                    self.assertEqual(rendered.mode, "RGBA")
                    self.assertEqual(rendered.getpixel((0, 0)), (10, 20, 30, 128))

    def test_opaque_rgb_is_not_reported_as_transparent(self) -> None:
        _, width, height, transparent = build_data.png_from_image(
            image_bytes("RGB", (10, 20, 30)), "fixture"
        )
        self.assertEqual((width, height, transparent), (64, 64, False))

    def test_tiff_is_rejected_even_with_a_webp_url(self) -> None:
        output = io.BytesIO()
        Image.new("I", (64, 64), 42).save(output, format="TIFF")
        with self.assertRaisesRegex(ValueError, "Could not decode image"):
            build_data.png_from_image(output.getvalue(), "https://assets.tarkov.dev/icon.webp")

    def test_invalid_image_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Could not decode image"):
            build_data.png_from_image(b"not an image", "fixture")

    def test_offline_bundle_remains_deterministic_and_independently_valid(self) -> None:
        """Validate asymmetric slot geometry and timestamp-independent ZIP metadata."""
        icon_url = "https://assets.tarkov.dev/test-item.webp"
        catalog = {
            "data": {
                "items": [
                    {"id": "test-item", "baseImageLink": icon_url, "width": 2, "height": 3},
                    {"id": "placeholder", "baseImageLink": build_data.UNKNOWN_IMAGE_URL},
                ]
            }
        }
        sources = {
            build_data.CATALOG_URL: json.dumps(catalog).encode(),
            icon_url: image_bytes("RGBA", (10, 20, 30, 128), "WEBP", size=(127, 190)),
            build_data.UNKNOWN_IMAGE_URL: image_bytes("RGBA", (0, 0, 0, 0)),
            build_data.MAPS_URL: json.dumps([{"normalizedName": "customs", "maps": []}]).encode(),
            f"{build_data.TESSDATA_BASE_URL}/eng.traineddata": b"x" * 100_000,
            build_data.TARKOV_DEV_LICENSE_URL: b"MIT fixture",
            build_data.TESSDATA_LICENSE_URL: b"Apache fixture",
        }
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(build_data, "fetch_bytes", side_effect=lambda url, **_: sources[url]),
            patch.object(build_data, "OCR_LANGUAGES", {"eng": "eng"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            output = Path(temporary) / "bundle"
            arguments = argparse.Namespace(
                output=output,
                catalog_url=build_data.CATALOG_URL,
                workers=1,
                minimum_icons=1,
                published_bundle=None,
                max_missing_images=100,
            )
            archive = build_data.build(arguments)
            first = archive.read_bytes()
            validate_archive.validate_archive(str(archive), minimum_icons=1)
            with zipfile.ZipFile(archive) as bundle:
                manifest = json.loads(bundle.read("manifest.json"))
                self.assertEqual(manifest["schemaVersion"], 1)
                self.assertEqual(manifest["iconCount"], 1)
                self.assertEqual(manifest["skippedItemCount"], 1)
                self.assertEqual(len(manifest["warnings"]), 1)
                self.assertRegex(manifest["warnings"][0], r"^Not compared with a previous release")
                icon = next(
                    entry for entry in manifest["files"] if entry["path"].startswith("icons/")
                )
                self.assertEqual((icon["width"], icon["height"]), (127, 190))
                self.assertEqual(icon["renderedSlots"], {"width": 2, "height": 3})
                self.assertEqual(icon["declaredSlots"], {"width": 2, "height": 3})
                self.assertTrue(icon["slotDimensionsMatch"])
                with Image.open(io.BytesIO(bundle.read(icon["path"]))) as rendered:
                    self.assertEqual(rendered.size, (127, 190))
                for entry in bundle.infolist():
                    self.assertEqual(entry.date_time, (1980, 1, 1, 0, 0, 0))
            self.assertEqual(build_data.build(arguments).read_bytes(), first)


class DownloadErrorTests(unittest.TestCase):
    URL = "https://assets.tarkov.dev/item-base-image.webp"

    def fetch_with(self, *codes: int) -> tuple[Exception, int]:
        errors = [urllib.error.HTTPError(self.URL, code, "error", {}, None) for code in codes]
        with (
            patch.object(build_data.urllib.request, "urlopen", side_effect=errors) as urlopen,
            patch.object(build_data.time, "sleep"),
            self.assertRaises(build_data.DownloadError) as raised,
        ):
            build_data.fetch_bytes(self.URL)
        return raised.exception, urlopen.call_count

    def test_not_found_names_the_url_and_is_not_retried_in_place(self) -> None:
        for code in (404, 410):
            error, calls = self.fetch_with(code)
            self.assertIsInstance(error, build_data.SourceNotFoundError)
            self.assertIn(self.URL, str(error))
            self.assertEqual(calls, 1)

    def test_other_http_errors_are_never_treated_as_missing(self) -> None:
        for codes, expected_calls in (((403,), 1), ((503,) * 5, 5)):
            error, calls = self.fetch_with(*codes)
            self.assertNotIsInstance(error, build_data.SourceNotFoundError)
            self.assertIn(self.URL, str(error))
            self.assertEqual(calls, expected_calls)


class MissingImageTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.stderr = io.StringIO()

    @staticmethod
    def url(item_id: str) -> str:
        return f"https://assets.tarkov.dev/{item_id}-base-image.webp"

    def publish(self, item_ids: list[str], **changes: str) -> Path:
        """Write a published bundle whose icons differ in colour from the upstream ones."""

        png, *_ = build_data.png_from_image(image_bytes("RGBA", (90, 80, 70, 128)), "fixture")
        path = self.root / "published.zip"
        with zipfile.ZipFile(path, "w") as archive:
            files = []
            for item_id in item_ids:
                archive.writestr(f"icons/{item_id}.png", png)
                files.append(
                    {
                        "path": f"icons/{item_id}.png",
                        "sha256": build_data.sha256_bytes(png),
                        "size": len(png),
                        "width": 64,
                        "height": 64,
                        "renderedSlots": {"width": 1, "height": 1},
                        "source": self.url(item_id),
                        **changes,
                    }
                )
            archive.writestr("manifest.json", json.dumps({"files": files}))
        return path

    def run_build(
        self,
        failures: dict[str, list[Exception]],
        published: list[str] | None,
        max_missing_images: int = 100,
        placeholders: str = "",
    ) -> Path:
        """Build items a, b and c, raising each item's queued failures before its image."""

        queued = {self.url(item_id): list(errors) for item_id, errors in failures.items()}
        catalog = {
            "data": {
                "items": [
                    {
                        "id": item_id,
                        "baseImageLink": build_data.UNKNOWN_IMAGE_URL
                        if item_id in placeholders
                        else self.url(item_id),
                        "width": 1,
                        "height": 1,
                    }
                    for item_id in "abc"
                ]
            }
        }
        sources = {
            build_data.CATALOG_URL: json.dumps(catalog).encode(),
            build_data.MAPS_URL: json.dumps([{"normalizedName": "customs", "maps": []}]).encode(),
            f"{build_data.TESSDATA_BASE_URL}/eng.traineddata": b"x" * 100_000,
            build_data.TARKOV_DEV_LICENSE_URL: b"MIT fixture",
            build_data.TESSDATA_LICENSE_URL: b"Apache fixture",
        }

        def fetch(url: str, **_: object) -> bytes:
            if queued.get(url):
                raise queued[url].pop(0)
            return sources.get(url) or image_bytes("RGBA", (10, 20, 30, 128))

        bundle = self.publish(published) if published is not None else None
        with (
            patch.object(build_data, "fetch_bytes", side_effect=fetch),
            patch.object(build_data, "OCR_LANGUAGES", {"eng": "eng"}),
            patch.object(build_data.time, "sleep"),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(self.stderr),
        ):
            return build_data.build(
                argparse.Namespace(
                    output=self.root / "bundle",
                    catalog_url=build_data.CATALOG_URL,
                    workers=2,
                    minimum_icons=1,
                    published_bundle=bundle,
                    max_missing_images=max_missing_images,
                )
            )

    def assert_build_stops(self, message: str, *arguments: object) -> None:
        with self.assertRaisesRegex(Exception, message):
            self.run_build(*arguments)
        self.assertFalse((self.root / "bundle/release/Data.zip").exists())
        self.assertFalse((self.root / "bundle/release/manifest.json").exists())

    @staticmethod
    def not_found(times: int = 2) -> list[Exception]:
        return [build_data.SourceNotFoundError("HTTP 404") for _ in range(times)]

    def validate(self, archive: Path, manifest: Path | None) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            validate_archive.validate_archive(str(archive), 1, manifest and str(manifest))

    def test_new_item_without_an_image_is_left_out_and_recorded(self) -> None:
        archive = self.run_build({"c": self.not_found()}, ["a", "b"])
        with zipfile.ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertNotIn("icons/c.png", bundle.namelist())
        self.assertEqual(
            manifest["skippedItems"],
            [{"id": "c", "reason": "upstream image not found", "source": self.url("c")}],
        )
        self.assertEqual((manifest["catalogItemCount"], manifest["iconCount"]), (3, 2))
        self.assertEqual(len(manifest["warnings"]), 1)
        self.assertRegex(manifest["warnings"][0], r"^Incomplete: 1 new item.*: c$")
        entries = {entry["path"]: entry for entry in manifest["files"]}
        for warnings in ([], ["Incomplete: something else"]):
            with self.assertRaisesRegex(ValueError, "warnings"):
                validate_archive.check_against_published(
                    manifest["skippedItems"], entries, warnings, str(self.root / "published.zip")
                )
        self.assertIn(self.url("c"), self.stderr.getvalue())
        self.validate(archive, self.root / "published.zip")

    def test_published_icon_is_kept_when_its_upstream_image_is_gone(self) -> None:
        archive = self.run_build({"c": self.not_found()}, ["a", "b", "c"])
        with (
            zipfile.ZipFile(archive) as bundle,
            zipfile.ZipFile(self.root / "published.zip") as published,
        ):
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertEqual(bundle.read("icons/c.png"), published.read("icons/c.png"))
            self.assertNotEqual(bundle.read("icons/a.png"), published.read("icons/a.png"))
        reused = [e["path"] for e in manifest["files"] if e.get("reusedFromPublishedBundle")]
        self.assertEqual(reused, ["icons/c.png"])
        self.assertEqual((manifest["iconCount"], manifest["reusedIconCount"]), (3, 1))
        self.assertEqual(len(manifest["warnings"]), 1)
        self.assertRegex(manifest["warnings"][0], r"^1 icon\(s\) were reused")
        self.assertEqual(manifest["skippedItems"], [])
        self.validate(archive, self.root / "published.zip")
        with self.assertRaisesRegex(ValueError, "need a published bundle"):
            self.validate(archive, None)
        self.publish(["c"], sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "Reused icons differ"):
            self.validate(archive, self.root / "published.zip")

    def test_damaged_or_different_published_icon_stops_the_build(self) -> None:
        for changes, message in (
            ({"sha256": "0" * 64}, "checksum mismatch: c"),
            ({"source": "https://assets.tarkov.dev/old.webp"}, "new image URL"),
        ):
            bundle = self.publish(["a", "c"], **changes)
            with patch.object(self, "publish", return_value=bundle):
                self.assert_build_stops(message, {"c": self.not_found()}, ["a", "c"])

    def test_missing_image_without_a_published_bundle_stops_the_build(self) -> None:
        self.assert_build_stops("no published bundle", {"c": self.not_found()}, None)

    def test_too_many_missing_images_stop_the_build(self) -> None:
        failures = {"b": self.not_found(), "c": self.not_found()}
        self.assert_build_stops("maximum is 1", failures, ["a"], 1)

    def test_image_found_on_the_second_check_is_included(self) -> None:
        archive = self.run_build({"c": self.not_found(1)}, ["a", "b"])
        with zipfile.ZipFile(archive) as bundle:
            self.assertIn("icons/c.png", bundle.namelist())
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertEqual((manifest["skippedItems"], manifest["warnings"]), ([], []))

    def test_any_other_download_failure_stops_the_build(self) -> None:
        failures = {"c": [build_data.DownloadError("HTTP 503 for c")]}
        self.assert_build_stops("HTTP 503", failures, ["a", "b"])

    def test_validator_rejects_a_lost_or_unexplained_item(self) -> None:
        archive = self.run_build({"c": self.not_found()}, ["a", "b"])
        with self.assertRaisesRegex(ValueError, "need a published bundle"):
            self.validate(archive, None)
        with self.assertRaisesRegex(ValueError, "Published icons were left out"):
            self.validate(archive, self.publish(["c"]))
        with self.assertRaisesRegex(ValueError, "unknown reason"):
            validate_archive.check_against_published([{"id": "c", "reason": "x"}], {}, [], None)

    def test_published_item_switched_to_the_placeholder_is_named_in_a_warning(self) -> None:
        archive = self.run_build({}, ["a", "b"], placeholders="bc")
        with zipfile.ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertNotIn("icons/b.png", bundle.namelist())
        self.assertEqual([item["id"] for item in manifest["skippedItems"]], ["b", "c"])
        self.assertEqual(len(manifest["warnings"]), 1)
        self.assertRegex(manifest["warnings"][0], r"^Incomplete: 1 item.*placeholder image: b$")
        published = self.root / "published.zip"
        self.validate(archive, published)
        entries = {entry["path"]: entry for entry in manifest["files"]}
        for warnings in ([], ["Incomplete: something else"]):
            with self.assertRaisesRegex(ValueError, "warnings"):
                validate_archive.check_against_published(
                    manifest["skippedItems"], entries, warnings, str(published)
                )

    def test_placeholder_that_never_had_an_icon_needs_no_warning(self) -> None:
        archive = self.run_build({}, ["a", "b"], placeholders="c")
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(json.loads(bundle.read("manifest.json"))["warnings"], [])
        self.validate(archive, self.root / "published.zip")
        with self.assertRaisesRegex(ValueError, "warnings"):
            self.validate(archive, None)

    def test_published_item_gone_from_the_catalog_is_named_in_a_warning(self) -> None:
        archive = self.run_build({}, ["a", "b", "c", "gone-1", "gone-2"])
        with zipfile.ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertNotIn("icons/gone-1.png", bundle.namelist())
        self.assertEqual((manifest["iconCount"], manifest["skippedItems"]), (3, []))
        self.assertEqual(len(manifest["warnings"]), 1)
        self.assertRegex(manifest["warnings"][0], r"^Removed: 2 item.*them: gone-1, gone-2$")
        published = self.root / "published.zip"
        self.validate(archive, published)
        entries = {entry["path"]: entry for entry in manifest["files"]}
        for warnings in ([], ["Removed: 1 item(s): gone-1"]):
            with self.assertRaisesRegex(ValueError, "warnings"):
                validate_archive.check_against_published([], entries, warnings, str(published))

    def test_every_kind_of_lost_icon_gets_its_own_warning(self) -> None:
        archive = self.run_build({"a": self.not_found()}, ["b", "gone"], placeholders="b")
        with zipfile.ZipFile(archive) as bundle:
            warnings = json.loads(bundle.read("manifest.json"))["warnings"]
        self.assertEqual(
            [(w.split(":")[0], w.rsplit(": ")[-1]) for w in warnings],
            [("Incomplete", "a"), ("Incomplete", "b"), ("Removed", "gone")],
        )
        self.validate(archive, self.root / "published.zip")

    def test_reused_and_placeholder_items_each_get_a_warning(self) -> None:
        archive = self.run_build({"a": self.not_found()}, ["a", "c"], placeholders="c")
        with zipfile.ZipFile(archive) as bundle:
            warnings = json.loads(bundle.read("manifest.json"))["warnings"]
        self.assertEqual(len(warnings), 2)
        self.validate(archive, self.root / "published.zip")

    def test_published_bundle_without_icons_is_rejected(self) -> None:
        self.assert_build_stops("lists no icons", {"c": self.not_found()}, [])


if __name__ == "__main__":
    unittest.main()
