# Reproduce Aurora Reference Lite 0.9.30

Build on Linux x86-64 with glibc using final CPython 3.12, 3.13 and 3.14 with venv and pip available. To reproduce the exact ZIP bytes, use CPython 3.12.12 with zlib 1.2.11 as the driver, and stage dependencies with CPython 3.12.12, 3.13.18 and 3.14.10. The ZIP build is offline.

The [versioned source archive and release checksums](https://github.com/bojinda/aurora-reference-lite/releases/tag/v0.9.30) pair the source archive with the install ZIP and package inventory. Verify the downloaded archive against the published `SHA256SUMS`. If using the repository checkout directly, obtain `build-inputs/cl100k_base.tiktoken` from the source archive or from the [OpenAI encoding URL](https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken). The builder independently verifies its SHA-256 and the hashes of all wheel inputs.

Run from the extracted archive or the v0.9.30 checkout. Set the three interpreter paths before building.

```sh
: "${PY312:?set the path to CPython 3.12}"
: "${PY313:?set the path to CPython 3.13}"
: "${PY314:?set the path to CPython 3.14}"
sha256sum -c SOURCE-SHA256SUMS
mkdir -p out
"$PY312" -IB scripts/build-siteground-zip.py \
  --chunker contract-chunker/contract_chunker.py \
  --chunker-license contract-chunker/contract-chunker-LICENSE.txt \
  --tokenizer build-inputs/cl100k_base.tiktoken \
  --wheels build-inputs/wheels \
  --python "$PY312" "$PY313" "$PY314" \
  --output out/aurora-reference-0.9.30.zip \
  --inventory out/aurora-reference-0.9.30-inventory.json
(cd out && sha256sum aurora-reference-0.9.30.zip aurora-reference-0.9.30-inventory.json)
```

Compare both output hashes against the release checksums. The build repacks the three hash-pinned Tiktoken wheels in scratch, verifies the derived wheel hashes, and then lets pip resolve the full lock offline for each ABI. The install ZIP contains the common files and three ABI layers as ordinary files. The host selects one layer during setup.

The [Tiktoken build guide](dependencies/tiktoken/README.md) covers rebuilding the base wheels from patched source, the Cargo lock and the vendored crates. The [licensing inventory](licensing/inventory.md) links the other dependency source pins and notices. Their pinned source tarballs are in `upstream-source/`.
