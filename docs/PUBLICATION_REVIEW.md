# Rights and publication review

This is a local source release candidate. Confirm author and institution permission for first-party code and derived deliverables before making it public. There is no blanket new license for the repository or the prior students' work. A private staging directory and a local Git commit are not a publication.

| Component | Origin and treatment |
|---|---|
| Leaflet and Leaflet.fullscreen | Their vendored notices and distribution files are kept under `apps/web/vendor/`. |
| Wi2SAR reference | The vendored Apache-2.0 notice, attribution, modification record and three pinned upstream fixtures are part of the small replay reference. |
| Aerial ISAC CFAR | The vendored Apache-2.0 files, notice and provenance are kept. NVIDIA measurement datasets and checkpoints are separate. |
| Blue Dragon | The optional out-of-process decoder is built separately. The source-stage keeps the upstream license notice and lock file, and excludes its binaries and checkout. |
| TorchSig model tooling | Optional external dependencies and model material have their own licensing obligations. The staged source excludes checkpoint weights and inference environments. |
| GNU Radio, UHD, Swift system tooling | Supplied by the local environment separately. They are not distributed as executables in this archive. |

The packaging allowlist excludes original reports, field captures, device serials, Wi-Fi identifiers, positioning history, credential files, TLS material, personal workspace paths, and images from the local field campaign. Tests contain explicitly artificial identifiers and geographic inputs. The published-safe preview is limited to the empty operational map. Review it before sharing.

Source integrity hashes describe the candidate contents. Private scientific evidence has separate hashes and access conditions. Optional dependencies may be subject to additional licenses.
