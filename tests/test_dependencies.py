from unittest import mock

import pytest
from catkin_pkg.package import parse_package_string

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


def test_test_dependencies_extend_build_closure_not_debian_dependencies(tmp_path):
    xml = """<package format="3">
      <name>app</name><version>1.0.0</version><description>Test</description>
      <maintainer email="test@example.com">Test</maintainer><license>MIT</license>
      <test_depend>source_test</test_depend>
      <test_depend condition="$ROS_VERSION == 2">system_test</test_depend>
      <test_depend condition="$ROS_VERSION == 1">excluded_test</test_depend>
    </package>"""
    manifest = parse_package_string(xml)
    graph = Graph("ubuntu", "noble", "test", NEW_BUILD_DATE, "", init_apt=False,
                  packages={"ros1": {}})
    definition = mock.Mock()
    definition.get_rule_for_platform.return_value = ("apt", ["system-test-dev"])
    graph._rosdep_view = mock.Mock()
    graph._rosdep_view.lookup.return_value = definition
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    graph.add_package(manifest, "ros2", app_dir, tmp_path, {"ROS_VERSION": "2"})
    source_test = GraphPackage("source_test", "1.0", "abc", "source_test", "ros2", [], [])
    graph.packages["ros2"]["source_test"] = source_test
    graph.finalize()
    graph.select_flavour_roots({"test": {"distributions": {"ros2": {"root_packages": ["app"]}}}})

    app = graph.packages["ros2"]["app"]
    assert set(graph.selected_roots["ros2"]) == {"app", "source_test"}
    assert set(graph.build_list("ros2")[0]) == {"app", "source_test"}
    assert "system-test-dev" in graph.all_apt_depends("app", "ros2")
    assert app.run_depends() == []
    assert app.build_depends() == []
    graph._rosdep_view.lookup.assert_called_once_with("system_test")
    graph.write_yaml(tmp_path)
    restored = Graph.from_yaml(tmp_path / f"{graph.name}.yaml")
    assert "source_test" in restored.all_source_depends("app", "ros2")
    assert "system-test-dev" in restored.all_apt_depends("app", "ros2")


def test_unresolved_selected_test_dependency_fails_with_context():
    app = GraphPackage("app", "1.0", "abc", "app", "ros2", [], [], test_depends=["unknown"])
    graph = Graph("ubuntu", "noble", "test", NEW_BUILD_DATE, "", init_apt=False,
                  packages={"ros1": {}, "ros2": {"app": app}})
    graph._rosdep_view = mock.Mock()
    graph._rosdep_view.lookup.side_effect = KeyError("unknown")
    graph.finalize()
    with pytest.raises(RuntimeError, match="unknown of ros2/app"):
        graph.select_flavour_roots({"test": {"distributions": {"ros2": {"root_packages": ["app"]}}}})


def test_test_dependency_is_reused_when_unchanged():
    app = GraphPackage("app", "1.0", "abc", "app", "ros1", [], [], test_depends=["lint"])
    lint = GraphPackage("lint", "1.0", "abc", "lint", "ros1", [], [],
                        apt_candidate_version="1.0-20260506.000000+srcabc")
    graph = Graph("ubuntu", "noble", "test", NEW_BUILD_DATE, "", init_apt=False,
                  packages={"ros1": {"app": app, "lint": lint}})
    graph.finalize()
    graph.select_flavour_roots({"test": {"distributions": {"ros1": {"root_packages": ["app"]}}}})
    build, reuse = graph.build_list("ros1")
    assert set(build) == {"app"}
    assert set(reuse) == {"lint"}


def test_cyclic_test_dependencies_terminate():
    first = GraphPackage("first", "1.0", "abc", "first", "ros1", [], [], test_depends=["second"])
    second = GraphPackage("second", "1.0", "abc", "second", "ros1", [], [], test_depends=["first"])
    graph = Graph("ubuntu", "noble", "test", NEW_BUILD_DATE, "", init_apt=False,
                  packages={"ros1": {"first": first, "second": second}})
    graph.finalize()
    graph.select_flavour_roots({"test": {"distributions": {"ros1": {"root_packages": ["first"]}}}})
    assert set(graph.selected_roots["ros1"]) == {"first", "second"}


if __name__ == "__main__":
    test_all_apt_depends()
    test_run_and_build_depends()
