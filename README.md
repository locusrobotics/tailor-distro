# tailor-distro

## Graph-only CI builds

The Jenkins pipeline accepts `graph_only` (default: `false`). When enabled, it
builds the tailor-distro tooling image, prepares recipes and sources, and runs
the **Generate package graphs** stage. Graphs and generated Dockerfiles are
archived as Jenkins artifacts.

Graph-only builds skip upstream mirroring, packaging-environment creation,
package builds and publishing, S3 uploads and cleanup, and CDN invalidation,
even if `deploy=true`. The tooling image is still pushed to the Docker registry
so subsequent stages can use it on other agents. Both native tooling variants
are built even for graph-only builds. Normal builds continue through
all stages and reuse the generated graphs and Dockerfiles.

## Architectures and native builders

Each flavour can declare `architectures: [amd64, arm64]`; omitted lists default
to `amd64`. Only the dependency closure of flavours selected for an architecture
is built. The closure includes test dependencies because colcon requires their
environments even when tests are disabled. They are not added as runtime
dependencies solely because they are test dependencies. An empty `root_packages` list means all packages in that ROS
distribution. Declare ROS 1 and ROS 2 roots directly under
`distributions.ros1.root_packages` and `distributions.ros2.root_packages`;
both sets become dependencies of the flavour metapackage.

Set `common.architecture_overrides.arm64.cxx_flags` explicitly to avoid using
amd64-specific flags. Overrides may also contain `env` and
`distributions.<ros1|ros2>.env`.

The pipeline uses native agents labelled `amazon-linux` for amd64 builds and
`arm64` for ARM64 builds, retaining the existing EC2 template labels. The
`builderLabels` mapping in the Jenkinsfile separates these labels from package
architecture names. Both need Docker and registry access, Git, and the existing
Jenkins build prerequisites. Shared stages use `agent any` (or unlabelled
`node` blocks); set the controller's executor count to **0** and ensure all
eligible agents can run Docker as the Jenkins user. Agents used for signing
also need the existing `$HOME/tailor/gpg` key mount.

The `tailor_meta` parameter selects the `tailor-meta` shared-library revision.
It is loaded once during initial configuration, before any parallel builds,
so cleanup helpers are available without concurrent library loading.

The tooling image is built natively for both architectures, then published as
a multiarchitecture manifest using the Docker CLI's `manifest` command. Each
build uses its own tooling-image tag; cache tags are architecture-specific.
The image includes aptly 1.6.3 with verified amd64/arm64 archive checksums.
Images, build caches, graphs and package stashes are architecture-specific. Packages from both
architectures are published to the same APT release.

Upstream mirrors default to amd64; add an `architectures` list to each mirror
that supplies ARM dependencies, and include both architectures in the published
mirror's top-level list. An existing mirror without the required published
indexes must be updated before a non-deploy ARM build can use it. Updating the
shared mirror publishes to S3 and requires an explicitly authorized deploy.
The pipeline uses `disableConcurrentBuilds()` to queue overlapping runs of the
same job, while architecture builds remain parallel within a run. Both sets of
debs are collected and published together once per Ubuntu release. Separate
branches, jobs, and external publishers must not modify the same APT release
concurrently; this job-level safeguard does not coordinate them.
A normal `deploy=false`
build still pushes Docker images and performs some S3 uploads and cleanup.
Before publishing ARM packages, the pipeline also checks that existing
`Architecture: all` packages are present in the ARM index; it stops rather
than publishing an incomplete index.

## Installing packages

In order to have access to the packages published by tailor-distro, add it to your apt configuration:

- Download http://tailor.locusbots.io/userContent/auth.conf to `/etc/apt/auth.conf`.

Then execute:
```
sudo apt-get install -y apt-transport-https &&
sudo apt-key adv --keyserver keyserver.ubuntu.com --recv-keys 142D5F1683E1528B &&

source /etc/os-release &&
echo "deb [arch=amd64] https://artifacts.locusbots.io/hotdog/ubuntu $VERSION_CODENAME main" | sudo tee /etc/apt/sources.list.d/locus-tailor.list &&
echo "deb [arch=amd64] https://artifacts.locusbots.io/hotdog/ubuntu $VERSION_CODENAME-mirror main" | sudo tee -a /etc/apt/sources.list.d/locus-tailor.list &&

sudo apt-get update && sudo apt-get install -y locusrobotics-dev-hotdog
```

For an ARM64 client, use `arch=arm64` in both source lines and install an
ARM-enabled flavour, such as `locusrobotics-carriage-hotdog`, after it has
been published.

## Get a working copy:

Both developing or managing tailor-distro currently requires a local working copy:

```
sudo add-apt-repository ppa:deadsnakes/ppa
sudo apt-get update
sudo apt-get install python3.8 python3.8-dev python3.8-venv

# TODO(pbovbel) allow pip install of tailor-distro and PR-based workflow for rosdistro management?
git clone git@github.com:locusrobotics/tailor-distro.git
python3.8 -m venv venv
source venv/bin/activate
python -m pip install -U pip
cd tailor-distro
python -m pip install -e .
```

## Repositories
The commands provided by this package operate on a `rosdistro` git repository. All of the command examples below assume the default setup, but additional arguments can be specified on any of the commands.

### Local Repository
By default, the commands assume that you are running the commands from inside a locally cloned version of the repository, e.g.
```
tailor_manage query --distro ros1
```

You can also run from outside of a locally cloned version by providing the `--rosdistro-path` argument, a la
```
tailor_manage query --distro ros1 --rosdistro-path ~/awesome_distro/
```

The results of the commands will depend on the contents of the files as they're checked out (i.e. using the currently checked out branch). Some commands will change the files in the repository, but will *not* check them in.

### Remote Repository
You can also specify a remote GitHub repository in a number of ways and make the changes through the GitHub API. The first option is to use a link to the raw content, which is how [`$ROSDISTRO_INDEX_URL`](https://github.com/ros-infrastructure/ros_buildfarm/blob/master/doc/custom_rosdistro.rst) is set.
```
tailor_manage query --distro ros1 --rosdistro_url https://raw.githubusercontent.com/locusrobotics/toydistro/master/rosdistro/index.yaml
tailor_manage query --distro ros1 --rosdistro_url $ROSDISTRO_INDEX_URL
```
Which branch to use is encoded into the url, but you can also override it with the `--rosdistro-branch` arg.
```
tailor_manage query --distro ros1 --rosdistro_url $ROSDISTRO_INDEX_URL --rosdistro-branch release/19.1
```

The url can also be the standard `https://github.com/ORG/REPO.git` url, i.e.
```
tailor_manage query --distro ros1 --rosdistro_url https://github.com/locusrobotics/toydistro.git
```
The branch will be default unless specified with `--rosdistro-branch`.

Finally, you can also use a link to the tree that also specifies the branch, i.e.
```
tailor_manage pin --distro ros1 ros_comm --rosdistro-url https://github.com/locusrobotics/toydistro/tree/master
tailor_manage pin --distro ros1 ros_comm --rosdistro-url https://github.com/locusrobotics/toydistro/tree/release/19.1
```

All of these commands will operate on the files checked into the requested branch. If the command changes the the files, it will prompt you before making the commit to the remote repository.

## Management

This repository includes a variety of management commands:

### Query
Get a list of repositories from a distribution, using a set of filters.

```
# List of all repositories in ROS2 distribution
tailor_manage query --distro ros2

# Get a list of all unpinned repositories in ROS1 distribution coming from locusrobotics
tailor_manage query --distro ros1 --url-pattern '.*locusrobotics.*' --unpinned

# Get a list of all pinned repositories in ROS1 distribution _not_ from locusrobotics
tailor_manage query --distro ros1 --url-pattern '^((?!locusrobotics).)*$' --unpinned

# Get a list of all repositories in ROS2 distrubtion matching a name pattern
tailor_manage query --distro ros2 --name-pattern '.*rmw.*'
```

### Pin
Pin a repository in a distribution to the latest tag on the repository's development branch.

```
# Pin the ros_comm repository
tailor_manage pin --distro ros1 ros_comm

# Pin all unpinned repositories in ROS1 distribution from locusrobotics
tailor_manage pin --distro ros1 $(tailor_manage query --distro ros1 --url-pattern '.*locusrobotics.*' --unpinned)

# Pin all unpinned repositories in ROS1 distribution from outside locusrobotics
tailor_manage pin --distro ros1 $(tailor_manage query --distro ros1 --url-pattern '^((?!locusrobotics).)*$' --unpinned)
```

### Compare
Find differences in source repositories between a rosdistro and an upstream rosdistro.

```
# Check for differences in ros_comm repository between the ROS1 distribution and its upstream.
tailor_manage compare --distro ros1 ros_comm

# Get a detailed view of differences for all packages between the ROS1 distribution and its upstream.
tailor_manage compare --distro ros1 $(tailor_manage query --distro ros1) --missing

# Get a list of repositories that differ between the ROS1 distribution and an arbitrary ROS distribution
tailor_manage compare --distro ros1 \
--upstream-index http://gitlab.locusbots.io/locusrobotics/rosdistro/raw/master/index.yaml --upstream-distro hotdog \
--missing --raw
```

### Import
Import source repositories into a distribution from an upstream distribution.

```
# Add all missing packages to the ROS2 distribution from its default upstream
missing_packages=$(tailor_manage compare --distro ros2 --missing --raw)
tailor_manage import --distro ros2 $(missing_packages)

# Add all missing packages to the ROS1 distribution from an arbitrary upstream
missing_packages=$(tailor_manage compare --distro ros1 \
--upstream-index http://gitlab.locusbots.io/locusrobotics/rosdistro/raw/master/index.yaml --upstream-distro hotdog \
--missing --raw)
tailor_manage import --distro ros1 $missing_packages \
--upstream-index http://gitlab.locusbots.io/locusrobotics/rosdistro/raw/master/index.yaml --upstream-distro hotdog
```

### Release
Run typical bookkeeping to cut a release.

```
# Checkout a 'release' branch for the rosdistro repository
cd ~/rosdistro
git checkout -b release/19.1

# Gather all unpinned packages
packages=$(tailor_manage query --distro ros1 --unpinned)

# Run catkin_generate_changelog and catkin_prepare_release on all unpinned repos, while updating the rosdistro
tailor_manage release --distro ros1 --release 19.1 $packages
```

## Development

You can replicate the commands executed by CI locally, from the rosdistro repository

```
create_recipes --recipes config/recipes.yaml --recipes-dir ~/workspace/recipes --release-label hotdog --release-track hotdog --debian-version 0.0.0
pull_distro_repositories --src-dir ~/workspace/src --github-key $GITHUB_KEY --rosdistro-index rosdistro/index.yaml --recipes config/recipes.yaml --clean
generate_bundle_templates --src-dir ~/workspace/src --template-dir ~/workspace/templates --recipe ~/workspace/recipes/dev-bionic-hotdog.yaml
```


## Misc Notes:

### jenkins bringup

```
# Master
sudo yum update -y
sudo yum install -y docker
sudo systemctl enable docker
sudo systemctl start docker
sudo usermod -a -G docker ec2-user

sudo docker run -d \
  -u root \
  -p 80:8080 \
  -p 50000:50000 \
  -v /root/tailor/jenkins:/var/jenkins_home \
  -v /var/run/docker.sock:/var/run/docker.sock \
  --env JAVA_OPTS="-Dhudson.slaves.WorkspaceList== -DBLUEOCEAN_FEATURE_AUTOFAVORITE_ENABLED=false" \
  --restart=always \
  --name jenkins-master \
  jenkinsci/blueocean

# Slave AMI
# 	Block device mapping: /dev/xvda=:64:true:gp2

#! /bin/bash
set -e

sudo yum update -y
sudo yum install -y docker git
sudo systemctl enable docker
sudo systemctl start docker
sudo usermod -a -G docker ec2-user
mkdir -p tailor/ccache
mkdir -p tailor/gpg

scp -i ~/.ssh/id_locus_aws.pem ../*.key ec2-user@ec2-34-227-29-127.compute-1.amazonaws.com:~/tailor/gpg
```

Script Approval:
```
method hudson.model.Job getBuilds
method hudson.model.Run getNumber
method hudson.model.Run isBuilding
method jenkins.model.Jenkins getItemByFullName java.lang.String
method org.jenkinsci.plugins.workflow.job.WorkflowRun doStop
staticMethod jenkins.model.Jenkins getInstance
staticMethod org.codehaus.groovy.runtime.DefaultGroovyMethods flatten java.util.List
staticMethod org.codehaus.groovy.runtime.DefaultGroovyMethods toInteger java.lang.Number
```

Extra plugins:
- Basic Branch Build Strategies Plugin
- Pipeline Utility Steps
- Amazon EC2
- Amazon ECR

Secrets:
- Add tailor_aws, tailor_github credentials
- Add gpg keys to /root/tailor/gpg
```
scp *.key tailor.locusbots.io:/root/tailor/gpg
```
