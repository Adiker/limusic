#!/usr/bin/env python3
"""Verify all package assets before publishing or changing update channels."""
import json
import base64
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from nacl.signing import VerifyKey
from nacl.exceptions import BadSignatureError


def run(*args, check=True):
    return subprocess.run(args, check=check, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def semver(value):
    m = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)(?:-rc\.(\d+))?', value)
    if not m:
        raise ValueError(f'Unsupported version {value!r}')
    a, b, c, rc = m.groups()
    return int(a), int(b), int(c), int(rc is None), int(rc or 0)


def tag_commit(repo, tag):
    """Resolve a lightweight or annotated tag to its commit via GitHub."""
    ref = json.loads(run('gh', 'api', f'repos/{repo}/git/ref/tags/{tag}').stdout)['object']
    for _ in range(8):
        if ref['type'] == 'commit':
            return ref['sha']
        if ref['type'] != 'tag':
            raise ValueError('Release tag does not point to a commit')
        ref = json.loads(run('gh', 'api', f'repos/{repo}/git/tags/{ref["sha"]}').stdout)['object']
    raise ValueError('Too many nested annotated tags')


def validate_assets(tag, assets, manifest):
    version = tag[1:]
    semver(version)
    names = {a['name'] for a in assets if a.get('state') == 'uploaded' and a.get('size', 0) > 0}
    required = {f'limusic_{version}_amd64.AppImage', f'limusic_{version}_amd64.AppImage.sig',
                f'limusic_{version}_x64-setup.exe', f'limusic_{version}_x64-setup.exe.sig',
                f'limusic_{version}_aarch64.dmg', f'limusic_{version}_aarch64.app.tar.gz',
                f'limusic_{version}_aarch64.app.tar.gz.sig', 'latest.json'}
    native = semver(version)[0] >= 2
    if native:
        required |= {'native.json', f'limusic_{version}_amd64.deb'}
    elif '-rc.' not in version:
        required |= {f'limusic_{version}_amd64.deb', f'limusic_{version}_x64_en-US.msi'}
    missing = required - names
    if missing:
        raise ValueError(f'Missing assets: {sorted(missing)}')
    arch = version.replace('-', '')
    if not any(re.fullmatch(rf'limusic-{re.escape(arch)}-\d+-x86_64\.pkg\.tar\.zst', n) for n in names):
        raise ValueError('Missing Arch package')
    if not any(re.fullmatch(rf'limusic-{re.escape(version)}-\d+\.x86_64\.rpm', n) for n in names):
        raise ValueError('Missing RPM package')
    if manifest.get('version') != version:
        raise ValueError('Manifest version does not match tag')
    platforms = manifest.get('platforms', {})
    paths = {'linux-x86_64': f'limusic_{version}_amd64.AppImage',
             'windows-x86_64': f'limusic_{version}_x64-setup.exe',
             'darwin-aarch64': f'limusic_{version}_aarch64.app.tar.gz'}
    if native:
        suffix = {'linux-x86_64': 'appimage', 'windows-x86_64': 'nsis', 'darwin-aarch64': 'app'}
        paths = {f'{key}-{suffix[key]}': name for key, name in paths.items()}
    if set(platforms) != set(paths):
        raise ValueError('Updater manifest must include all three platforms')
    repo = os.environ['GITHUB_REPOSITORY']
    for platform, asset in paths.items():
        value = platforms[platform]
        if value.get('url') != f'https://github.com/{repo}/releases/download/{tag}/{asset}' or not value.get('signature'):
            raise ValueError(f'Invalid updater entry for {platform}')


def verify_signature(public_key, asset_path, signature_text):
    """Verify Tauri's encoded minisign signature, including its trusted comment."""
    public = base64.b64decode(public_key, validate=True).decode().splitlines()
    key = base64.b64decode(public[1], validate=True)
    lines = base64.b64decode(signature_text.strip(), validate=True).decode().splitlines()
    signature = base64.b64decode(lines[1], validate=True)
    comment = lines[2]
    global_signature = base64.b64decode(lines[3], validate=True)
    if len(key) != 42 or len(signature) != 74 or key[2:10] != signature[2:10]:
        raise ValueError('Updater signature does not match the configured key')
    if signature[:2] != b'ED' or not comment.startswith('trusted comment: '):
        raise ValueError('Unsupported updater signature format')
    digest = hashlib.blake2b(digest_size=64)
    with open(asset_path, 'rb') as asset:
        for chunk in iter(lambda: asset.read(1024 * 1024), b''):
            digest.update(chunk)
    verifier = VerifyKey(key[10:])
    try:
        verifier.verify(digest.digest(), signature[10:])
        verifier.verify(signature[10:] + comment.removeprefix('trusted comment: ').encode(), global_signature)
    except BadSignatureError as error:
        raise ValueError('Updater signature failed cryptographic verification') from error


def main():
    repo, tag, sha = (os.environ[k] for k in ('GITHUB_REPOSITORY', 'RELEASE_TAG', 'RELEASE_SHA'))
    if tag_commit(repo, tag) != sha:
        raise RuntimeError('Release tag no longer points to the reviewed merge commit')
    data = json.loads(run('gh', 'release', 'view', tag, '--repo', repo, '--json', 'isDraft,isPrerelease,assets').stdout)
    if data['isPrerelease'] != ('-rc.' in tag):
        raise RuntimeError('Release has the wrong channel')
    with tempfile.TemporaryDirectory() as d:
        run('gh', 'release', 'download', tag, '--repo', repo, '--pattern', 'native.json', '--dir', d)
        # Native builds have a separate channel. Preserve the final classic manifest verbatim.
        for ref, folder in [(tag, 'release'), ('v1.6.0', 'classic')]:
            run('gh', 'release', 'download', ref, '--repo', repo, '--pattern', 'latest.json',
                '--dir', str(Path(d, folder)))
        if Path(d, 'release/latest.json').read_bytes() != Path(d, 'classic/latest.json').read_bytes():
            raise RuntimeError('Classic update manifest changed')
        Path(d, 'native.json').rename(Path(d, 'latest.json'))
        manifest = json.loads(Path(d, 'latest.json').read_text())
        validate_assets(tag, data['assets'], manifest)
        run('gh', 'release', 'download', tag, '--repo', repo, '--pattern', '*.sig', '--dir', d)
        source = run('git', 'show', f'{sha}:native/src/update.rs').stdout
        match = re.search(r'^const PUBKEY: &str = "([^"]+)";$', source, re.MULTILINE)
        if not match:
            raise RuntimeError('No native updater public key')
        public_key = match.group(1)
        for entry in manifest['platforms'].values():
            name = entry['url'].rsplit('/', 1)[-1]
            signature = Path(d, name + '.sig').read_text().strip()
            if signature != entry['signature'].strip():
                raise RuntimeError('Updater manifest signature does not match its asset')
            run('gh', 'release', 'download', tag, '--repo', repo, '--pattern', name, '--dir', d)
            verify_signature(public_key, Path(d, name), signature)
        native = run('gh', 'release', 'view', 'native', '--repo', repo, '--json', 'isDraft,isPrerelease,assets', check=False)
        if native.returncode:
            if 'release not found' not in native.stderr.lower():
                raise RuntimeError(f'Cannot inspect native pointer: {native.stderr}')
            run('gh', 'release', 'create', 'native', '--repo', repo, '--target', sha,
                '--prerelease', '--latest=false', '--title', 'Native update channel',
                '--notes', 'Updater manifest for the latest complete fork release.')
            native_info = {'assets': [], 'isDraft': False, 'isPrerelease': True}
        else:
            native_info = json.loads(native.stdout)
        if native_info['isDraft'] or not native_info['isPrerelease']:
            raise RuntimeError('Beta pointer is not a published prerelease')
        native_version = None
        if any(a['name'] == 'latest.json' for a in native_info['assets']):
            Path(d, 'native').mkdir()
            run('gh', 'release', 'download', 'native', '--repo', repo, '--pattern', 'latest.json', '--dir', str(Path(d, 'native')))
            native_version = json.loads(Path(d, 'native', 'latest.json').read_text())['version']
        # Publishing happens only after every build and manifest check succeeded. Do not move the
        # native pointer backwards on a retry of an older release.
        if data['isDraft']:
            run('gh', 'release', 'edit', tag, '--repo', repo, '--draft=false', '--latest=false')
        if '-rc.' not in tag:
            latest = run('gh', 'release', 'view', '--repo', repo, '--json', 'tagName', check=False)
            if latest.returncode and 'release not found' not in latest.stderr.lower():
                raise RuntimeError(f'Cannot inspect latest stable release: {latest.stderr}')
            latest_tag = json.loads(latest.stdout)['tagName'] if latest.returncode == 0 else None
            if not latest_tag or semver(tag[1:]) >= semver(latest_tag[1:]):
                run('gh', 'release', 'edit', tag, '--repo', repo, '--latest')
        if not native_version or semver(tag[1:]) >= semver(native_version):
            run('gh', 'release', 'upload', 'native', str(Path(d, 'latest.json')), '--repo', repo, '--clobber')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as e:
        print(f'::error::{e}', file=sys.stderr)
        if isinstance(e, subprocess.CalledProcessError):
            print(e.stderr, file=sys.stderr)
        sys.exit(1)
