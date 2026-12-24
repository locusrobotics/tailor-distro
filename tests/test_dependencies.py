import os
import tempfile

from pathlib import Path
from unittest import mock

from tailor_distro import build_bundles
from tailor_distro.blossom import Graph, GraphPackage

# Arbitrary dates to test
OLD_BUILD_DATE = "20260506.000000"
NEW_BUILD_DATE = "20260507.000000"


def test_all_apt_depends():
    """
    Tests that all apt depends are included in the query, even nested depends.
    """
    a = GraphPackage(
        "pkg_a",
        "0.0.0",
        "abc1234",
        ros_version="ros1",
        apt_candidate_version=f"0.0.0-{OLD_BUILD_DATE}+git1234567",
        path="",
        apt_depends=["b:apt_depend1"],
        source_depends=["b:pkg_b"],
    )
    b = GraphPackage(
        "pkg_b",
        "0.0.0",
        "abc1234",
        ros_version="ros1",
        apt_candidate_version=f"0.0.0-{OLD_BUILD_DATE}+git1234567",
        path="",
        apt_depends=["b:apt_depend2"],
        source_depends=[],
    )

    graph = Graph(
        "ubuntu",
        "jammy",
        "test",
        NEW_BUILD_DATE,
        apt_repo="",
        init_apt=False,
        packages={"ros1": {"pkg_a": a, "pkg_b": b}},
    )
    graph.finalize()

    apt_depends = graph.all_apt_depends("pkg_a", "ros1")
    assert "apt_depend1" in apt_depends
    assert "apt_depend2" in apt_depends


def test_run_and_build_depends():
    """
    Tests that run/build depends are included and can be queried separately.
    """
    a = GraphPackage(
        "pkg_a",
        "0.0.0",
        "abc1234",
        ros_version="ros1",
        apt_candidate_version=f"0.0.0-{OLD_BUILD_DATE}+git1234567",
        path="",
        apt_depends=["r:apt_run_depend1", "b:apt_build_depend1"],
        source_depends=["r:source_run_depend1", "b:source_build_depend1"],
    )

    source_run_depends = a.run_depends(types=["source"])
    assert "source_run_depend1" in source_run_depends

    source_build_depends = a.build_depends(types=["source"])
    assert "source_build_depend1" in source_build_depends

    apt_run_depends = a.run_depends(types=["apt"])
    assert "apt_run_depend1" in apt_run_depends

    apt_build_depends = a.build_depends(types=["apt"])
    assert "apt_build_depend1" in apt_build_depends


def test_apt_debug_dependencies():
    """
    Tests that only debug symbols matching the runtime version and suite survive graph serialization.
    """
    a = GraphPackage(
        "pkg_a",
        "0.0.0",
        "abc1234",
        ros_version="ros1",
        path="",
        apt_depends=[],
        source_depends=[],
    )
    b = GraphPackage(
        "pkg_b",
        "0.0.0",
        "abc1234",
        ros_version="ros1",
        path="",
        apt_depends=[],
        source_depends=[],
    )
    graph = Graph(
        "ubuntu",
        "noble",
        "test",
        NEW_BUILD_DATE,
        apt_repo="",
        init_apt=False,
        packages={"ros1": {"pkg_a": a, "pkg_b": b}},
    )
    version = f"0.0.0-{OLD_BUILD_DATE}+srcabc1234"
    runtime = mock.Mock(version=version, origins=[mock.Mock(archive="noble")])
    wrong_suite = mock.Mock(version=version, origins=[mock.Mock(archive="jammy")])
    newer = mock.Mock(version=f"0.0.0-{NEW_BUILD_DATE}+srcabc1234", origins=runtime.origins)
    graph.init_apt = True
    graph._apt_cache = {
        "locusrobotics-test-ros1-pkg-a": mock.Mock(versions=[runtime]),
        "locusrobotics-test-ros1-pkg-b": mock.Mock(versions=[runtime]),
        "locusrobotics-test-ros1-pkg-a-dbgsym": mock.Mock(versions=[newer, runtime]),
        "locusrobotics-test-ros1-pkg-b-dbgsym": mock.Mock(versions=[newer, wrong_suite]),
    }
    for pkg in (a, b):
        pkg.apt_candidate_version = graph._get_apt_candidate_version(pkg)

    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        graph.write_yaml(workspace)
        graph = Graph.from_yaml(workspace / f"{graph.name}.yaml")

    assert graph.packages["ros1"]["pkg_a"].apt_dbgsym_version == version
    assert graph.packages["ros1"]["pkg_b"].apt_dbgsym_version is None


def test_bundle_debug_dependencies():
    """
    Tests that opted-in bundles include local and reused symbols, but only for installed packages.
    """
    reused = f"0.0.0-{OLD_BUILD_DATE}+srcabc1234"
    packages = {}
    for name, depends in {
        "node": ["r:lib", "r:script", "b:tool"],
        "script": ["r:lib"],
        "lib": ["r:other"],
        "other": [],
        "tool": [],
    }.items():
        packages[name] = GraphPackage(
            name,
            "0.0.0",
            "abc1234",
            ros_version="ros1",
            path="",
            apt_depends=[],
            source_depends=depends,
        )
    packages["lib"].apt_candidate_version = reused
    packages["lib"].apt_dbgsym_version = reused
    packages["other"].apt_candidate_version = reused
    graph = Graph(
        "ubuntu",
        "noble",
        "test",
        NEW_BUILD_DATE,
        apt_repo="",
        init_apt=False,
        packages={"ros1": packages, "ros2": {}},
    )
    graph.finalize()

    distributions = {"ros1": {"root_packages": ["node"]}}
    recipe = {
        "flavours": {
            "dev": {"distributions": distributions},
            "robot": {"distributions": distributions, "include_debug_symbols": True},
        }
    }
    prefix = "locusrobotics-test-ros1-"
    version = packages["node"].debian_version(NEW_BUILD_DATE)
    with tempfile.TemporaryDirectory() as directory, mock.patch("tailor_distro.build_bundles.package_debian") as package:
        workspace = Path(directory)
        (workspace / f"{prefix}node-dbgsym_{version}_amd64_noble.deb").touch()
        (workspace / f"{prefix}tool-dbgsym_{version}_amd64_noble.deb").touch()
        (workspace / f"{prefix}script-dbgsym_{version}_amd64_jammy.deb").touch()
        previous = Path.cwd()
        try:
            os.chdir(workspace)
            graph.merge_dependencies = False
            build_bundles.create_bundle_packages(graph, recipe)
            graph.merge_dependencies = True
            build_bundles.create_bundle_packages(graph, recipe)
        finally:
            os.chdir(previous)

    dev, robot, _, merged_robot = package.call_args_list
    runtime = [f"{prefix}node (= {version})"]
    symbols = [f"{prefix}node-dbgsym (= {version})", f"{prefix}lib-dbgsym (= {reused})"]
    assert dev.kwargs["run_depends"] == runtime
    assert sorted(robot.kwargs["run_depends"]) == sorted(runtime + symbols)
    tool = f"{prefix}tool-dbgsym (= {version})"
    assert sorted(merged_robot.kwargs["run_depends"]) == sorted(runtime + symbols + [tool])


if __name__ == "__main__":
    test_all_apt_depends()
    test_run_and_build_depends()
    test_apt_debug_dependencies()
    test_bundle_debug_dependencies()
