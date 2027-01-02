#!/usr/bin/env python3
"""Assemble the GitHub Pages site while preserving both testing and dev feeds.

actions/deploy-pages replaces the published Pages site atomically on every run.
When packages.yml publishes testing/aarch64/ or packages-dev.yml publishes
dev/aarch64/, this helper preserves the sibling feed by downloading its newest
non-draft GitHub Release, verifying its GPG-signed manifest.json and package
digests against keys/aurora-alarm.asc and keys/fingerprint.txt, and rendering
index pages for both feeds.
"""
import argparse
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHANNELS = {
    'testing': {
        'repo_name': 'omarchy-aurora',
        'tag_re': re.compile(r'^testing-[0-9]{8}\.[0-9]+$'),
        'title': 'Omarchy Aurora packages',
        'subtitle': 'Signed desktop packages on the shared Aurora ALARM hardware stack.',
        'feed_label': 'Development feed',
        'root_link': 'Signed testing package feed (4.6.x)',
    },
    'dev': {
        'repo_name': 'omarchy-aurora-dev',
        'tag_re': re.compile(r'^dev-[0-9]{8}\.[0-9]+$'),
        'title': 'Omarchy Aurora dev packages',
        'subtitle': 'Opt-in Aurora-patched Omarchy dev packages tracking upstream quattro.',
        'feed_label': 'Dev feed',
        'root_link': 'Signed dev package feed (quattro)',
    },
}


def select_latest_release(releases, channel):
    """Return the newest non-draft release matching `channel`'s tag pattern, or None."""
    tag_re = CHANNELS[channel]['tag_re']
    candidates = [
        release for release in releases
        if not release.get('draft') and tag_re.fullmatch(release.get('tag_name') or '')
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda r: r.get('published_at') or r.get('created_at') or '', reverse=True)
    return candidates[0]


def verify_feed_directory(directory, channel, repo_root=ROOT):
    """Verify GPG signature, signer identity, package hashes and repo DB presence."""
    directory = Path(directory)
    repo_root = Path(repo_root)
    manifest_path = directory / 'manifest.json'
    sig_path = directory / 'manifest.json.sig'
    if not manifest_path.is_file() or not sig_path.is_file():
        raise ValueError(f'{directory}: missing manifest.json or manifest.json.sig')
    with tempfile.TemporaryDirectory(prefix='omarchy-pages-trust-') as tmp:
        home = Path(tmp) / 'gnupg'
        home.mkdir(mode=0o700)
        subprocess.run(
            ['gpg', '--homedir', str(home), '--batch', '--import',
             str(repo_root / 'keys/aurora-alarm.asc')],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
        )
        subprocess.run(
            ['gpg', '--homedir', str(home), '--batch', '--verify',
             str(sig_path), str(manifest_path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
        )
    manifest = json.loads(manifest_path.read_text())
    expected_fpr = (repo_root / 'keys/fingerprint.txt').read_text().strip()
    if manifest.get('signing_key') != expected_fpr or manifest.get('dry_run'):
        raise ValueError(f'{directory}: manifest signer does not match Aurora trust')
    if manifest.get('channel') != channel:
        raise ValueError(f"{directory}: manifest channel {manifest.get('channel')!r} != {channel!r}")
    repo_name = CHANNELS[channel]['repo_name']
    for required in (f'{repo_name}.db', f'{repo_name}.db.sig', 'aurora-alarm.asc'):
        if not (directory / required).is_file():
            raise ValueError(f'{directory}: missing required repository file {required}')
    packages = manifest.get('packages')
    if not isinstance(packages, list) or not packages:
        raise ValueError(f'{directory}: manifest has no packages')
    for entry in packages:
        filename = entry['filename']
        pkg = directory / filename
        if not pkg.is_file() or not (directory / (filename + '.sig')).is_file():
            raise ValueError(f'{directory}: missing package or signature for {filename}')
        with pkg.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest != entry['sha256']:
            raise ValueError(f'{directory}: sha256 mismatch for {filename}')
    return manifest


def render_feed_index(root, channel, tag):
    """Render index.html inside `root` from its manifest.json."""
    meta = CHANNELS[channel]
    repo_name = meta['repo_name']
    manifest = json.loads((root / 'manifest.json').read_text())
    rows = ''.join(
        '<tr><td>' + html.escape(p['name']) + '</td><td><a href="'
        + html.escape(p['filename'], quote=True) + '">' + html.escape(p['filename'])
        + '</a></td><td><a href="' + html.escape(p['filename'] + '.sig', quote=True)
        + '">Signature</a></td></tr>'
        for p in manifest['packages']
    )
    page = (
        '<!doctype html><meta charset="utf-8"><title>' + html.escape(meta['title']) + '</title>\n'
        '<style>body{font:16px system-ui;max-width:1000px;margin:48px auto;padding:0 24px}'
        'table{border-collapse:collapse}td{padding:10px;border-bottom:1px solid #aaa}'
        'a{overflow-wrap:anywhere}</style>\n'
        '<h1>' + html.escape(meta['title']) + '</h1>'
        '<p>' + html.escape(meta['subtitle']) + ' ' + html.escape(meta['feed_label']) + ': '
        + html.escape(tag) + '.</p>\n'
        '<table><tr><th>Package</th><th>Download</th><th>Verification</th></tr>' + rows + '</table>\n'
        '<p><a href="manifest.json">Package manifest</a> · '
        '<a href="manifest.json.sig">Manifest signature</a> · '
        '<a href="aurora-alarm.asc">Public key</a> · '
        '<a href="' + html.escape(repo_name + '.db', quote=True) + '">Pacman database</a> · '
        '<a href="' + html.escape(repo_name + '.db.sig', quote=True) + '">Database signature</a></p>\n'
        '<p>Signing fingerprint: <code>' + html.escape(manifest['signing_key']) + '</code></p>\n'
        '<p><a href="https://github.com/aurora-silicon/omarchy-aurora">Source and image status</a></p>'
    )
    (root / 'index.html').write_text(page + '\n')


def render_root_index(output, populated_channels):
    """Render top-level site/index.html linking every populated feed."""
    links = []
    for channel in ('testing', 'dev'):
        if channel in populated_channels:
            links.append(
                f'<a href="{channel}/aarch64/">{html.escape(CHANNELS[channel]["root_link"])}</a>'
            )
    links.append('<a href="https://github.com/aurora-silicon/omarchy-aurora">Source and image status</a>')
    (output / 'index.html').write_text(
        '<!doctype html><meta charset="utf-8"><title>Omarchy Aurora</title>'
        '<h1>Omarchy Aurora</h1><p>' + ' · '.join(links) + '</p>\n'
    )


def fetch_releases(repository, channel=None):
    """Fetch GitHub Releases, paginating until a matching release is found or pages end."""
    collected = []
    for page in range(1, 21):
        raw = subprocess.check_output(
            ['gh', 'api', f'repos/{repository}/releases?per_page=100&page={page}'],
            text=True,
        )
        batch = json.loads(raw)
        if not batch:
            break
        collected.extend(batch)
        if channel and select_latest_release(collected, channel) is not None:
            break
        if len(batch) < 100:
            break
    return collected


def download_release_assets(repository, tag, dest):
    dest.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ['gh', 'release', 'download', tag, '--repo', repository, '--dir', str(dest)],
        check=True,
    )


def assemble(output, primary_channel, primary_dir, primary_tag, repository=None,
             sibling_dir=None, sibling_tag=None, repo_root=ROOT,
             releases_fn=fetch_releases, download_fn=download_release_assets,
             verify_sibling=True):
    """Assemble `output` with primary feed and verified sibling feed if published."""
    if primary_channel not in CHANNELS:
        raise ValueError(f'unknown channel: {primary_channel!r}')
    sibling_channel = 'dev' if primary_channel == 'testing' else 'testing'
    output = Path(output)
    primary_dest = output / primary_channel / 'aarch64'
    primary_dest.mkdir(parents=True, exist_ok=True)
    for item in Path(primary_dir).iterdir():
        if item.is_file():
            shutil.copyfile(item, primary_dest / item.name)
    render_feed_index(primary_dest, primary_channel, primary_tag)
    populated = {primary_channel}

    resolved_sibling_tag = sibling_tag
    sibling_dest = output / sibling_channel / 'aarch64'
    if sibling_dir is not None:
        if not resolved_sibling_tag:
            raise ValueError('--sibling-tag is required with --sibling-dir')
        sibling_dest.mkdir(parents=True, exist_ok=True)
        for item in Path(sibling_dir).iterdir():
            if item.is_file():
                shutil.copyfile(item, sibling_dest / item.name)
        if verify_sibling:
            verify_feed_directory(sibling_dest, sibling_channel, repo_root=repo_root)
        render_feed_index(sibling_dest, sibling_channel, resolved_sibling_tag)
        populated.add(sibling_channel)
    elif repository:
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
            raise ValueError(f'unexpected repository: {repository!r}')
        releases = (
            releases_fn(repository, sibling_channel)
            if releases_fn is fetch_releases
            else releases_fn(repository)
        )
        sibling_release = select_latest_release(releases, sibling_channel)
        if sibling_release is not None:
            resolved_sibling_tag = sibling_release['tag_name']
            download_fn(repository, resolved_sibling_tag, sibling_dest)
            if verify_sibling:
                verify_feed_directory(sibling_dest, sibling_channel, repo_root=repo_root)
            render_feed_index(sibling_dest, sibling_channel, resolved_sibling_tag)
            populated.add(sibling_channel)

    render_root_index(output, populated)
    return populated, resolved_sibling_tag


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--primary-channel', choices=tuple(CHANNELS), required=True)
    parser.add_argument('--primary-dir', type=Path, required=True)
    parser.add_argument('--primary-tag', required=True)
    parser.add_argument('--repository', default=None,
                        help='GitHub owner/repo to fetch the latest sibling release from')
    parser.add_argument('--sibling-dir', type=Path, default=None)
    parser.add_argument('--sibling-tag', default=None)
    args = parser.parse_args(argv)
    populated, sibling_tag = assemble(
        args.output, args.primary_channel, args.primary_dir, args.primary_tag,
        repository=args.repository, sibling_dir=args.sibling_dir, sibling_tag=args.sibling_tag,
    )
    sibling = 'dev' if args.primary_channel == 'testing' else 'testing'
    if sibling in populated:
        print(f'Assembled GitHub Pages site: {args.primary_channel} ({args.primary_tag}) + {sibling} ({sibling_tag})')
    else:
        print(f'Assembled GitHub Pages site: {args.primary_channel} ({args.primary_tag}); no {sibling} release published yet')


if __name__ == '__main__':
    main()
