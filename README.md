# RatScannerData

Automated release builder for the runtime data consumed by
[RatScanner](https://github.com/TarkovTracker-org/RatScanner).

This repository intentionally does **not** track generated item images. Its
workflow downloads authoritative upstream inputs, validates them, converts
transparent item base images to the PNG format expected by RatEye, and
publishes the result as a single `Data.zip` release asset.

Catalog entries that still point to tarkov.dev's generic unknown-item
placeholder are recorded in the manifest and omitted from template matching.
Publishing the same placeholder under many item IDs would create ambiguous,
incorrect scan results. When an item that has an icon in the latest release is
switched to the placeholder, or is no longer in the catalog at all, it loses
that icon, and the manifest's `warnings` and the release notes name it. Neither
stops the build, because items also leave the catalog for good reasons. Without
`--published-bundle` that comparison is not possible, and a warning says so.

An item whose image tarkov.dev answers with "not found", twice, is handled by what the
latest release holds:

- an item that already has a published icon from the same image URL keeps that exact icon,
  checked against the published checksum and marked `reusedFromPublishedBundle` in the
  manifest;
- an item with a published icon whose image URL has changed stops the build, because the
  published icon may no longer be right;
- a new item that never had an icon is left out and listed in the manifest's `skippedItems`
  with the reason `upstream image not found`;
- the manifest's `warnings` and the release notes say how many icons were reused and which
  new items were left out;
- more than 100 missing images (`--max-missing-images`) stop the build;
- without `--published-bundle`, as in a plain local build, any missing image stops it.

Every other download, decoding or geometry failure still stops the build.

## Bundle contents

`Data.zip` preserves RatScanner's established package contract:

- `icons/{item-id}.png` generated from tarkov.dev `baseImageLink` assets;
- `maps.json` from the maintained tarkov.dev web application;
- `traineddata/*.traineddata` from `tesseract-ocr/tessdata_fast`;
- `unknown.png` generated from the tarkov.dev unknown-item base image;
- a source manifest and third-party license notices.

The builder code is MIT-licensed. Generated archives contain third-party,
game-derived images that are not covered by this repository's MIT license.
RatScanner and TarkovTracker do not claim ownership of those images. All
applicable rights remain with Battlestate Games and their respective owners.
RatScanner is not affiliated with or endorsed by Battlestate Games or
tarkov.dev.

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for sources and license
details.

## Image inputs

The builder accepts only PNG and WebP bytes for icons and the placeholder,
regardless of the URL extension. It converts pixels to RGBA without using
Pillow ImageMath. Keep integer ImageMath division and modulo out of this path
while the pinned version is affected by
[GHSA-rr9w-vmjp-9cg9](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9).
Update the pin and wheel hashes when a fixed release is available.

## Build locally

Requires Python 3.11 or later (Pillow 13 no longer supports Python 3.10).

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\ruff check scripts
.\.venv\Scripts\ruff format --check scripts
.\.venv\Scripts\python -m unittest discover -s scripts -p 'test_*.py' -q
.\.venv\Scripts\python scripts\build_data.py
.\.venv\Scripts\python scripts\validate_archive.py build\release\Data.zip
```

Outputs are written under `build/` and remain untracked.

## Release automation

Pull requests run hash-locked dependency installation, linting, and offline tests
without downloading upstream data or creating releases. The tests check the
Pillow pin, PNG/WebP conversion, transparency, slot geometry, and a
deterministic bundle validated independently.

The `Build data bundle` workflow supports:

- `validate`: build and retain a workflow artifact without creating a release;
- `draft`: create a draft GitHub release for maintainer verification;
- `publish`: create the published `latest` release;
- a weekly schedule that publishes only when validated content changes.

The workflow also supports manual runs after major Escape from Tarkov patches.
Every build downloads from upstream once on the GitHub runner, allowing
RatScanner users to retain the existing single-request `Data.zip` setup.

## Source endpoints

| Data | Source |
| --- | --- |
| Item catalog | `https://json.tarkov.dev/regular/items` |
| Item base images | Item `baseImageLink` values hosted on `assets.tarkov.dev` |
| Interactive maps | `the-hideout/tarkov-dev/src/data/maps.json` |
| OCR models | `tesseract-ocr/tessdata_fast` release `4.1.0` |
