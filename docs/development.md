# Development

## In short

- **The Bluetooth client is plain Python** in `custom_components/novy_pureline_pro/purelinepro_ble/`, with no Home Assistant imports. Its tests need only `pytest`.
- **`test/test_ble.py`** talks to a real hood from your own machine, without Home Assistant.
- **Every push is checked on GitHub**: the tests, Home Assistant's hassfest and the HACS validation.
- **The protocol and internals** are described in [test/doc/README.md](../test/doc/README.md).

## Running the tests

```
python -m pip install pytest
python -m pytest tests -q
```

The repository's `conftest.py` puts the integration folder on the path, so `import purelinepro_ble` works without Home Assistant installed.

## Talking to a hood directly

```
python -m pip install -r test/requirements.txt
python test/test_ble.py                     # scan and pick a device
python test/test_ble.py AA:BB:CC:DD:EE:FF   # connect by MAC address
```

## Checks on GitHub

`.github/workflows/validate.yml` runs on every push and pull request:

| Job | What it checks |
|---|---|
| Tests | `pytest tests` |
| Hassfest | Home Assistant's validator for the manifest, translations and services |
| HACS validation | The repository layout that HACS and the Marketplace expect |

## Releasing

`.github/workflows/release.yml` publishes a GitHub release with `novy_pureline_pro.zip` attached and notes generated from the commits since the last release. It runs the tests first.

1. Bump `version` in `custom_components/novy_pureline_pro/manifest.json` and push.
2. Then either:
   - push a tag that matches it: `git tag v1.2.0 && git push origin v1.2.0`, or
   - run **Release** by hand under **Actions** (optionally as a pre-release). It tags the commit with the manifest version itself.

The release fails if the tag does not match the manifest version, or if a tag for that version already exists.
