# Studio synthetic acceptance

## Scope and evidence provenance

This report distinguishes the earlier #112 acceptance candidate from the integrated #112/#113 copy. Both use generated synthetic files and temporary directories. No game assets or installed game files were used.

### Earlier #112 candidate evidence

The detached `the isolated acceptance checkout` candidate recorded a local Brave run for playback, PNG export, and oriented JPEG preview. Its report also records that an offline wheel was built and inspected as an archive only. Those are historical candidate results; they are not the results of the integrated-copy run below.

### Integrated copy run

The isolated copy is `the integrated candidate checkout`, based on `27aca70e7c2e7952cb7de60de83eee314bfc15dc`.

| Check | Integrated-copy result |
| --- | --- |
| Source resource integrity | `python -B -m moonanchor creator --check-studio` passed. |
| Direct hardening suite | `python -B -m unittest tests.test_studio_hardening -v`: 3 passed. |
| Studio preview suite | With `STUDIO_TEST_BROWSER` set to Chrome, `python -B -m unittest tests.test_studio_preview -v`: 10 passed. The repository harness launched Chrome with `--headless=new`; requests stayed on loopback. |
| JPEG mismatch coverage | The existing atlas/manifest mismatch check and the new aligned 8x16 atlas/manifest versus 16x8 JPEG post-decode case both passed in headless Chrome. The latter asserted `Decoded image dimensions differ from the selected header.` |
| Offline wheel | Built from the integrated copy with `--no-index --no-deps --no-build-isolation`: `moonanchor-1.14.0-py3-none-any.whl`, 409,075 bytes, SHA-256 `801bdfad724cdd73185254f2b1c4d0dba5f35af6b70e123cc303e57700b3094c`. |
| Isolated installed entry point | The wheel was installed into an isolated venv under the integration copy; `moonanchor creator --check-studio` passed. The subsequent edits changed tests and documentation only; no packaged runtime files changed. |
| Full Spine or game fidelity | Unknown; it requires authorized local projects and an independent visual comparison. |

The browser tests used generated fixtures only. No visible browser window, foreground Workbench, GPU workflow, or game was opened.

## Reproduce the integrated-copy checks

Run from the integration copy with Python 3.12+ and Node 24. Set `STUDIO_TEST_BROWSER` to an installed Chrome-compatible executable to include the headless browser cases.

```powershell
python -B -m moonanchor creator --check-studio
python -B -m unittest tests.test_studio_hardening -v
$env:STUDIO_TEST_BROWSER = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
python -B -m unittest tests.test_studio_preview -v
Remove-Item Env:STUDIO_TEST_BROWSER
python -B -m pip wheel --no-index --no-deps --no-build-isolation --wheel-dir .\_integrated-wheel .
```

If no compatible browser is available, the two browser-gated `test_studio_preview` cases are skipped; do not report their diagnostics as exercised in that run. `tests.test_studio_hardening` is run directly and independently of the optional browser suite.
