#!/usr/bin/env bash
set -euo pipefail
umask 077
dependency=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [[ $# -lt 1 || $# -gt 2 ]]; then
  echo "Usage: bash dependencies/tiktoken/rebuild.sh NEW_OUTPUT_DIRECTORY [VERIFIED_INPUT_CACHE]" >&2
  exit 2
fi
mkdir -p "$1"
work=$(cd "$1" && pwd)
if [[ -n "$(ls -A "$work")" ]]; then
  echo "The build output directory must be empty." >&2
  exit 2
fi
mkdir -p "$work/logs"
python3 -B "$dependency/prepare.py" "$work" "${@:2}" | tee "$work/logs/inputs.log"
image=$(cat "$work/image.txt")
docker pull --platform linux/amd64 "$image"

run_offline() {
  docker run --rm --pull=never --platform linux/amd64 --network none \
    --user "$(id -u):$(id -g)" --mount "type=bind,source=$work,target=/work" \
    --tmpfs /tmp:exec,nosuid,nodev,mode=1777,size=2g \
    -e HOME=/tmp -e "PATH=/work/toolchain/bin:/opt/clang/bin:/opt/rh/gcc-toolset-14/root/usr/bin:/opt/_internal/pipx/venvs/auditwheel/bin:/usr/local/bin:/usr/bin:/bin" \
    -e "LD_LIBRARY_PATH=/work/toolchain/lib:/opt/rh/gcc-toolset-14/root/usr/lib64:/opt/rh/gcc-toolset-14/root/usr/lib" \
    "$image" /bin/bash "$@"
}

run_offline /work/build-wheels.sh first | tee "$work/logs/build-first.log"
run_offline /work/build-wheels.sh repeat | tee "$work/logs/build-repeat.log"
for wheel in "$dependency/wheels/"*.whl; do
  filename=${wheel##*/}
  cmp "$work/wheelhouse/first/$filename" "$work/wheelhouse/repeat/$filename"
  cmp "$wheel" "$work/wheelhouse/first/$filename"
done
run_offline /work/qualify.sh 2>&1 | tee "$work/logs/qualification.log"
printf 'Verified the rebuilt tokenizer matches the approved wheels and all compatibility fixtures.\n'
