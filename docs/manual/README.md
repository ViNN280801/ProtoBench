# ProtoBench User Manual

- Russian manual: [ru.md](ru.md)
- English manual: [en.md](en.md)
- Repository overview: [../../README.md](../../README.md)

Both editions describe ProtoBench `0.1.0.0` in its current build, based on actual application behaviour and verified Python API runs. The two manuals share the exact same chapter and section numbering, the same `<a id="...">` anchors, and the same verified protocol (`demo_meter`) and experiment (`demo_temp_scan`) JSON files in sections 11.2 and 11.3. UI labels are quoted in backticks from `ru.toml` and `en.toml` respectively. Both manuals explicitly document current limitations (for example skeleton global shortcuts, virtual trial-run semantics, unconnected GUI run journal/plot feed, protocol `link`/`keepalive` scheduling status, terminal `Command` mode, and library availability only in the Extended edition).

## Screenshot matrix and manifest

Committed illustrations live in `screenshots/` at path layout `<lang>/<theme>/<screen>.jpg`:

- languages (`lang`): `ru`, `en`;
- colour themes (`theme`, all 9 colour themes): `light`, `dark`, `ocean`, `forest`, `graphite`, `nord`, `sepia`, `dusk`, `sunrise`;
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

From the repository root, with a built Client PyInstaller bundle available (auto-discovered under `build/release` or sibling `ProtoBench/build/release`, or passed via `--binary`):

```bash
venv312/bin/python -m buildtools.manual_screenshots --out docs/manual/screenshots --scale 1.0 --quality 82
venv312/bin/python -m buildtools.manual_screenshots --out build/manual_scale2 --scale 2.0 --quality 82
```

The tool refuses bundles that contain library manifests, requires `--check-start` to pass with a real simulator exchange before opening any window for screenshots, checks non-blank pixels on capture and re-read, and runs `verify_manifest` on the written manifest.

Unit tests in `tests/unit/test_manual_docs.py` and `tests/unit/test_manual_screenshots.py` verify document structure parity, anchors and links, manifest hashes/dimensions/non-blank pixels and build SHA, 30 000 000-byte budget for committed scale-1 images, full theme/language matrix coverage, exact dictionary labels and locale key references, clean typography, and executable appendix JSON examples (protocol digest, wire vectors, and experiment preflight/dry-run results).
