import os
import shutil
import subprocess
import math
import time

from email.utils import formatdate
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Event

from colcon_core.plugin_system import satisfies_version
from colcon_core.verb import VerbExtensionPoint
from colcon_core.verb.build import BuildVerb

from tailor_distro.blossom import Graph

from . import DEBIAN_TEMPLATES, fix_local_paths, format_description, package_debian, environment_debian_info

PACKAGING_THREADS = 4
IGNORE_PATTERNS = [".catkin"]


def size2str(size: int) -> str:
    if size == 0:
        return "0B"
    size_name = ("B", "KB", "MB", "GB", "TB")
    i = int(math.floor(math.log(size, 1024)))
    p = math.pow(1024, i)
    s = round(size / p, 2)
    return f"{s} {size_name[i]}"


def calculate_size(path: str) -> str:
    def _calculate_size(path: str) -> int:
        total_size = 0
        for entry in os.scandir(path):
            if entry.is_file():
                total_size += entry.stat().st_size
            elif entry.is_dir():
                total_size += _calculate_size(entry.path)

        return total_size

    return size2str(_calculate_size(path))


class PackagingTaskWrapper:
    """Wraps a build task to submit debian packaging to a thread pool after a successful build."""

    def __init__(self, build_task, graph, ros_version, optinstall, packaging_executor, futures, packaging_failed, built_packages):
        self._build_task = build_task
        self._graph = graph
        self._ros_version = ros_version
        self._optinstall = optinstall
        self._packaging_executor = packaging_executor
        self._futures = futures
        self._packaging_failed = packaging_failed
        self._built_packages = built_packages

    def set_context(self, *, context):
        self._build_task.set_context(context=context)
        self._context = context
        self.context = context

    async def __call__(self, *args, **kwargs):
        # Check if a previous packaging job has failed — abort early
        if self._packaging_failed.is_set():
            print(f"Skipping build of {self._context.pkg.name}: a prior packaging job failed")
            return 1

        start = time.time()

        # Run the original build task
        rc = await self._build_task(*args, **kwargs)
        if rc:
            return rc

        duration = time.time() - start

        # Submit packaging to the thread pool — don't block the build
        name = self._context.pkg.name
        path = Path(self._context.args.install_base)

        self._futures.append(
            self._packaging_executor.submit(
                _package_debian_worker,
                name, path,
                self._graph, self._ros_version, self._optinstall,
                self._built_packages,
                self._packaging_failed,
                duration
            )
        )

        return 0


def _package_debian_worker(name, path, graph, ros_version, optinstall, built_packages, packaging_failed, build_time):
    """Runs in a background thread to package a single .deb."""
    try:
        _do_package_debian(name, path, graph, ros_version, optinstall, built_packages, build_time)
    except Exception:
        print(f"Packaging FAILED for {name}")
        packaging_failed.set()
        raise


def _copy_no_overwrite(src, dst):
    if os.path.exists(dst):
        raise FileExistsError(
            f"File conflict in optinstall: '{dst}' already provided by a previously packaged source package"
        )
    shutil.copy2(src, dst)


def _build_with_debhelper(staging, name, version, os_version, package, run_depends, build_depends, build_time):
    # Each packaging worker needs its own debian/ directory and debhelper state.
    debian = staging / "debian"
    runtime = debian / name
    runtime.mkdir(parents=True)
    (staging / "opt").rename(runtime / "opt")
    context = {
        "debian_name": name,
        "debian_version": version,
        "os_version": os_version,
        "maintainer": package.maintainers,
        "description": format_description(package.description),
        "run_depends": run_depends,
        "build_depends": build_depends,
        "build_time": build_time,
        "date": formatdate(localtime=True),
    }
    for filename in ("control", "changelog"):
        template = DEBIAN_TEMPLATES.get_template(f"debhelper_{filename}.j2")
        template.stream(**context).dump(str(debian / filename))

    env = {**os.environ, "DEB_RULES_REQUIRES_ROOT": "no"}
    for command in (["dh_strip", "-X/venv/"], ["dh_gencontrol"], ["dh_builddeb", "--destdir=."]):
        subprocess.run(command, cwd=staging, env=env, check=True)
    # dpkg omits the epoch, and Ubuntu may emit .ddeb for debug packages.
    for entry in (debian / "files").read_text().splitlines():
        archive = entry.split()[0]
        pkg = archive.split("_", 1)[0]
        (staging / archive).replace(f"{pkg}_{version}_amd64_{os_version}.deb")


def _do_package_debian(name, path, graph, ros_version, optinstall, built_packages, build_time):
    """Core packaging logic for a single .deb."""
    print(f"Packaging {name} as a debian from path {path}")

    # Copy installed files to the merged workspace (optinstall).
    # This is required as the non --merge-install build isolates
    # packages, which in turn requires 700+ individual paths to be
    # defined in the environment. By copying here we're effectively
    # merging all the packages after the fact, which allows us to
    # define a single path to the workspace
    # (ROS_PACKAGE_PATH/PYTHONPATH/LD_LIBRARY_PATH/etc)
    shutil.copytree(
        path,
        optinstall,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(*IGNORE_PATTERNS),
        symlinks=True,
        copy_function=_copy_no_overwrite,
    )

    # Create packaging folder structure
    staging_dir = Path("staging") / name

    # Clean old staging
    shutil.rmtree(staging_dir, ignore_errors=True)

    pkg_staging = (
        staging_dir
        / "opt"
        / graph.organization
        / graph.release_label
        / ros_version
    )
    pkg_staging.mkdir(parents=True)

    shutil.copytree(
        path,
        pkg_staging,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(*IGNORE_PATTERNS),
        symlinks=True
    )

    # Replace local paths with the correct /opt install location
    fix_local_paths(
        graph.organization,
        graph.release_label,
        ros_version,
        staging_dir, path
    )

    package = graph.packages[ros_version][name]

    # APT dependency names can be used as-is, but source dependencies
    # need to be converted to their debian equivalents with versions.
    build_depends = package.build_depends(types=["apt"])
    run_depends = package.run_depends(types=["apt"])

    for dep in package.build_depends(types=["source"]):
        dep_pkg = graph.packages[ros_version][dep]
        if dep in built_packages:
            dep_version = dep_pkg.debian_version(graph.build_date)
        elif dep_pkg.apt_candidate_version:
            dep_version = dep_pkg.apt_candidate_version
        else:
            dep_version = dep_pkg.debian_version(graph.build_date)
        build_depends.append(
            f"{dep_pkg.debian_name(*graph.debian_info)} (= {dep_version})"
        )

    for dep in package.run_depends(types=["source"]):
        dep_pkg = graph.packages[ros_version][dep]
        if dep in built_packages:
            dep_version = dep_pkg.debian_version(graph.build_date)
        elif dep_pkg.apt_candidate_version:
            dep_version = dep_pkg.apt_candidate_version
        else:
            dep_version = dep_pkg.debian_version(graph.build_date)
        run_depends.append(
            f"{dep_pkg.debian_name(*graph.debian_info)} (= {dep_version})"
        )

    run_depends.append(
        environment_debian_info(
            graph.organization,
            graph.package_name_release_label,
            ros_version,
            graph.build_date,
            graph.os_version
        )
    )

    # TODO: Ideally we would keep these separate but due to the need to build
    # overlays on target we really need to have all the build deps already
    # present in the workspace.
    if graph.merge_dependencies:
        run_depends.extend(build_depends)
        build_depends = []

    deb_name = package.debian_name(*graph.debian_info)
    deb_version = package.debian_version(graph.build_date)

    if os.environ.get("TAILOR_SPLIT_DEBUG_SYMBOLS") == "1":
        _build_with_debhelper(staging_dir, deb_name, deb_version, graph.os_version, package,
                              run_depends, build_depends, build_time)
        return

    package_debian(
        deb_name,
        deb_version,
        package.description,
        package.maintainers,
        graph.os_version,
        staging_dir,
        build_depends=build_depends,
        run_depends=run_depends,
        installed_size=calculate_size(str(staging_dir / "opt")),
        build_time=build_time
    )


class DebianPackagerVerb(BuildVerb):
    """Extends the build verb to package debs inline as packages finish building."""

    def __init__(self):
        super().__init__()
        satisfies_version(VerbExtensionPoint.EXTENSION_POINT_VERSION, '^1.0')

    def add_arguments(self, *, parser):
        super().add_arguments(parser=parser)
        group = parser.add_argument_group(title='Debian packaging arguments')
        group.add_argument(
            '--graph', type=Path, required=True,
            help='Path to the packaging graph YAML file.'
        )
        group.add_argument(
            '--ros-version', required=True,
            help='The ROS distribution version to package.'
        )
        group.add_argument(
            '--rebuild-all',
            action='store_true',
            help='Treat all source packages as rebuilt for dependency pinning.'
        )
        group.add_argument(
            '--force-packages',
            default=[],
            nargs='+',
            help='Treat selected source packages as rebuilt for dependency pinning.'
        )

    def main(self, *, context):
        args = context.args
        self._graph = Graph.from_yaml(args.graph)
        self._ros_version = args.ros_version
        self._rebuild_all = args.rebuild_all
        self._force_packages = args.force_packages

        # Capture the exact package set expected to be rebuilt in this run so
        # dependency pinning stays internally consistent.
        build_list, _ = self._graph.build_list(
            self._ros_version,
            rebuild_all=self._rebuild_all,
            force_packages=self._force_packages,
        )
        self._built_packages = set(build_list.keys())

        # Set up merged optinstall directory
        optinstall_root = Path("optinstall")
        optinstall_root.mkdir(exist_ok=True)

        self._optinstall = (
            optinstall_root
            / self._graph.organization
            / self._graph.release_label
            / self._ros_version
        )
        self._optinstall.mkdir(parents=True, exist_ok=True)

        # Shared thread pool and futures list for background packaging
        self._packaging_executor = ThreadPoolExecutor(max_workers=PACKAGING_THREADS)
        self._futures = []
        self._packaging_failed = Event()

        # Run the full build (packaging submits to thread pool as packages complete)
        build_rc = super().main(context=context)

        # Wait for all packaging threads to finish and collect errors
        errors = []
        for f in as_completed(self._futures):
            try:
                f.result()
            except Exception as e:
                errors.append(e)

        self._packaging_executor.shutdown(wait=False)

        if errors:
            for error in errors:
                print(f"Packaging error: {error}")
            return 1

        return build_rc

    def _get_jobs(self, args, decorators, install_base):
        jobs, unselected = super()._get_jobs(args, decorators, install_base)

        # Wrap each build task to submit packaging to the thread pool on completion
        for job in jobs.values():
            job.task = PackagingTaskWrapper(
                job.task, self._graph, self._ros_version, self._optinstall,
                self._packaging_executor, self._futures, self._packaging_failed,
                self._built_packages,
            )

        return jobs, unselected
