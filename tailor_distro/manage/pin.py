#!/usr/bin/python3
import click
import datetime
import github
import os
import re
import subprocess

from collections import deque
from jinja2 import Environment, StrictUndefined, TemplateError
from rosdistro.release_repository_specification import ReleaseRepositorySpecification
from urllib.parse import urlsplit


from .base import BaseVerb, get_github_client


def matching_tags(url, tags):
    refs = {f'refs/tags/{tag}' for tag in tags}
    result = subprocess.run(
        ['git', 'ls-remote', '--tags', '--refs', '--', url, *sorted(refs)],
        capture_output=True, text=True, check=True, timeout=30,
        env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'},
    )
    return {
        ref.removeprefix('refs/tags/')
        for line in result.stdout.splitlines()
        for _, _, ref in [line.partition('\t')]
        if ref in refs
    }


class PinVerb(BaseVerb):
    """Pin a repository to the version published in the upstream ROS distribution."""
    name = 'pin'

    def register_arguments(self, parser):
        super().register_arguments(parser)
        self.repositories_arg(parser)
        self.upstream_arg(parser)
        parser.add_argument('--latest-tag', action='store_true',
                            help='Use the nearest tag reachable from the local source branch instead')

    def execute(self, rosdistro_repo, repositories, upstream_index=None, upstream_distro=None, latest_tag=False):
        super().execute(rosdistro_repo)
        if not repositories:
            click.echo('No repositories specified.', err=True)
            return

        if latest_tag:
            self.pin_latest_tags(repositories)
        else:
            self.pin_published_releases(repositories, upstream_index, upstream_distro)

    def pin_published_releases(self, repositories, upstream_index, upstream_distro):
        upstream = self.rosdistro_repo.get_upstream_distro(upstream_index, upstream_distro)
        actions = []

        for name in repositories:
            try:
                action = self.pin_published_release(name, upstream)
            except ValueError as exc:
                click.echo(click.style(f'Skipping {name}: {exc}', fg='yellow'), err=True)
                continue
            if action:
                actions.append(action)

        if actions:
            self.rosdistro_repo.write_internal_distro(
                f'Pinning published {upstream.name} releases: {", ".join(actions)}',
            )

    def pin_published_release(self, name, upstream):
        data = self.rosdistro_repo[name]
        if data is None or data.source_repository is None:
            raise ValueError('no local source entry')
        source = data.source_repository
        release = data.release_repository
        if release is not None and release.url != source.url:
            raise ValueError('local release uses a different repository; review the pin manually')

        upstream_repo = upstream.repositories.get(name)
        upstream_release = upstream_repo.release_repository if upstream_repo else None
        if upstream_release is None or not upstream_release.version:
            raise ValueError(f'no published release in upstream {upstream.name}')
        upstream_source = upstream_repo.source_repository
        if upstream_source is None or upstream_source.url != source.url:
            raise ValueError(f'local source does not match the upstream {upstream.name} source repository')
        if source.type != 'git' or upstream_source.type != 'git':
            raise ValueError('published source tag lookup requires a Git repository')

        published = upstream_release.version
        # Bloom appends a packaging revision (e.g. 7.1.7-1) to the source version.
        version = re.sub(r'-[0-9]+$', '', published).removeprefix('v')
        source_tags = (version, f'v{version}')
        template_text = release.tags.get('release', '{{ version }}') if release else '{{ version }}'
        try:
            template = Environment(undefined=StrictUndefined).from_string(template_text)
            candidates = [
                (pin, template.render(package=name, upstream=upstream.name, version=pin))
                for pin in source_tags
            ]
        except TemplateError:
            raise ValueError('cannot render the local release tag template; review the pin manually') from None

        candidates = [(pin, tag) for pin, tag in candidates if tag in source_tags]
        if not candidates:
            raise ValueError(f'local release tag template cannot select a source tag for {published}')
        try:
            available = matching_tags(source.url, [tag for _, tag in candidates])
        except (OSError, subprocess.SubprocessError):
            raise ValueError(f'could not verify the source tags for {published}') from None
        # Keep a matching existing pin if both spellings of the tag are present.
        selected = [(pin, tag) for pin, tag in candidates if tag in available]
        if not selected:
            raise ValueError(f'no matching source tag for upstream {upstream.name} release {published}')
        if release and any(pin == release.version for pin, _ in selected):
            click.echo(f'{name}: already pinned to upstream {upstream.name} release {published}')
            return None

        pin, tag = selected[0]
        if release is None:
            data.release_repository = ReleaseRepositorySpecification(
                name, {'version': pin, 'url': source.url, 'tags': {'release': '{{ version }}'}},
            )
        else:
            release.tags.setdefault('release', template_text)
            release.version = pin
        data.status_description = f'Pinned to upstream {upstream.name} release {published}'
        click.echo(f'{name}: pinning source tag {tag} for upstream {upstream.name} release {published}')
        return f'{name} ({tag})'

    def pin_latest_tags(self, repositories):
        github_client = get_github_client()

        actions = []

        for repo in repositories:
            click.echo(f'Pinning repo {repo} ...', err=True)
            data = self.rosdistro_repo[repo]
            if data is None:
                click.echo(click.style(f'Unknown repository {repo}', fg='yellow'), err=True)
                continue

            try:
                if data.release_repository.url != data.source_repository.url:
                    click.echo(click.style("This package relies on a different release repository, needs to be bumped "
                                           "manually", fg='yellow'), err=True)
                    continue

            except (KeyError, AttributeError):
                pass

            try:
                source_url = data.source_repository.url
                source_branch = data.source_repository.version
            except (KeyError, AttributeError):
                click.echo(click.style("No source entry found", fg='yellow'), err=True)
                continue

            # TODO(pbovbel) Abstract interface away for github/bitbucket/gitlab
            try:
                repo_name = urlsplit(source_url).path[len('/'):-len('.git')]
                gh_repo = github_client.get_repo(repo_name, lazy=False)
                gh_branch = gh_repo.get_branch(source_branch)

                # Find latest tag on source_branch
                head = gh_branch.commit
                queued = deque([(head, 0)])
                seen = {head.sha}
                tags = {tag.commit.sha: tag.name for tag in gh_repo.get_tags()}
                latest_tag = None

                # Breadth first search from branch head until we find a tagged commit
                while queued and tags:
                    commit, age = queued.popleft()
                    if commit.sha in tags:
                        latest_tag = tags[commit.sha]
                        break
                    for parent in commit.parents:
                        if parent.sha not in seen:
                            seen.add(parent.sha)
                            queued.append((parent, age + 1))
            except github.GithubException as e:
                click.echo(click.style(
                    f'Error processing branch {source_branch}: {e}', fg='red'), err=True)
                continue

            if latest_tag is None:
                click.echo(click.style(
                    f'Unable to find the latest tag on branch {source_branch}',
                    fg='yellow'), err=True)
                continue
            click.echo(f'Found tag {latest_tag} on branch {source_branch}, {age} commit(s) behind')

            if data.release_repository is None:
                actions.append(f'{repo} ({latest_tag})')
                data.release_repository = ReleaseRepositorySpecification(
                    repo_name, {'version': latest_tag, 'url': source_url, 'tags': {'release': '{{ version }}'}}
                )
            else:
                actions.append(f'{repo} ({data.release_repository.version} -> {latest_tag})')
                data.release_repository.version = latest_tag

            # TODO(pbovbel) store name of pinner?
            data.status_description = f"Pinned {age} commits behind {source_branch} on {datetime.datetime.now()}"

        if actions:
            self.rosdistro_repo.write_internal_distro('Pinning {}'.format(', '.join(actions)))
