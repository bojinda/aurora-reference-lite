"""Inspect Python and stage and verify the local dependency environment."""
from hashlib import file_digest
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import runpy
import shutil
from stat import S_ISDIR, S_ISREG
import signal
import site
import subprocess
import sys
import sysconfig
import tempfile
import time

ABIS = {f'cpython-3{minor}-x86_64-linux-gnu': (3, minor) for minor in (12, 13, 14)}
DEPENDENCY_LAYOUT = 'installed-site-packages-v1'


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def host_info():
    try:
        libc = (os.confstr('CS_GNU_LIBC_VERSION') or '').split()
    except (AttributeError, ValueError, OSError):
        libc = []
    release = libc[1] if len(libc) == 2 and libc[0] == 'glibc' else ''
    info = dict(python=platform.python_version(), implementation=sys.implementation.name,
                executable=os.path.realpath(sys.executable), system=sys.platform, platform=platform.machine(), glibc=release)
    abi = sysconfig.get_config_var('SOABI')
    if sys.implementation.name != 'cpython' or sys.version_info[:2] not in ABIS.values() or sys.version_info.releaselevel != 'final':
        info['error'] = 'unsupported_python_version'
    elif sys.platform != 'linux' or info['platform'] != 'x86_64' or abi not in ABIS or not release or tuple(
            map(int, release.split('.'))) < (2, 28):
        info['error'] = 'unsupported_python_platform'
    return info


def run(args, seconds, deadline, error):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError(error)
    try:
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
                              start_new_session=True) as child:
            try:
                output, _ = child.communicate(timeout=min(remaining, seconds))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.communicate()
                raise
            if child.returncode:
                raise ValueError(error)
            return output
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError(error) from None


def create_venv(directory, deadline):
    run([sys.executable, '-I', '-S', '-B', '-m', 'venv', '--without-pip', directory],
        7, deadline, 'venv_unavailable')
    return directory / 'bin/python'


def dependency_sources(info, abi):
    if info.get('dependency_layout') != DEPENDENCY_LAYOUT or abi not in ABIS:
        raise ValueError('dependencies_mismatch')
    selected = {}
    for part in ('common', abi):
        prefix = f'dependencies/{part}/'
        layer = {name[len(prefix):]: name for name in info['files'] if name.startswith(prefix)}
        if not layer or not selected.keys().isdisjoint(layer):
            raise ValueError('dependencies_mismatch')
        selected.update(layer)
    for name in selected:
        path = Path(name)
        if (not name or path.is_absolute() or path.as_posix() != name or '\\' in name
                or any(part.startswith('.') or part == '__pycache__' for part in path.parts)
                or path.suffix in ('.pth', '.pyc', '.pyo')):
            raise ValueError('dependencies_mismatch')
    return selected


def dependency_site(venv, abi):
    major, minor = ABIS[abi]
    return venv / 'lib' / f'python{major}.{minor}' / 'site-packages'


def verify_dependencies(venv, info, abi):
    site_packages = dependency_site(venv, abi)
    expected = dependency_sources(info, abi)
    try:
        config = venv / 'pyvenv.cfg'
        if not S_ISREG(config.lstat().st_mode) or site_packages.resolve(strict=True) != site_packages:
            raise ValueError('dependencies_mismatch')
        system = [value.strip().lower() for key, _, value in
                  (line.partition('=') for line in config.read_text().splitlines())
                  if key.strip().lower() == 'include-system-site-packages']
        if system != ['false'] or not site_packages.is_dir():
            raise ValueError('dependencies_mismatch')
        seen = set()
        for path in site_packages.rglob('*'):
            mode = path.lstat().st_mode
            if S_ISDIR(mode):
                continue
            name = path.relative_to(site_packages).as_posix()
            if not S_ISREG(mode) or name not in expected or digest(path) != info['files'][expected[name]]:
                raise ValueError('dependencies_mismatch')
            seen.add(name)
        if seen != expected.keys():
            raise ValueError('dependencies_mismatch')
    except OSError:
        raise ValueError('dependencies_mismatch') from None


def install_dependencies(python, bundle, info, deadline):
    abi = run([python, '-I', '-S', '-B', '-c', 'import sysconfig; print(sysconfig.get_config_var("SOABI"))'],
              2, deadline, 'venv_unavailable').decode().strip()
    sources = dependency_sources(info, abi)
    site = dependency_site(python.parent.parent, abi)
    try:
        for name, bundled in sources.items():
            if time.monotonic() >= deadline:
                raise ValueError('dependency_install_failed')
            source = bundle / bundled
            if not S_ISREG(source.lstat().st_mode) or digest(source) != info['files'][bundled]:
                raise ValueError('package_integrity')
            target = site / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    except OSError:
        raise ValueError('dependency_install_failed') from None
    verify_dependencies(python.parent.parent, info, abi)


def activate_runtime(release, info):
    venv = release / 'venv'
    if Path(sys.executable) != venv / 'bin/python':
        raise ValueError('environment_mismatch')
    if 'dependency_layout' in info:
        abi = sysconfig.get_config_var('SOABI')
        if 'error' in host_info():
            raise ValueError('environment_mismatch')
        verify_dependencies(venv, info, abi)
    else:
        # A retained wheel release may still supply a compatible environment.
        if (release / 'dependencies').exists():
            raise ValueError('dependencies_mismatch')
    if sys.flags.no_site:
        site.main()
    if Path(sys.prefix) != venv:
        raise ValueError('environment_mismatch')
    installed = {name: version(name) for name in info['dependencies']}
    if installed != info['dependencies']:
        raise ValueError('dependencies_mismatch')
    return installed


def entry_command(script, *args):
    return [sys.executable, '-I', '-S', '-B', Path(__file__).resolve(), 'entry', script, *args]


def checked_entry(name, arguments):
    if name not in ('document_cli.py', 'migration_bundle.py', 'migration_transfer.py', 'usage-recovery'):
        raise ValueError('invalid_operation')
    if name == 'usage-recovery' and not (sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode):
        raise ValueError('environment_mismatch')
    directory = Path(__file__).resolve().parent
    release = directory.parent
    info = json.loads((release / 'release.json').read_bytes())
    if info.get('release') != release.name or 'dependency_layout' not in info:
        raise ValueError('release_mismatch')
    activate_runtime(release, info)
    if name == 'usage-recovery':
        sys.path.insert(0, str(directory))
        from profile_runtime import usage_recovery

        return usage_recovery(arguments)
    script = str(directory / name)
    sys.argv[:] = [script, *arguments]
    runpy.run_path(script, run_name='__main__')


def probe(verify_tools, seconds, bundle=None):
    info = host_info()
    if verify_tools and 'error' not in info:
        os.umask(0o077)
        try:
            with tempfile.TemporaryDirectory(prefix='tcrc-python-check-') as scratch:
                deadline = time.monotonic() + seconds
                python = create_venv(Path(scratch) / 'venv', deadline)
                if bundle is not None:
                    info_path = bundle / 'release.json'
                    install_dependencies(python, bundle, json.loads(info_path.read_bytes()), deadline)
            info['tools'] = 'ready'
        except ValueError as error:
            info['error'] = str(error)
        except OSError:
            info['error'] = 'python_probe_temp_unavailable'
    return info


if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == 'entry':
        checked_entry(sys.argv[2], sys.argv[3:])
    else:
        seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 0
        bundle = Path(sys.argv[2]) if len(sys.argv) == 3 else None
        print(json.dumps(probe(seconds > 0, seconds, bundle)))
