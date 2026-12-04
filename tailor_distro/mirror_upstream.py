#!/usr/bin/python3
import argparse
import bz2
import gzip
import hashlib
import lzma
import pathlib
import re
import subprocess
import sys
import yaml

from email.parser import Parser
from typing import TextIO, Iterable, Set, Mapping, Any, Optional
from jinja2 import Environment, BaseLoader
from botocore.exceptions import ClientError

from . import aptly_configure, run_command, gpg_import_keys, deb_s3_common_args, deb_s3_list_packages, get_bucket_name


def gpg_receive_keys(upstream_keys: Iterable[str], keyservers: Iterable[str]):
    """ Receive keys for upstream repositories from keyservers """
    for keyserver in keyservers:
        try:
            run_command([
                'gpg', '--no-default-keyring', '--keyring', 'trustedkeys.gpg', '--keyserver', keyserver,
                '--recv-keys', *upstream_keys
            ])
            break
        except subprocess.CalledProcessError:
            pass
    else:
        raise RuntimeError(f"Unable to obtain keys {' '.join(upstream_keys)} from {' '.join(keyservers)}")


def create_mirror(mirror_configurations: Mapping[str, Any], architectures: Iterable[str]) -> Iterable[str]:
    mirrors = []
    for mirror, data in mirror_configurations.items():
        for upstream_distribution in data['distributions']:
            label = f'{mirror}-{upstream_distribution}'
            command = [
                'aptly', 'mirror', 'create', f"-architectures={','.join(architectures)}"
            ]
            try:
                filter_string = (' | '.join(data['filters']))
                command.extend([
                    f"-filter={filter_string}", '-filter-with-deps'
                ])
            except KeyError:
                pass

            command.extend([
                label, data['url'], upstream_distribution, *data['components']
            ])

            run_command(command)
            mirrors.append(label)

    return mirrors


def pull_mirror(mirrors: Iterable[str], version: str):
    snapshots = []
    for mirror in mirrors:
        label = f'mirror-{mirror}-{version}'
        run_command(['aptly', 'mirror', 'update', '-max-tries=5', mirror])
        run_command(['aptly', 'snapshot', 'create', label, 'from', 'mirror', mirror])
        snapshots.append(label)
    return snapshots


def publish_mirror(snapshots: Iterable[str], version: str, architectures: Iterable[str], distribution: str,
                   apt_repo: str, endpoint: str):
    master_label = f'mirror-{version}'
    run_command(['aptly', 'snapshot', 'merge', '-latest', master_label, *snapshots])

    run_command([
        'aptly', 'publish', 'snapshot',
        f"-architectures={','.join(architectures)}",
        f'-distribution={distribution}-mirror', f'-origin={apt_repo}',
        '-force-overwrite', f'-component={distribution}', master_label, endpoint
    ])


def production_mirror_source(release_label: str) -> Optional[str]:
    match = re.fullmatch(r'([0-9]+\.[0-9]+)\.[0-9]+', release_label)
    return f'{match.group(1)}-rc' if match else None


def promotion_in_progress(s3: Any, bucket: str, marker: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=marker)
    except ClientError as error:
        if error.response['Error']['Code'] in ('404', 'NoSuchKey', 'NotFound'):
            return False
        raise
    return True


def mirror_copy_plan(s3: Any, bucket: str, source_label: str,
                     distribution: str) -> tuple[dict[str, str], set[str]]:
    source_root = f'{source_label}/ubuntu/'
    dist_prefix = f'dists/{distribution}-mirror/'
    source_prefix = source_root + dist_prefix

    objects = {}
    paginator = s3.get_paginator('list_objects_v2')
    for page in paginator.paginate(Bucket=bucket, Prefix=source_prefix):
        for obj in page.get('Contents', []):
            objects[obj['Key'][len(source_root):]] = obj['ETag']

    release_key = dist_prefix + 'Release'
    if release_key not in objects:
        raise RuntimeError(f"No {distribution} upstream mirror found for {source_label}; build the RC first")
    for signature in ('InRelease', 'Release.gpg'):
        if dist_prefix + signature not in objects:
            raise RuntimeError(f"Missing {signature} in {source_label} {distribution} upstream mirror")

    def read_object(relative_key: str) -> bytes:
        if relative_key not in objects:
            raise RuntimeError(f"Missing upstream mirror object: {source_root}{relative_key}")
        return s3.get_object(
            Bucket=bucket, Key=source_root + relative_key, IfMatch=objects[relative_key]
        )['Body'].read()

    release_bytes = read_object(release_key)
    signed_release = read_object(dist_prefix + 'InRelease')
    header, separator, signed_body = signed_release.partition(b'\n\n')
    body, signature_marker, _ = signed_body.partition(b'-----BEGIN PGP SIGNATURE-----')
    if not header.startswith(b'-----BEGIN PGP SIGNED MESSAGE-----\n') or not separator or not signature_marker:
        raise RuntimeError(f"Invalid InRelease in {source_label} {distribution} upstream mirror")
    cleartext = b''.join(line[2:] if line.startswith(b'- ') else line for line in body.splitlines(keepends=True))
    if cleartext != release_bytes:
        raise RuntimeError(f"InRelease does not match Release in {source_label} {distribution} upstream mirror")

    release = Parser().parsestr(release_bytes.decode('utf-8'))
    architectures = release.get('Architectures')
    sha256_entries = release.get('SHA256')
    if not architectures or not sha256_entries:
        raise RuntimeError(f"Invalid Release metadata in {source_root}{release_key}")

    checksums = {}
    for line in sha256_entries.splitlines():
        if not line.strip():
            continue
        digest, size, path = line.split()
        if any(part in ('', '.', '..') for part in path.split('/')):
            raise RuntimeError(f"Invalid upstream mirror index path: {path!r}")
        if dist_prefix + path not in objects:
            raise RuntimeError(f"Missing upstream mirror object: {source_root}{dist_prefix}{path}")
        checksums[path] = (digest, int(size))

    def checked_index(path: str) -> bytes:
        index = read_object(dist_prefix + path)
        digest, size = checksums[path]
        if len(index) != size or hashlib.sha256(index).hexdigest() != digest:
            raise RuntimeError(f"Upstream mirror index does not match Release: {source_root}{dist_prefix}{path}")
        return index

    package_files: dict[str, tuple[int, str, Optional[str]]] = {}
    indexes = {}
    for architecture in architectures.split():
        path = f'{distribution}/binary-{architecture}/Packages'
        if path not in checksums:
            raise RuntimeError(f"Missing {path} checksum in {source_root}{release_key}")
        index = checked_index(path)
        indexes[path] = index
        for stanza in re.split(r'\n\s*\n', index.decode('utf-8').strip()):
            if not stanza:
                continue
            fields = Parser().parsestr(stanza)
            for key in ('Filename', 'Size', 'MD5sum', 'SHA256'):
                if len(fields.get_all(key, [])) > 1:
                    raise RuntimeError(f"Duplicate {key} in {source_root}{dist_prefix}{path}")
            if not all(fields.get(key) for key in ('Filename', 'Size', 'SHA256')):
                raise RuntimeError(f"Invalid package stanza in {source_root}{dist_prefix}{path}")
            filename = fields['Filename']
            parts = filename.split('/')
            if len(parts) < 3 or parts[0] != 'pool' or any(part in ('', '.', '..') for part in parts):
                raise RuntimeError(f"Invalid upstream mirror package filename: {filename!r}")
            details = (int(fields['Size']), fields['SHA256'], fields.get('MD5sum'))
            if filename in package_files and package_files[filename] != details:
                raise RuntimeError(f"Conflicting package checksums for {filename}")
            package_files[filename] = details

    for path in checksums:
        match = re.fullmatch(rf'({re.escape(distribution)}/binary-[^/]+/Packages)\.(gz|bz2|xz)', path)
        if match:
            index = checked_index(path)
            if match.group(2) == 'gz':
                uncompressed = gzip.decompress(index)
            elif match.group(2) == 'bz2':
                uncompressed = bz2.decompress(index)
            else:
                uncompressed = lzma.decompress(index)
            if match.group(1) not in indexes or uncompressed != indexes[match.group(1)]:
                raise RuntimeError(f"Compressed index differs from Packages: {source_root}{dist_prefix}{path}")

    if not package_files:
        raise RuntimeError(f"No packages found in {source_label} {distribution} upstream mirror")

    # Pin each object to the version observed while planning the copy.
    for filename, (size, sha256, md5) in package_files.items():
        head = s3.head_object(Bucket=bucket, Key=source_root + filename)
        etag = head['ETag']
        if head['ContentLength'] != size:
            raise RuntimeError(f"Upstream package size does not match index: {source_root}{filename}")
        if not md5 or etag.strip('"') != md5:
            response = s3.get_object(Bucket=bucket, Key=source_root + filename, IfMatch=etag)
            package_body = response['Body']
            digest = hashlib.sha256()
            try:
                while True:
                    chunk = package_body.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            finally:
                package_body.close()
            if digest.hexdigest() != sha256:
                raise RuntimeError(f"Upstream package checksum does not match index: {source_root}{filename}")
        objects[filename] = etag
    return objects, set(package_files)


def copy_mirror(s3: Any, bucket: str, source_label: str, release_label: str, distribution: str,
                marker: str, publish: bool) -> None:
    source_root = f'{source_label}/ubuntu/'
    dest_root = f'{release_label}/ubuntu/'
    dist_prefix = f'dists/{distribution}-mirror/'
    objects, package_files = mirror_copy_plan(s3, bucket, source_label, distribution)
    if not publish:
        print(f"Would promote {source_label} upstream mirror to {release_label} ({distribution})", file=sys.stderr)
        return

    s3.put_object(Bucket=bucket, Key=marker, Body=b'upstream mirror promotion in progress')

    def copy(relative_key: str) -> None:
        s3.copy_object(
            Bucket=bucket, Key=dest_root + relative_key,
            CopySource={'Bucket': bucket, 'Key': source_root + relative_key},
            CopySourceIfMatch=objects[relative_key],
        )

    # Copy packages before their indexes, and release metadata last.
    for filename in sorted(package_files):
        copy(filename)
    release_files = {dist_prefix + 'Release', dist_prefix + 'InRelease', dist_prefix + 'Release.gpg'}
    for relative_key in sorted(key for key in objects if key.startswith(dist_prefix) and key not in release_files):
        copy(relative_key)
    for relative_key in sorted(release_files & objects.keys()):
        copy(relative_key)
    s3.delete_object(Bucket=bucket, Key=marker)
    print(f"Promoted {source_label} upstream mirror to {release_label} ({distribution})", file=sys.stderr)


def mirror_upstream(upstream_template: TextIO, version: str, apt_repo: str, release_label: str, distribution: str,
                    keys: Iterable[pathlib.Path] = [], force_mirror: bool = False, publish: bool = False,
                    mirror_source_label: Optional[str] = None):
    """Create and publish an upstream mirror.
    :param upstream_template: Template containing upstream repository operation.
    :param version: Snapshot version tag.
    :param apt_repo: Repository where to publish packages
    :param release_label: Release label
    :param distribution: Distribution of interest.
    :param keys: (Optional) GPG keys to use while publishing.
    :param force_mirror: (Optional) Force mirror creation even if one already exists.
    :param publish: (Optional) Flag to enable publishing mirror to endpoint.
    :param mirror_source_label: (Optional) Override the RC mirror source for a production release.
    """
    context = {
        'distribution': distribution
    }

    # Check if mirror already exists
    common_args = deb_s3_common_args(apt_repo, 'ubuntu', distribution + "-mirror", release_label)

    # Make sure that we use the correct component (os version)
    common_args.append(f"--component={distribution}")

    source_label = production_mirror_source(release_label)
    if mirror_source_label is not None:
        if not source_label:
            raise ValueError("--mirror-source-label requires an X.Y.Z production release label")
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', mirror_source_label):
            raise ValueError("Invalid mirror source label")
        source_label = mirror_source_label
    if source_label == release_label:
        raise ValueError("Mirror source and destination labels must differ")

    marker = f'{release_label}/ubuntu/.{distribution}-mirror-promotion-in-progress'
    if source_label:
        import boto3
        s3 = boto3.client('s3')
        bucket = get_bucket_name(apt_repo)
        in_progress = promotion_in_progress(s3, bucket, marker)
    else:
        in_progress = False

    if not force_mirror and not in_progress and deb_s3_list_packages(common_args):
        print(f"Found mirror in {apt_repo}, skipping mirror creation.", file=sys.stderr)
        return

    if source_label:
        copy_mirror(s3, bucket, source_label, release_label, distribution, marker, publish)
        return

    # Configure aptly endpoint
    endpoint = aptly_configure(apt_repo, release_label)

    # Import publishing key
    gpg_import_keys(keys)

    # Load configuration from yaml
    upstream_yaml = Environment(loader=BaseLoader()).from_string(upstream_template.read()).render(**context)
    upstream = yaml.safe_load(upstream_yaml)
    print(upstream_yaml, file=sys.stderr)

    # Trust keys from upstream repositories
    upstream_keys: Set[str] = set()

    for _, data in upstream['mirrors'].items():
        try:
            upstream_keys.update(data['keys'])
        except KeyError:
            pass

    if upstream_keys:
        gpg_receive_keys(upstream_keys, upstream['keyservers'])

    # Create upstream mirrors
    mirrors = create_mirror(upstream['mirrors'], upstream['architectures'])

    # Update and snapshot mirrors
    snapshots = pull_mirror(mirrors, version)

    # Merge and publish mirror
    if publish:
        publish_mirror(snapshots, version, upstream['architectures'], distribution, apt_repo, endpoint)


def main():
    parser = argparse.ArgumentParser(description=mirror_upstream.__doc__)
    parser.add_argument('upstream_template', type=argparse.FileType('r'))
    parser.add_argument('--version', type=str, required=True)
    parser.add_argument('--apt-repo', type=str, required=True)
    parser.add_argument('--release-label', type=str, required=True)
    parser.add_argument('--distribution', type=str, required=True)
    parser.add_argument('--keys', type=pathlib.Path, nargs='+')
    parser.add_argument('--force-mirror', action='store_true')
    parser.add_argument('--publish', action='store_true')
    parser.add_argument('--mirror-source-label')
    args = parser.parse_args()

    sys.exit(mirror_upstream(**vars(args)))


if __name__ == '__main__':
    main()
