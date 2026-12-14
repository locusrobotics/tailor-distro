import pathlib

from datetime import datetime
from unittest import mock

from tailor_distro.publish_packages import (
    PackageEntry, build_deletion_list, build_publish_plan, publish_packages, version_date_format,
)
from tailor_distro import aptly_remove_packages, parse_deb_package_entry, s3_list_published_packages

packages = [
    PackageEntry(name='package-1', version='1.0.0-20180101.100000+gitaaaa', arch='amd64'),
    PackageEntry(name='package-1', version='1.0.0-20180102.100000+gitbbbb', arch='amd64'),
    PackageEntry(name='package-1', version='1.0.0-20180102.200000+gitcccc', arch='amd64'),
    PackageEntry(name='package-1', version='1.0.0-20180103.100000+gitdddd', arch='amd64'),
    PackageEntry(name='package-1', version='1.0.0-20180103.230000+giteeee', arch='amd64'),

    PackageEntry(name='package-2', version='1.0.0-20180102.100000+gitffff', arch='amd64'),
    PackageEntry(name='package-2', version='1.0.0-20180102.200000+git1111', arch='amd64'),
    PackageEntry(name='package-2', version='1.0.0-20180103.100000+git2222', arch='amd64'),
    PackageEntry(name='package-2', version='1.0.0-20180103.230000+git3333', arch='amd64'),
]

keep_last_two_num = {
    PackageEntry(name='package-1', version='1.0.0-20180101.100000+gitaaaa', arch='amd64'),
    PackageEntry(name='package-1', version='1.0.0-20180102.100000+gitbbbb', arch='amd64'),
    PackageEntry(name='package-1', version='1.0.0-20180102.200000+gitcccc', arch='amd64'),

    PackageEntry(name='package-2', version='1.0.0-20180102.100000+gitffff', arch='amd64'),
    PackageEntry(name='package-2', version='1.0.0-20180102.200000+git1111', arch='amd64'),
}

keep_last_two_days = {
    PackageEntry(name='package-1', version='1.0.0-20180101.100000+gitaaaa', arch='amd64'),
    PackageEntry(name='package-1', version='1.0.0-20180102.100000+gitbbbb', arch='amd64'),

    PackageEntry(name='package-2', version='1.0.0-20180102.100000+gitffff', arch='amd64'),
}


from_date = datetime.strptime('20180102.200000', version_date_format)


def test_num_to_keep():
    assert build_deletion_list(packages, num_to_keep=2) == keep_last_two_num


def test_num_to_keep_uses_debian_version_order():
    older = PackageEntry('conveyor-localization', '0.16.9-20261203.220158+src9e45b4f', 'amd64')
    newer = PackageEntry('conveyor-localization', '0.16.10-20261204.100524+src8c91774', 'amd64')

    assert build_deletion_list([older, newer], num_to_keep=1) == {older}


def test_date_to_keep():
    assert build_deletion_list(packages, date_to_keep=from_date) == keep_last_two_days


def test_num_date_to_keep():
    assert build_deletion_list(packages, date_to_keep=from_date, num_to_keep=2) == \
        keep_last_two_num | keep_last_two_days


def test_date_to_keep_skips_non_timestamp_versions():
    packages_with_plain_version = packages + [
        PackageEntry(name='package-3', version='0.0.1-0', arch='amd64'),
        PackageEntry(name='package-3', version='0.0.2-0', arch='amd64'),
    ]

    assert build_deletion_list(
        packages_with_plain_version,
        date_to_keep=from_date,
    ) == keep_last_two_days


def test_date_to_keep_supports_epoch_versions():
    epoch_packages = [
        PackageEntry(name='package-4', version='1:1.0.0-20180101.100000+gitabcd123', arch='amd64'),
        PackageEntry(name='package-4', version='1:1.0.0-20180103.100000+gitabcd123', arch='amd64'),
    ]

    assert build_deletion_list(
        epoch_packages,
        date_to_keep=from_date,
    ) == {
        PackageEntry(name='package-4', version='1:1.0.0-20180101.100000+gitabcd123', arch='amd64'),
    }


def test_build_publish_plan_collects_adds_and_deletes():
    to_add = [pathlib.Path('/tmp/package-a.deb'), pathlib.Path('/tmp/package-b.deb')]

    plan = build_publish_plan(
        packages=to_add,
        release_label='stable',
        distribution='jammy',
        num_to_keep=2,
        existing_packages=packages,
    )

    assert plan.repo_name == 'stable-jammy'
    assert plan.packages_to_add == tuple(to_add)
    assert set(plan.packages_to_delete) == keep_last_two_num


def test_parse_deb_package_entry_supports_codename_suffix():
    assert parse_deb_package_entry(
        'locusrobotics-feature-per-package-ros1-a1_0.21.0-20260324.183130+git27dedc0_amd64_jammy.deb',
        distribution='jammy',
        package_prefix='locusrobotics-',
    ) == PackageEntry(
        name='locusrobotics-feature-per-package-ros1-a1',
        version='0.21.0-20260324.183130+git27dedc0',
        arch='amd64',
    )


def test_parse_deb_package_entry_rejects_wrong_distribution_and_prefix():
    assert parse_deb_package_entry(
        'docker-model-plugin_1.0.10-1~ubuntu.22.04~jammy_amd64_jammy.deb',
        distribution='jammy',
        package_prefix='locusrobotics-',
    ) is None

    assert parse_deb_package_entry(
        'locusrobotics-feature-per-package-ros1-a1_0.21.0-20260324.183130+git27dedc0_amd64_noble.deb',
        distribution='jammy',
        package_prefix='locusrobotics-',
    ) is None


def test_s3_list_published_packages_uses_history_and_deduplicates_entries():
    class FakePaginator:
        def paginate(self, **kwargs):
            assert kwargs == {
                'Bucket': 'example-bucket',
                'Prefix': 'stable/ubuntu/pool/',
            }
            return [
                {
                    'Versions': [
                        {
                            'Key': (
                                'stable/ubuntu/pool/jammy/l/lo/'
                                'locusrobotics-feature-per-package-ros1-a1_'
                                '0.21.0-20260324.183130+git27dedc0_amd64_jammy.deb'
                            ),
                            'VersionId': 'v1',
                        },
                        {
                            'Key': (
                                'stable/ubuntu/pool/jammy/l/lo/'
                                'locusrobotics-feature-per-package-ros1-a1_'
                                '0.21.0-20260324.183130+git27dedc0_amd64_jammy.deb'
                            ),
                            'VersionId': 'v2',
                        },
                        {
                            'Key': (
                                'stable/ubuntu/pool/jammy/l/lo/'
                                'locusrobotics-feature-per-package-ros1-a1_'
                                '0.21.0-20260507.130035+git83439a8_amd64_jammy.deb'
                            ),
                            'VersionId': 'v3',
                        },
                    ]
                }
            ]

    fake_client = mock.Mock()
    fake_client.get_paginator.return_value = FakePaginator()

    with mock.patch('boto3.client', return_value=fake_client):
        assert s3_list_published_packages('s3://example-bucket', 'stable', 'jammy') == [
            PackageEntry(
                name='locusrobotics-feature-per-package-ros1-a1',
                version='0.21.0-20260324.183130+git27dedc0',
                arch='amd64',
            ),
            PackageEntry(
                name='locusrobotics-feature-per-package-ros1-a1',
                version='0.21.0-20260507.130035+git83439a8',
                arch='amd64',
            ),
        ]


def test_publish_packages_dry_run_previews_plan_without_deleting():
    new_package = pathlib.Path('/tmp/new-package_1.0.0-1_amd64_jammy.deb')

    with mock.patch('tailor_distro.publish_packages.deb_s3_list_packages', return_value=list(packages)), \
            mock.patch('tailor_distro.publish_packages.deb_s3_upload_packages') as upload_mock, \
            mock.patch('tailor_distro.publish_packages.deb_s3_delete_packages') as delete_mock, \
            mock.patch('tailor_distro.publish_packages.print_publish_plan') as print_plan_mock:
        plan = publish_packages(
            packages=[new_package],
            release_label='stable',
            apt_repo='s3://example-bucket',
            distribution='jammy',
            num_to_keep=2,
            dry_run=True,
        )

    assert plan is not None
    assert plan.repo_name == 'stable-jammy'
    assert plan.packages_to_add == (new_package,)
    assert set(plan.packages_to_delete) == keep_last_two_num

    # Uploads are forwarded with the dry-run flag and nothing is deleted.
    upload_mock.assert_called_once()
    assert upload_mock.call_args.args[0] == [new_package]
    assert upload_mock.call_args.args[4] is True
    delete_mock.assert_not_called()
    print_plan_mock.assert_called_once_with(plan)


def test_publish_packages_deletes_stale_packages():
    new_package = pathlib.Path('/tmp/new-package_1.0.0-1_amd64_jammy.deb')

    with mock.patch('tailor_distro.publish_packages.deb_s3_list_packages', return_value=list(packages)), \
            mock.patch('tailor_distro.publish_packages.deb_s3_upload_packages') as upload_mock, \
            mock.patch('tailor_distro.publish_packages.deb_s3_delete_packages') as delete_mock:
        plan = publish_packages(
            packages=[new_package],
            release_label='stable',
            apt_repo='s3://example-bucket',
            distribution='jammy',
            num_to_keep=2,
            dry_run=False,
        )

    assert plan is not None
    upload_mock.assert_called_once()
    assert upload_mock.call_args.args[4] is False
    delete_mock.assert_called_once()
    assert set(delete_mock.call_args.args[0]) == keep_last_two_num
    assert delete_mock.call_args.args[4] is False


def test_aptly_remove_packages_batches_large_commands():
    packages_to_remove = [
        PackageEntry(name='package-a', version='1.0.0-20180101.100000+gitaaaa', arch='amd64'),
        PackageEntry(name='package-b', version='1.0.0-20180101.100000+gitbbbb', arch='amd64'),
        PackageEntry(name='package-c', version='1.0.0-20180101.100000+gitcccc', arch='amd64'),
    ]

    with mock.patch('tailor_distro.run_command') as run_command_mock:
        aptly_remove_packages(
            'stable-jammy',
            packages_to_remove,
            max_command_chars=140,
        )

    assert run_command_mock.call_count == 3
