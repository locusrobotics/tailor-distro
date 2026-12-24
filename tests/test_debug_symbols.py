import os
import shutil
import subprocess
import tempfile

from pathlib import Path
from unittest import mock

from debian_packager.debian_packager import _do_package_debian


def _build_package(workspace, source, enabled):
    package = mock.Mock(description="Example", maintainers="Test <test@example.org>")
    package.build_depends.return_value = []
    package.run_depends.return_value = []
    package.debian_name.return_value = "example"
    package.debian_version.return_value = "1:1.0"
    graph = mock.Mock(
        organization="test",
        release_label="dev",
        package_name_release_label="dev",
        packages={"ros2": {"example": package}},
        debian_info=("test", "dev"),
        build_date="20261224",
        os_version="noble",
    )
    with mock.patch.dict(os.environ, {"TAILOR_SPLIT_DEBUG_SYMBOLS": "1" if enabled else "0"}):
        previous = Path.cwd()
        try:
            os.chdir(workspace)
            _do_package_debian("example", source, graph, "ros2", Path("merged"), set(), 1)
        finally:
            os.chdir(previous)

    runtime = workspace / "example_1:1.0_amd64_noble.deb"
    subprocess.run(["dpkg-deb", "-x", runtime, workspace / "root"], check=True)
    return workspace / "root/opt/test/dev/ros2/example", workspace / "example-dbgsym_1:1.0_amd64_noble.deb"


def _build_binary(source):
    source.mkdir(parents=True)
    binary = source / "example"
    subprocess.run(
        ["gcc", "-g1", "-Wl,--build-id", "-x", "c", "-", "-o", binary],
        input=b"int main(void) { return 0; }\n",
        check=True,
    )
    return binary


def test_debug_package():
    """
    Tests that the debug package matches the runtime version and build ID and excludes virtual environments.
    """
    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        source = workspace / "install" / "example"
        binary = _build_binary(source)
        (source / "venv").mkdir()
        shutil.copy(binary, source / "venv/example")

        installed, debug = _build_package(workspace, source, enabled=True)
        depends = subprocess.check_output(["dpkg-deb", "-f", debug, "Depends"], text=True)
        assert depends.strip() == "example (= 1:1.0)"

        subprocess.run(["dpkg-deb", "-x", debug, workspace / "root"], check=True)
        build_id = subprocess.check_output(["dpkg-deb", "-f", debug, "Build-Ids"], text=True).strip()
        assert f"Build ID: {build_id}" in subprocess.check_output(["readelf", "-n", installed], text=True)
        symbols = workspace / "root/usr/lib/debug/.build-id" / build_id[:2] / f"{build_id[2:]}.debug"
        assert b".debug_info" in subprocess.check_output(["objdump", "-h", symbols])
        assert b".debug_info" not in subprocess.check_output(["readelf", "-WS", installed])
        assert (installed.parent / "venv/example").read_bytes() == binary.read_bytes()
        subprocess.run([installed], check=True)


def test_package_without_debug_symbols():
    """
    Tests that a text-only package does not produce an empty debug package.
    """
    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        source = workspace / "install" / "example"
        source.mkdir(parents=True)
        (source / "example").write_text("plain text")

        installed, debug = _build_package(workspace, source, enabled=True)
        assert not debug.exists()
        assert installed.read_text() == "plain text"


def test_debug_symbols_disabled():
    """
    Tests that disabling symbol separation leaves the runtime binary unchanged.
    """
    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory)
        source = workspace / "install" / "example"
        binary = _build_binary(source)

        installed, debug = _build_package(workspace, source, enabled=False)
        assert not debug.exists()
        assert installed.read_bytes() == binary.read_bytes()


if __name__ == "__main__":
    test_debug_package()
    test_package_without_debug_symbols()
    test_debug_symbols_disabled()
