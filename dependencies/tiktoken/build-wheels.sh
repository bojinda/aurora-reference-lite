#!/usr/bin/env bash
set -euo pipefail
umask 022
export SOURCE_DATE_EPOCH=1767225600
export PYTHONHASHSEED=0 PIP_NO_INDEX=1 PIP_DISABLE_PIP_VERSION_CHECK=1
export CARGO_NET_OFFLINE=true CARGO_HOME=/tmp/cargo RUSTFLAGS='--remap-path-prefix=/tmp/build=/usr/src/tiktoken --remap-path-prefix=/work/vendor=/usr/src/vendor'
export CARGO_BUILD_JOBS=4
label=${1:?name of output subdirectory}
mkdir -p /tmp/cargo "/work/wheelhouse/$label"
cat > /tmp/cargo/config.toml <<'CONF'
[source.crates-io]
replace-with = "vendored-sources"
[source.vendored-sources]
directory = "/work/vendor"
CONF
rustc -vV
cargo -V
gcc --version
ldd --version
auditwheel --version
for abi in cp312 cp313 cp314; do
  python="/opt/python/$abi-$abi/bin/python"
  "$python" -V
  "$python" -m venv "/tmp/build-tools-$abi"
  build_python="/tmp/build-tools-$abi/bin/python"
  "$build_python" -m pip install --no-index --require-hashes --find-links /work/inputs/python-build -r /work/inputs/python-build/requirements.lock
  cp -a /work/source/tiktoken-0.12.0 /tmp/build
  cd /tmp/build
  python_lock=$(sha256sum Cargo.lock)
  "$build_python" -m pip wheel --no-build-isolation --no-deps --wheel-dir /tmp/raw .
  test "$(sha256sum Cargo.lock)" = "$python_lock"
  wheel=(/tmp/raw/*"$abi-$abi"*.whl)
  auditwheel show "${wheel[0]}"
  auditwheel repair --plat manylinux_2_28_x86_64 --wheel-dir "/work/wheelhouse/$label" "${wheel[0]}"
  cd /tmp
  "$python" -c 'import shutil; shutil.rmtree("/tmp/build")'
done
sha256sum "/work/wheelhouse/$label/"*.whl
