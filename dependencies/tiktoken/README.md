# Tiktoken for Aurora Reference Lite 0.9.30

Each verified base wheel in [wheels/](wheels/) is Tiktoken 0.12.0+aurora.1. The plugin builder uses [repack-lite.py](repack-lite.py) to generate the locked 0.12.0+aurora.1.lite wheels. This repack updates the package version, declares Requests only as an optional extra for the upstream remote-loading helper and regenerates wheel RECORD metadata. The installed Python and native payloads and all license notices are unchanged. Aurora loads its vocabulary directly from a verified local file and uses the same token and index contract as the preceding Lite release.

## Native source rebuild

From the repository root on Linux x86-64 with Docker, Python 3 and GNU patch, run:

```sh
bash dependencies/tiktoken/rebuild.sh build/tiktoken-check
```

An optional second argument points to a cache of pinned downloads. The script verifies the inputs, applies [source.patch](source.patch) to the pinned upstream source and compares it with the preserved patched tree. It builds twice in the digest-pinned manylinux image with networking disabled and compares both base wheel sets with the pinned wheels. Then it applies the metadata repack and runs parity and regression tests using the Lite dependency lock on each ABI. The [fictional publication archive](fixtures/fictional-publication.zip) contains synthetic content and its index for compatibility checks.

[Base provenance](provenance.json) identifies the original source, Rust toolchain, Cargo inputs, image and wheel hashes. [Lite wheel provenance](lite-wheel-provenance.json) identifies the derived wheels and current parity fixtures. See the [native crate inventory](crate-notices.json), [notice inventory](wheel-notice-inventory.json) and [release licensing](../../licensing/inventory.md).
