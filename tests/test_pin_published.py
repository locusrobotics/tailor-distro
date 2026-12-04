import argparse
import subprocess
from types import SimpleNamespace

import pytest
from rosdistro.distribution_file import create_distribution_file

from tailor_distro.manage import pin


SOURCE_URL = 'https://github.com/ros-example/image_pipeline.git'
BLOOM_URL = 'https://github.com/ros2-gbp/image_pipeline-release.git'


def distro(name, **repositories):
    return create_distribution_file(name, {
        'type': 'distribution', 'version': 2, 'repositories': repositories,
    })


def entry(source_url=SOURCE_URL, branch='rolling', *, version='8.0.2', release_url=None,
          template='{{ version }}', packages=None):
    data = {'source': {'type': 'git', 'url': source_url, 'version': branch}}
    if version is not None:
        data['release'] = {
            'url': release_url or source_url, 'version': version, 'tags': {'release': template},
        }
        if packages:
            data['release']['packages'] = packages
    return data


class LocalRepo:
    def __init__(self, local, upstream):
        self.local = distro('ros2', **local)
        self.upstream = distro('lyrical', **upstream)
        self.upstream_args = None
        self.writes = []

    def __getitem__(self, name):
        return self.local.repositories.get(name)

    def get_upstream_distro(self, index, name):
        self.upstream_args = (index, name)
        return self.upstream

    def write_internal_distro(self, message):
        self.writes.append(message)


def published(version='7.1.7-1'):
    return entry(version=version, release_url=BLOOM_URL, template='release/lyrical/{package}/{version}')


def test_default_uses_published_version_and_keeps_source_and_release_metadata(monkeypatch):
    repo = LocalRepo(
        {'image_pipeline': entry(packages=['image_proc', 'image_view'])},
        {'image_pipeline': published()},
    )

    def tags(url, candidates):
        assert url == SOURCE_URL
        assert set(candidates) == {'7.1.7', 'v7.1.7'}
        return {'7.1.7'}

    monkeypatch.setattr(pin, 'matching_tags', tags)
    monkeypatch.setattr(pin, 'get_github_client', lambda: pytest.fail('must not fetch branch history'))
    parser = argparse.ArgumentParser()
    pin.PinVerb().register_arguments(parser)
    args = parser.parse_args([
        '--distro', 'ros2', '--upstream-index', 'file:///index.yaml', '--upstream-distro', 'lyrical', 'image_pipeline',
    ])
    args.verb(repo, args.repositories, args.upstream_index, args.upstream_distro, args.latest_tag)

    assert repo.upstream_args == ('file:///index.yaml', 'lyrical')
    assert repo['image_pipeline'].source_repository.version == 'rolling'
    release = repo['image_pipeline'].release_repository
    assert release.version == '7.1.7'
    assert release.url == SOURCE_URL
    assert release.package_names == ['image_proc', 'image_view']
    assert release.tags['release'] == '{{ version }}'
    assert '7.1.7-1' in repo['image_pipeline'].status_description
    assert len(repo.writes) == 1


@pytest.mark.parametrize(('local', 'upstream', 'tags', 'expected'), [
    (entry(version=None), published(), {'v7.1.7'}, 'v7.1.7'),
    (entry(template='v{{ version }}'), published(), {'v7.1.7'}, '7.1.7'),
    (entry(), published('7.1.7-rc.2-4'), {'v7.1.7-rc.2'}, 'v7.1.7-rc.2'),
])
def test_pin_uses_matching_source_tag(monkeypatch, local, upstream, tags, expected):
    repo = LocalRepo({'image_pipeline': local}, {'image_pipeline': upstream})
    monkeypatch.setattr(pin, 'matching_tags', lambda url, candidates: set(candidates) & tags)
    pin.PinVerb().execute(repo, ['image_pipeline'])
    assert repo['image_pipeline'].release_repository.version == expected
    assert len(repo.writes) == 1


def test_pin_preserves_allowlist_in_unversioned_release(monkeypatch):
    local = entry(version=None)
    local['release'] = {'url': SOURCE_URL, 'packages': ['image_proc']}
    repo = LocalRepo({'image_pipeline': local}, {'image_pipeline': published()})
    monkeypatch.setattr(pin, 'matching_tags', lambda *args: {'7.1.7'})
    pin.PinVerb().execute(repo, ['image_pipeline'])
    release = repo['image_pipeline'].release_repository
    assert release.version == '7.1.7'
    assert release.package_names == ['image_proc']
    assert release.tags['release'] == '{{ version }}'


@pytest.mark.parametrize(('local', 'upstream', 'expected'), [
    (entry(source_url='https://github.com/example/fork.git'), published(), 'does not match'),
    (entry(release_url=BLOOM_URL), published(), 'different repository'),
    (entry(template='v{{ version }}-jazzy'), published(), 'template cannot select'),
    (entry(), entry(version=None), 'no published release'),
])
def test_skip_without_changing_manifest(monkeypatch, capsys, local, upstream, expected):
    repo = LocalRepo({'image_pipeline': local}, {'image_pipeline': upstream})
    monkeypatch.setattr(pin, 'matching_tags', lambda *args: pytest.fail('must not query source tags'))
    pin.PinVerb().execute(repo, ['image_pipeline'])
    assert expected in capsys.readouterr().err
    assert repo['image_pipeline'].release_repository.version == '8.0.2'
    assert not repo.writes


def test_missing_tag_does_not_fall_back_to_newer_tag(monkeypatch, capsys):
    repo = LocalRepo({'image_pipeline': entry()}, {'image_pipeline': published()})
    monkeypatch.setattr(pin, 'matching_tags', lambda *args: {'8.0.2'})
    pin.PinVerb().execute(repo, ['image_pipeline'])
    assert 'no matching source tag' in capsys.readouterr().err
    assert repo['image_pipeline'].release_repository.version == '8.0.2'
    assert not repo.writes


def test_source_verification_timeout_is_reported(monkeypatch, capsys):
    repo = LocalRepo({'image_pipeline': entry()}, {'image_pipeline': published()})

    def timeout(*args):
        raise subprocess.TimeoutExpired('git', 30)

    monkeypatch.setattr(pin, 'matching_tags', timeout)
    pin.PinVerb().execute(repo, ['image_pipeline'])
    assert 'could not verify the source tags' in capsys.readouterr().err
    assert repo['image_pipeline'].release_repository.version == '8.0.2'
    assert not repo.writes


def test_already_pinned_does_not_rewrite_manifest(monkeypatch):
    repo = LocalRepo({'image_pipeline': entry(version='v7.1.7')}, {'image_pipeline': published()})
    monkeypatch.setattr(pin, 'matching_tags', lambda *args: {'7.1.7', 'v7.1.7'})
    pin.PinVerb().execute(repo, ['image_pipeline'])
    assert repo['image_pipeline'].release_repository.version == 'v7.1.7'
    assert not repo.writes


def test_matching_tags_queries_exact_refs(tmp_path):
    git = ['git', '-C', str(tmp_path)]
    subprocess.run([*git, 'init', '-q'], check=True)
    subprocess.run([*git, '-c', 'user.name=Tester', '-c', 'user.email=test@example.com',
                    'commit', '-qm', 'Initial commit', '--allow-empty'], check=True)
    subprocess.run([*git, 'tag', 'v7.1.7'], check=True)
    subprocess.run([*git, 'tag', '8.0.2'], check=True)
    assert pin.matching_tags(str(tmp_path), ['7.1.7', 'v7.1.7']) == {'v7.1.7'}


def test_latest_tag_is_opt_in_and_does_not_reuse_previous_result(monkeypatch):
    repo = LocalRepo({'first': entry(), 'second': entry()}, {})
    head = SimpleNamespace(sha='head', parents=[])
    other = SimpleNamespace(sha='unrelated', parents=[])
    tag_sets = iter([[SimpleNamespace(commit=head, name='9.0.0')],
                     [SimpleNamespace(commit=other, name='10.0.0')]])
    gh_repo = SimpleNamespace(get_branch=lambda branch: SimpleNamespace(commit=head),
                              get_tags=lambda: next(tag_sets))
    monkeypatch.setattr(pin, 'get_github_client', lambda: SimpleNamespace(get_repo=lambda *args, **kw: gh_repo))
    pin.PinVerb().execute(repo, ['first', 'second'], latest_tag=True)
    assert repo.upstream_args is None
    assert repo['first'].release_repository.version == '9.0.0'
    assert repo['second'].release_repository.version == '8.0.2'
    assert len(repo.writes) == 1
