import gzip
import hashlib
import io

import pytest
from botocore.exceptions import ClientError

from tailor_distro.mirror_upstream import copy_mirror, mirror_upstream, production_mirror_source


BUCKET = 'example-bucket'
SOURCE = '26.1-rc/ubuntu/'
DEST = '26.1.2/ubuntu/'
DIST = 'dists/jammy-mirror/'
MARKER = DEST + '.jammy-mirror-promotion-in-progress'
PACKAGE = 'pool/jammy/e/example/example.deb'


class FakeS3:
    def __init__(self, objects):
        self.objects = dict(objects)
        self.copies = []
        self.fail_key = None

    @staticmethod
    def etag(data):
        return hashlib.md5(data).hexdigest()

    def get_paginator(self, operation):
        assert operation == 'list_objects_v2'
        return self

    def paginate(self, Bucket, Prefix):
        assert Bucket == BUCKET
        yield {'Contents': [
            {'Key': key, 'ETag': self.etag(value)}
            for key, value in self.objects.items() if key.startswith(Prefix)
        ]}

    def head_object(self, Bucket, Key):
        assert Bucket == BUCKET
        if Key not in self.objects:
            raise ClientError({'Error': {'Code': '404', 'Message': 'Not found'}}, 'HeadObject')
        return {'ETag': self.etag(self.objects[Key]), 'ContentLength': len(self.objects[Key])}

    def get_object(self, Bucket, Key, IfMatch):
        assert self.head_object(Bucket, Key)['ETag'] == IfMatch
        return {'Body': io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body):
        assert Bucket == BUCKET
        self.objects[Key] = Body

    def copy_object(self, Bucket, Key, CopySource, CopySourceIfMatch):
        assert CopySource['Bucket'] == Bucket == BUCKET
        source = CopySource['Key']
        assert self.head_object(Bucket, source)['ETag'] == CopySourceIfMatch
        if Key == self.fail_key:
            raise RuntimeError('copy failed')
        self.objects[Key] = self.objects[source]
        self.copies.append((source, Key))

    def delete_object(self, Bucket, Key):
        assert Bucket == BUCKET
        del self.objects[Key]


def source_objects():
    package = b'upstream package'
    index = (
        f'Package: example\nFilename: {PACKAGE}\nSize: {len(package)}\n'
        f'MD5sum: {hashlib.md5(package).hexdigest()}\nSHA256: {hashlib.sha256(package).hexdigest()}\n\n'
    ).encode()
    compressed = gzip.compress(index, mtime=0)
    index_path = 'jammy/binary-amd64/Packages'
    release = (
        'Architectures: amd64\nComponents: jammy\nSHA256:\n'
        f' {hashlib.sha256(index).hexdigest()} {len(index)} {index_path}\n'
        f' {hashlib.sha256(compressed).hexdigest()} {len(compressed)} {index_path}.gz\n'
    ).encode()
    return {
        SOURCE + DIST + 'Release': release,
        SOURCE + DIST + 'Release.gpg': b'signature',
        SOURCE + DIST + 'InRelease': (
            b'-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n' + release +
            b'-----BEGIN PGP SIGNATURE-----\nsignature\n'
        ),
        SOURCE + DIST + index_path: index,
        SOURCE + DIST + index_path + '.gz': compressed,
        SOURCE + PACKAGE: package,
        SOURCE + 'pool/jammy/l/lo/locus-built.deb': b'not upstream',
        SOURCE + 'dists/jammy/main/binary-amd64/Packages': b'built package index',
    }


def run_mirror(monkeypatch, s3, label='26.1.2', publish=True, force=False, source=None, packages=()):
    monkeypatch.setattr('boto3.client', lambda service: s3)
    monkeypatch.setattr('tailor_distro.mirror_upstream.deb_s3_list_packages', lambda args: packages)
    mirror_upstream(
        io.StringIO(''), 'timestamp', 's3://' + BUCKET, label, 'jammy',
        force_mirror=force, publish=publish, mirror_source_label=source,
    )


@pytest.mark.parametrize(('label', 'source'), [
    ('26.1.2', '26.1-rc'), ('26.1.0', '26.1-rc'), ('26.1-rc', None),
    ('26.1.2-rc', None), ('hotdog', None), ('feature-26.1.2', None), ('26.1.2.3', None),
])
def test_production_mirror_source(label, source):
    assert production_mirror_source(label) == source


def test_promotes_only_upstream_mirror(monkeypatch):
    s3 = FakeS3(source_objects())
    run_mirror(monkeypatch, s3)
    assert DEST + PACKAGE in s3.objects
    assert DEST + 'pool/jammy/l/lo/locus-built.deb' not in s3.objects
    assert DEST + 'dists/jammy/main/binary-amd64/Packages' not in s3.objects
    assert MARKER not in s3.objects
    for key, value in source_objects().items():
        if key.startswith(SOURCE + DIST) or key == SOURCE + PACKAGE:
            assert s3.objects[DEST + key[len(SOURCE):]] == value
    assert s3.copies[0] == (SOURCE + PACKAGE, DEST + PACKAGE)
    assert all('/Release' in dest or dest.endswith('/InRelease') for _, dest in s3.copies[-3:])


def test_missing_or_inconsistent_source_fails_before_writes(monkeypatch):
    s3 = FakeS3({})
    with pytest.raises(RuntimeError, match='build the RC first'):
        run_mirror(monkeypatch, s3)
    assert not s3.objects

    s3 = FakeS3(source_objects())
    s3.objects[SOURCE + DIST + 'jammy/binary-amd64/Packages.gz'] = b'changed'
    with pytest.raises(RuntimeError, match='does not match Release'):
        run_mirror(monkeypatch, s3)
    assert not any(key.startswith(DEST) for key in s3.objects)

    s3 = FakeS3(source_objects())
    s3.objects[SOURCE + DIST + 'InRelease'] = s3.objects[SOURCE + DIST + 'InRelease'].replace(
        b'Architectures: amd64', b'Architectures: arm64'
    )
    with pytest.raises(RuntimeError, match='InRelease does not match Release'):
        run_mirror(monkeypatch, s3)
    assert not any(key.startswith(DEST) for key in s3.objects)

    s3 = FakeS3(source_objects())
    s3.objects[SOURCE + PACKAGE] = b'upstream packagE'
    with pytest.raises(RuntimeError, match='package checksum does not match'):
        run_mirror(monkeypatch, s3)
    assert not any(key.startswith(DEST) for key in s3.objects)

    s3 = FakeS3(source_objects())
    del s3.objects[SOURCE + PACKAGE]
    with pytest.raises(ClientError, match='Not found'):
        run_mirror(monkeypatch, s3)
    assert not any(key.startswith(DEST) for key in s3.objects)


def test_dry_run_and_existing_mirror_do_not_write(monkeypatch):
    s3 = FakeS3(source_objects())
    run_mirror(monkeypatch, s3, publish=False)
    assert not any(key.startswith(DEST) for key in s3.objects)
    run_mirror(monkeypatch, s3, packages=['already published'])
    assert not any(key.startswith(DEST) for key in s3.objects)


def test_multipart_etag_uses_package_sha256(monkeypatch):
    class MultipartS3(FakeS3):
        @staticmethod
        def etag(data):
            return FakeS3.etag(data) + '-2'

    s3 = MultipartS3(source_objects())
    run_mirror(monkeypatch, s3)
    assert s3.objects[DEST + PACKAGE] == b'upstream package'


def test_failed_promotion_is_retried_even_if_destination_has_packages(monkeypatch):
    s3 = FakeS3(source_objects())
    s3.fail_key = DEST + DIST + 'Release.gpg'
    with pytest.raises(RuntimeError, match='copy failed'):
        run_mirror(monkeypatch, s3)
    assert MARKER in s3.objects
    s3.fail_key = None
    run_mirror(monkeypatch, s3, packages=['partial mirror'])
    assert MARKER not in s3.objects
    assert s3.objects[DEST + DIST + 'Release.gpg'] == b'signature'


def test_force_and_source_override(monkeypatch):
    objects = {key.replace('26.1-rc/', 'custom-rc/'): value for key, value in source_objects().items()}
    s3 = FakeS3(objects)
    run_mirror(monkeypatch, s3, force=True, source='custom-rc', packages=['already published'])
    assert s3.objects[DEST + PACKAGE] == b'upstream package'
    assert all(source.startswith('custom-rc/ubuntu/') for source, _ in s3.copies)
    with pytest.raises(ValueError, match='requires an X.Y.Z'):
        run_mirror(monkeypatch, s3, label='hotdog', source='custom-rc')


def test_candidate_still_mirrors_upstream(monkeypatch):
    calls = []
    monkeypatch.setattr('tailor_distro.mirror_upstream.deb_s3_list_packages', lambda args: [])
    monkeypatch.setattr('tailor_distro.mirror_upstream.aptly_configure', lambda *args: 'endpoint')
    monkeypatch.setattr('tailor_distro.mirror_upstream.gpg_import_keys', lambda keys: None)
    monkeypatch.setattr('tailor_distro.mirror_upstream.create_mirror', lambda mirrors, arch: ['source'])
    monkeypatch.setattr('tailor_distro.mirror_upstream.pull_mirror',
                        lambda mirrors, version: calls.append((mirrors, version)) or ['snapshot'])
    monkeypatch.setattr('tailor_distro.mirror_upstream.publish_mirror',
                        lambda *args: calls.append(args))
    template = io.StringIO('architectures: [amd64]\nmirrors: {}\n')
    mirror_upstream(template, 'timestamp', 's3://' + BUCKET, '26.1-rc', 'jammy', publish=True)
    assert calls == [
        (['source'], 'timestamp'),
        (['snapshot'], 'timestamp', ['amd64'], 'jammy', 's3://' + BUCKET, 'endpoint'),
    ]


def test_rejects_unsafe_package_filename():
    objects = source_objects()
    index = b'Package: bad\nFilename: pool/../other.deb\nSize: 1\nSHA256: test\n\n'
    index_path = 'jammy/binary-amd64/Packages'
    objects[SOURCE + DIST + index_path] = index
    objects[SOURCE + DIST + 'Release'] = (
        f'Architectures: amd64\nSHA256:\n {hashlib.sha256(index).hexdigest()} {len(index)} {index_path}\n'
    ).encode()
    objects[SOURCE + DIST + 'InRelease'] = (
        b'-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n' + objects[SOURCE + DIST + 'Release'] +
        b'-----BEGIN PGP SIGNATURE-----\nsignature\n'
    )
    s3 = FakeS3(objects)
    with pytest.raises(RuntimeError, match='Invalid upstream mirror package filename'):
        copy_mirror(s3, BUCKET, '26.1-rc', '26.1.2', 'jammy', MARKER, True)
    assert MARKER not in s3.objects
