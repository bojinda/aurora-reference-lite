"""Stage and verify the frozen dependency rebuild inputs in a disposable directory."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import urllib.request

DEPENDENCY = Path(__file__).resolve().parent
REPOSITORY = DEPENDENCY.parents[1]
PROVENANCE = json.loads((DEPENDENCY / "provenance.json").read_bytes())

def digest(path):
    result = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()

def verify(path, expected):
    actual = digest(path)
    if actual != expected:
        raise ValueError(f"Unexpected SHA-256 for {path.name}: {actual} (expected {expected})")

def extract(archive, destination):
    with tarfile.open(archive) as packed:
        packed.extractall(destination, filter="data")

def fetch(item):
    url, expected, output, cache = item
    output.parent.mkdir(parents=True, exist_ok=True)
    cached = cache / output.name if cache is not None else None
    if cached is not None and cached.is_file():
        shutil.copyfile(cached, output)
    else:
        with urllib.request.urlopen(url, timeout=45) as response, output.open("wb") as stream:
            shutil.copyfileobj(response, stream)
    verify(output, expected)
    print(f"Verified {output.name}", flush=True)

def verify_source(staged, work):
    baseline = work / "upstream"
    baseline.mkdir()
    extract(DEPENDENCY / "inputs/tiktoken-0.12.0.tar.gz", baseline)
    source = baseline / "tiktoken-0.12.0"
    subprocess.run(["patch", "--batch", "--fuzz=0", "-p1", "-i", DEPENDENCY / "source.patch"],
                   cwd=source, check=True)
    baseline_files = {
        p.relative_to(source) for p in source.rglob("*")
        if p.is_file() and p.name != "PKG-INFO" and all(
            not part.endswith(".egg-info") for part in p.relative_to(source).parts)
    }
    staged_files = {
        p.relative_to(staged) for p in staged.rglob("*")
        if p.is_file() and p.relative_to(staged).parts[0] != "third-party-notices"
    }
    if baseline_files != staged_files:
        raise ValueError("The preserved source archive has unreviewed file additions or removals")
    for path in sorted(staged_files):
        verify(staged / path, digest(source / path))
    verify(staged / "Cargo.lock", digest(DEPENDENCY / "Cargo.lock"))
    verify(staged / "LICENSE", digest(REPOSITORY / "licensing/notices/python/tiktoken/LICENSE"))
    notices = json.loads((DEPENDENCY / "wheel-notice-inventory.json").read_bytes())
    notice_root = staged / "third-party-notices"
    actual = {p.relative_to(notice_root).as_posix(): digest(p)
              for p in notice_root.rglob("*") if p.is_file()}
    if actual != notices:
        raise ValueError("Native notice inventory changed")

def main():
    work = Path(sys.argv[1]).resolve()
    cache = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None
    for name, expected in PROVENANCE["repo_inputs"].items():
        verify(DEPENDENCY / name, expected)
    lite = json.loads((DEPENDENCY / "lite-wheel-provenance.json").read_bytes())
    for name, expected in lite["qualification_fixture_sha256"].items():
        verify(DEPENDENCY / "fixtures" / name, expected)

    stage = work / "source"
    stage.mkdir()
    extract(DEPENDENCY / "inputs/tiktoken-0.12.0+aurora.1-source.tar.gz", stage)
    staged = stage / "tiktoken-0.12.0"
    (stage / "tiktoken-0.12.0+aurora.1").rename(staged)
    verify_source(staged, work)
    extract(DEPENDENCY / "inputs/cargo-vendor.tar.gz", work)

    validation = json.loads((DEPENDENCY / "validation-inputs.json").read_bytes())
    wheels = {
        name: hashed for hashed, name in
        (line.split() for line in (REPOSITORY / "packaging/siteground/wheels.sha256").read_text().splitlines())
    }
    lite_pins = lite["wheels_sha256"]
    expected_wheels = {name: info["sha256"] for name, info in validation["wheels"].items()}
    if wheels != expected_wheels | lite_pins:
        raise ValueError("Validation wheel list differs from the Aurora lock")
    for name, expected in PROVENANCE["reproducible_wheels_sha256"].items():
        verify(DEPENDENCY / "wheels" / name, expected)

    jobs = []
    compiled = work / "inputs/rust"
    for component in ("rustc", "rust-std", "cargo"):
        name = f"{component}-1.90.0-x86_64-unknown-linux-gnu.tar.xz"
        jobs.append((f"https://static.rust-lang.org/dist/2025-09-18/{name}",
                     PROVENANCE["input_hashes"][f"inputs/{name}"], compiled / name, cache))
    build = work / "inputs/python-build"
    for pin in PROVENANCE["python_build_distributions"].values():
        jobs.append((pin["url"], pin["sha256"], build / pin["filename"], cache))
    runtime = work / "inputs/runtime-wheels"
    for name, info in validation["wheels"].items():
        if wheels[name] != info["sha256"]:
            raise ValueError(f"Runtime pin changed: {name}")
        jobs.append((info["url"], info["sha256"], runtime / name, cache))
    vocabulary = validation["cl100k_base.tiktoken"]
    jobs.append((vocabulary["url"], vocabulary["sha256"], work / "inputs/cl100k_base.tiktoken", cache))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(fetch, jobs))
    (build / "requirements.lock").write_text("".join(
        f'{name}=={pin["version"]} --hash=sha256:{pin["sha256"]}\n'
        for name, pin in sorted(PROVENANCE["python_build_distributions"].items())))
    for archive in sorted(compiled.glob("*.tar.xz")):
        extract(archive, compiled)
        subprocess.run(["bash", compiled / archive.name.removesuffix(".tar.xz") / "install.sh",
                        f"--prefix={work / 'toolchain'}", "--disable-ldconfig"], check=True)

    shutil.copytree(DEPENDENCY / "fixtures", work / "fixtures")
    for name in ("build-wheels.sh", "qualify.sh", "repack-lite.py", "provenance.json"):
        shutil.copyfile(DEPENDENCY / name, work / name)
    for name in ("knowledge", "tests", "contract-chunker"):
        shutil.copytree(REPOSITORY / name, work / "aurora" / name)
    shutil.copyfile(REPOSITORY / "packaging/siteground/requirements.lock", work / "aurora/requirements.lock")
    (work / "image.txt").write_text(PROVENANCE["build_image"]["reference"] + "\n")
    print("Prepared frozen source, Cargo graph, toolchain, notices and fixtures")

if __name__ == "__main__":
    main()
