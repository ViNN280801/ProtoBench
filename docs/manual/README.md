# ProtoBench User Manual

- Russian manual: [ru.md](ru.md)
- English manual: [en.md](en.md)
- Repository overview: [../../README.md](../../README.md)

Both editions cover ProtoBench `0.1.0.0` and use the same section numbers, anchors and example files. Section 3.7 explains how to send protocol requests in `Command` mode. Chapter 6 covers roles, variables, series, monitors, guards and run logs. Chapters 7 and 8 describe live plots and export. Section 9.6 lists the shortcuts for the active session. Sections 11.2 and 11.3 provide a sample protocol (`demo_meter`) and experiment (`demo_temp_scan`).

The screenshots show the build identified in the manifest. Newer controls, including the program definition and rule tabs, may be absent from those images. The manuals quote the English and Russian labels from `en.toml` and `ru.toml` in backticks.

## Screenshot matrix and manifest

Committed illustrations live in `screenshots/` at path layout `<lang>/<theme>/<screen>.jpg`:

- languages (`lang`): `ru`, `en`;
- colour themes (`theme`, 9 themes in the reference build): `light`, `dark`, `ocean`, `forest`, `graphite`, `nord`, `sepia`, `dusk`, `sunrise`;
- screens (`screen`): `start`, `protocol`, `connection`, `programs`, `exchange`, `plots`;
- 9 themes x 2 languages x 6 screens = 108 JPEG files at interface scale 100% (`QT_SCALE_FACTOR` unset, `scale` = `1.0`).

`screenshots/manifest.json` records:

- source binary label, sha256 of the binary, source build commit (`source_binary_build_sha` = `c865be572f2463e61be17543389b31f8f7128120`), and `check_start_output` from running `--check-start` before capture;
- `client_library_free: true` confirming a public Client bundle with no library manifests, so no bundled/private library protocols can appear on images;
- for every image: relative path `file`, `lang`, `theme`, `scale`, `screen`, pixel `width` and `height`, byte size `bytes`, sha256 `sha256`, flags `check_start_ok` and `non_blank`, and measured brightness standard deviation `stddev`.

Every committed image is captured from a real running PyInstaller Client executable via `xwd` and saved through Qt `QImageWriter` at JPEG quality 82. Capture uses isolated temporary `--settings-file` and `XDG_CONFIG_HOME` directories outside the user home and drives only its own child window through AT-SPI and XTest. Settings and manifests never contain personal home-directory paths or private library identifiers.

## Scale-2 CI artefacts policy

200% interface scaling (`QT_SCALE_FACTOR=2`, manifest `scale` = `2.0`) is captured as a separate verification matrix packaged into a compressed archive artefact for CI and release gates, not committed per-theme into the documentation repository tree. Keeping 200% sets as build artefacts follows the screenshot policy of avoiding cross-machine pixel-diff (`pixel diff`) comparisons where host font rendering differs. The CI scale archive pairs `scale-1.0/` (with its `manifest.json`) and `scale-2.0/` (with its own `manifest.json` and `scale: 2.0` entries) together with build/check-start metadata, so both scale sets can be verified by `verify_manifest`.

## Regenerating and verifying

The current capture tool also includes Lagoon. A new full capture contains 120 images. Use the nine IDs above with `--themes` to reproduce the original selection.

From the repository root, with a built Client PyInstaller bundle available (auto-discovered under `build/release` or sibling `ProtoBench/build/release`, or passed via `--binary`):

```bash
venv312/bin/python -m buildtools.manual_screenshots --out docs/manual/screenshots --scale 1.0 --quality 82
venv312/bin/python -m buildtools.manual_screenshots --out build/manual_scale2 --scale 2.0 --quality 82
```

The tool refuses bundles that contain library manifests, requires `--check-start` to pass with a real simulator exchange before opening any window for screenshots, checks non-blank pixels on capture and re-read, and runs `verify_manifest` on the written manifest.

Unit tests in `tests/unit/test_manual_docs.py` and `tests/unit/test_manual_screenshots.py` verify document structure parity, anchors and links, manifest hashes/dimensions/non-blank pixels and build SHA, 30 000 000-byte budget for committed scale-1 images, full theme/language matrix coverage, exact dictionary labels and locale key references, clean typography, and executable appendix JSON examples (protocol digest, wire vectors, and experiment preflight/dry-run results).
