import subprocess
from io import BytesIO, StringIO
from unittest import mock

import pytest

from debian_packager import package_debian
from tailor_distro import PackageEntry, deb_s3_delete_packages, flavours_for_architecture
from tailor_distro.apt_tools import AptSandbox
from tailor_distro.blossom import Graph, GraphPackage
from tailor_distro.build_bundles import create_bundle_packages
from tailor_distro.generate_graphs import generate_graphs
from tailor_distro.mirror_upstream import create_mirror, mirror_architectures, mirror_upstream
from tailor_distro.publish_packages import build_deletion_list, publish_packages


def package(name, distro, dependencies=(), ros1_depends=()):
    return GraphPackage(
        name, "1.0", "1234567", name, distro, [],
        [f"b:{dep}" for dep in dependencies], ros1_depends=list(ros1_depends),
    )


def test_architecture_flavours_default_and_validation():
    recipe = {"flavours": {
        "dev": {},
        "carriage": {"architectures": ["arm64"]},
        "shared": {"architectures": ["amd64", "arm64"]},
    }}
    assert set(flavours_for_architecture(recipe, "amd64")) == {"dev", "shared"}
    assert set(flavours_for_architecture(recipe, "arm64")) == {"carriage", "shared"}
    recipe["flavours"]["carriage"]["architectures"] = "arm64"
    with pytest.raises(ValueError):
        flavours_for_architecture(recipe, "arm64")


def test_declared_ros1_and_ros2_roots_select_closure_and_bundle_dependencies(tmp_path, monkeypatch):
    ros1 = {
        "messages": package("messages", "ros1", ["catkin"]),
        "catkin": package("catkin", "ros1"),
        "rosmsg": package("rosmsg", "ros1"),
        "unrelated": package("unrelated", "ros1"),
    }
    ros2 = {
        "messages": package("messages", "ros2", ["generator"], ["messages"]),
        "generator": package("generator", "ros2"),
        "realsense": package("realsense", "ros2"),
    }
    graph = Graph("ubuntu", "noble", "test", "20261214.000000", "",
                  packages={"ros1": ros1, "ros2": ros2}, init_apt=False, architecture="arm64")
    graph.finalize()
    flavours = {
        "carriage": {
            "architectures": ["arm64"],
            "distributions": {
                "ros1": {"root_packages": ["messages", "rosmsg"]},
                "ros2": {"root_packages": ["messages"]},
            },
        },
    }
    graph.select_flavour_roots(flavours)
    assert graph.selected_roots == {
        "ros1": ["catkin", "messages", "rosmsg"],
        "ros2": ["generator", "messages"],
    }
    assert set(graph.build_list("ros1")[0]) == {"catkin", "messages", "rosmsg"}
    assert set(graph.build_list("ros2")[0]) == {"generator", "messages"}
    graph.write_yaml(tmp_path)
    restored = Graph.from_yaml(tmp_path / f"{graph.name}.yaml")
    assert restored.architecture == "arm64"
    assert restored.selected_roots == graph.selected_roots
    assert set(restored.build_list("ros2")[0]) == {"generator", "messages"}
    monkeypatch.chdir(tmp_path)
    create_bundle_packages(restored, {"flavours": flavours})
    artifact = tmp_path / "locusrobotics-carriage-test_20261214.000000noble_arm64_noble.deb"
    depends = subprocess.check_output(["dpkg-deb", "-f", str(artifact), "Depends"], text=True).strip()
    assert set(depends.split(", ")) == {
        f"{pkg.debian_name(*restored.debian_info)} (= {pkg.debian_version(restored.build_date)})"
        for pkg in (ros1["messages"], ros1["rosmsg"], ros2["messages"])
    }


def test_ros2_rebuilds_when_ros1_dependency_underlay_changes():
    base = package("base", "ros1")
    ros1_message = package("messages", "ros1", ["base"])
    ros2_message = package("messages", "ros2", ros1_depends=["messages"])
    for pkg in (base, ros1_message, ros2_message):
        pkg.apt_candidate_version = "1.0-20260101.000000+src1234567"
    base.sha = "abcdef0"
    graph = Graph("ubuntu", "noble", "test", "20261214.000000", "",
                  packages={"ros1": {"base": base, "messages": ros1_message},
                            "ros2": {"messages": ros2_message}}, init_apt=False, architecture="arm64")
    graph.finalize()
    graph.select_flavour_roots({"carriage": {"distributions": {"ros2": {"root_packages": ["messages"]}}}})
    assert "messages" in graph.build_list("ros1")[0]
    assert "messages" in graph.build_list("ros2")[0]


@pytest.mark.parametrize("architecture", ["amd64", "arm64"])
def test_package_control_and_filename_match_architecture(tmp_path, monkeypatch, architecture):
    monkeypatch.chdir(tmp_path)
    staging = tmp_path / "stage"
    staging.mkdir()
    package_debian("example", "1.0", "Example package", "Test <test@example.com>",
                   "noble", staging, architecture=architecture)
    artifact = tmp_path / f"example_1.0_{architecture}_noble.deb"
    assert artifact.is_file()
    assert subprocess.check_output(
        ["dpkg-deb", "-f", str(artifact), "Architecture"], text=True
    ).strip() == architecture


def test_apt_sandbox_uses_target_architecture(tmp_path):
    with mock.patch("tailor_distro.apt_tools.tempfile.mkdtemp", return_value=str(tmp_path)), \
            mock.patch.object(AptSandbox, "_copy_host_apt_trust"), \
            mock.patch("tailor_distro.apt_tools.subprocess.run") as run:
        AptSandbox([], architecture="arm64")
    assert 'APT::Architecture "arm64"' in (tmp_path / "etc/apt/apt.conf").read_text()
    assert 'APT::Architectures "arm64"' in (tmp_path / "etc/apt/apt.conf").read_text()
    assert "APT::Architecture=arm64" in run.call_args.args[0]
    assert "APT::Architectures=arm64" in run.call_args.args[0]


def test_generated_arm_dockerfile_uses_arm_toolchain(tmp_path):
    recipe = {"os": {"ubuntu": ["noble"]}, "common": {"apt_repo": "s3://example"}}
    with mock.patch.object(Graph, "from_recipe", return_value=[]) as create:
        generate_graphs(recipe, tmp_path, "test", "20261214.000000", [], True, architecture="arm64")
    content = (tmp_path / "debian/Dockerfile-noble-arm64").read_text()
    assert create.call_args.kwargs["architecture"] == "arm64"
    assert "FROM --platform=linux/arm64" in content
    assert "aarch64-unknown-linux-gnu/rustup-init" in content
    assert "awscli-exe-linux-aarch64.zip" in content
    assert "linux_arm64.bz2" in content
    assert "[arch=arm64]" in content


def test_mirrors_use_per_upstream_architectures():
    mirrors = {
        "vendor": {"url": "https://example.invalid", "distributions": ["noble"], "components": ["main"]},
        "ros": {"url": "https://example.invalid", "distributions": ["noble"],
                "components": ["main"], "architectures": ["amd64", "arm64"]},
    }
    with mock.patch("tailor_distro.mirror_upstream.run_command") as run:
        create_mirror(mirrors, ["amd64", "arm64"])
    assert "-architectures=amd64" in run.call_args_list[0].args[0]
    assert "-architectures=amd64,arm64" in run.call_args_list[1].args[0]


def test_mirror_architectures_require_published_indexes():
    release = b"""Architectures: amd64 arm64
SHA256:
 abc 42 noble/binary-amd64/Packages.gz
 def 42 noble/binary-arm64/Packages.gz
"""
    client = mock.Mock()
    client.get_object.return_value = {"Body": BytesIO(release)}
    with mock.patch("tailor_distro.mirror_upstream.boto3.client", return_value=client):
        assert mirror_architectures("s3://example", "test", "noble") == {"amd64", "arm64"}
    client.get_object.assert_called_once_with(
        Bucket="example", Key="test/ubuntu/dists/noble-mirror/Release"
    )
    client.get_object.return_value = {"Body": BytesIO(release.replace(b"noble/binary-arm64/", b"other/binary-arm64/"))}
    with mock.patch("tailor_distro.mirror_upstream.boto3.client", return_value=client):
        assert mirror_architectures("s3://example", "test", "noble") == {"amd64"}


@pytest.mark.parametrize("published,should_raise", [
    ({"amd64", "arm64"}, False),
    ({"amd64"}, True),
])
def test_existing_mirror_is_checked_without_publishing(published, should_raise):
    template = StringIO("architectures: [amd64, arm64]\nmirrors: {}\n")
    with mock.patch("tailor_distro.mirror_upstream.deb_s3_list_packages",
                    return_value=[PackageEntry("example", "1.0", "all")]), \
            mock.patch("tailor_distro.mirror_upstream.mirror_architectures", return_value=published), \
            mock.patch("tailor_distro.mirror_upstream.aptly_configure") as configure:
        if should_raise:
            with pytest.raises(RuntimeError, match="lacks architectures"):
                mirror_upstream(template, "1", "s3://example", "test", "noble")
        else:
            mirror_upstream(template, "1", "s3://example", "test", "noble")
    configure.assert_not_called()


def test_deletion_is_grouped_by_architecture():
    packages = [
        PackageEntry("example", "1.0", "amd64"),
        PackageEntry("example", "1.0", "arm64"),
    ]
    with mock.patch("tailor_distro.get_gpg_key_id", return_value="key"), \
            mock.patch("tailor_distro.run_command") as run:
        deb_s3_delete_packages(packages, "private", ["--bucket=example"], "/keys")
    commands = [call.args[0] for call in run.call_args_list]
    assert len(commands) == 2
    assert {next(arg for arg in command if arg.startswith("--arch=")) for command in commands} == {
        "--arch=amd64", "--arch=arm64"
    }


def test_retention_rejects_all_and_specific_version_collision():
    existing = [
        PackageEntry("example", "1.0", "all"),
        PackageEntry("example", "1.0", "amd64"),
        PackageEntry("example", "2.0", "all"),
        PackageEntry("example", "2.0", "amd64"),
    ]
    with mock.patch("tailor_distro.publish_packages.deb_s3_list_packages", return_value=existing), \
            mock.patch("tailor_distro.publish_packages.deb_s3_delete_packages") as delete:
        with pytest.raises(RuntimeError, match="Cannot safely delete"):
            publish_packages([], "test", "s3://example", "noble", num_to_keep=1)
    delete.assert_not_called()


def test_arm_publish_rejects_missing_existing_all_packages():
    existing = [PackageEntry("shared", "1.0", "all")]
    with mock.patch("tailor_distro.publish_packages.deb_s3_list_packages", side_effect=[existing, []]), \
            mock.patch("tailor_distro.publish_packages.subprocess.check_output", return_value="arm64\n"), \
            mock.patch("tailor_distro.publish_packages.deb_s3_upload_packages") as upload:
        with pytest.raises(RuntimeError, match="ARM index is missing"):
            publish_packages(["new.deb"], "test", "s3://example", "noble")
    upload.assert_not_called()


def test_retention_counts_all_package_version_once_across_arch_indexes():
    old = PackageEntry("example", "1.0", "all")
    current = PackageEntry("example", "2.0", "all")
    assert build_deletion_list([old, old, current, current], num_to_keep=1) == {old}


def test_retention_keeps_latest_version_per_architecture():
    old_amd64 = PackageEntry("example", "1.0", "amd64")
    current_amd64 = PackageEntry("example", "2.0", "amd64")
    current_arm64 = PackageEntry("example", "1.0", "arm64")
    assert build_deletion_list([old_amd64, current_amd64, current_arm64], num_to_keep=1) == {old_amd64}
