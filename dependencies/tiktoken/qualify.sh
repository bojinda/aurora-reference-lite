#!/usr/bin/env bash
set -euo pipefail
umask 077
export PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INDEX=1
export PYTHONPATH=/work/aurora/knowledge:/work/aurora/tests
export TCRC_TEST_CHUNKER=/work/aurora/contract-chunker/contract_chunker.py
vocab=/work/inputs/cl100k_base.tiktoken
cp "$vocab" /work/aurora/cl100k_base.tiktoken
/opt/python/cp312-cp312/bin/python -IB /work/repack-lite.py /work/wheelhouse/first /work/wheelhouse/lite
for abi in cp312 cp313 cp314; do
  python="/opt/python/$abi-$abi/bin/python"
  venv="/tmp/qualified-$abi"
  "$python" -V
  "$python" -m venv "$venv"
  py="$venv/bin/python"
  "$py" -IB -m pip install --no-cache-dir --no-index --require-hashes \
    --find-links /work/inputs/runtime-wheels --find-links /work/wheelhouse/lite -r /work/aurora/requirements.lock
  "$py" -IB -m pip check
  "$py" -B /work/fixtures/token-parity.py "$vocab" > "/tmp/$abi-279.json"
  cmp "/tmp/$abi-279.json" /work/fixtures/upstream-baseline.json
  "$py" -B /work/fixtures/compare-runtime.py "$vocab" /work/fixtures/fictional-publication.zip \
    --candidate > "/tmp/$abi-deep.json"
  cmp "/tmp/$abi-deep.json" /work/fixtures/deep-baseline.json
  "$py" -B /work/fixtures/compare-wordpress-requests.py "$vocab" \
    /work/fixtures/fixture-request-bodies.json > "/tmp/$abi-wordpress.json"
  cmp "/tmp/$abi-wordpress.json" /work/fixtures/wordpress-baseline.json
  "$py" -B -m unittest discover -s /work/aurora/tests -v
  printf 'PASS %s parity, index, accounting and regressions on glibc 2.28\n' "$abi"
done
