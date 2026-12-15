#!/usr/bin/env groovy
def deploy = false

def docker_credentials = 'ecr:us-east-1:tailor_aws'

def recipes_yaml = 'rosdistro/config/recipes.yaml'
def upstream_yaml = 'rosdistro/config/upstream.yaml'
def rosdistro_index = 'rosdistro/rosdistro/index.yaml'
def workspace_dir = 'workspace'

def distributions = []
def architectures = []
def builderLabels = [amd64: 'amazon-linux', arm64: 'arm64']
def recipes = [:]

def recipes_dir = workspace_dir + '/recipes'
def graphs_dir = workspace_dir + '/graphs'
def src_dir = workspace_dir + '/src'
def debian_dir = workspace_dir + '/debian'

def srcStash = { release -> release + '-src' }
def parentCacheImage = { release, architecture, docker_registry -> docker_registry - "https://" + ':tailor-distro-' + release + '-parent-' + env.BRANCH_NAME + '-cache-' + architecture }
def parentImage = { release, docker_registry -> docker_registry - "https://" + ':tailor-distro-' + release + '-parent-' + env.BRANCH_NAME + '-' + env.BUILD_NUMBER }
def bundleImage = { release, os_version, architecture, docker_registry -> docker_registry - "https://" + ':tailor-distro-' + release + '-bundle-' + os_version + '-' + architecture + '-' + env.BRANCH_NAME }
def debianStash = { recipe -> recipe + "-debian"}
def packageStash = { release, distribution, architecture -> release + "-" + distribution + "-" + architecture + "-packages"}
def recipeStash = { recipe -> recipe + "-recipes"}
def graphStash = { release -> release + "-graphs"}
def cacheTag = { distribution, release_label -> distribution + "-" + release_label}

def FAILED_STAGE  = ''

pipeline {
  agent none

  parameters {
    string(name: 'rosdistro_job', defaultValue: '/ci/toydistro/master')
    string(name: 'release_track', defaultValue: 'hotdog')
    string(name: 'release_label', defaultValue: 'hotdog')
    string(name: 'num_to_keep', defaultValue: '10')
    string(name: 'days_to_keep', defaultValue: '10')
    string(name: 'timestamp')
    string(name: 'python_version', defaultValue: '3')
    string(name: 'tailor_meta')
    string(name: 'docker_registry')
    string(name: 'apt_repo')
    string(name: 'retries', defaultValue: '3')
    string(name: 'aws_region', defaultValue: 'us-east-1')
    booleanParam(name: 'deploy', defaultValue: false)
    booleanParam(name: 'graph_only', defaultValue: false, description: 'Generate and archive package graphs without mirroring, packaging, or publishing.')
    booleanParam(name: 'force_mirror', defaultValue: false)
    booleanParam(name: 'invalidate_docker_cache', defaultValue: false)
    string(name: 'apt_refresh_key')
    booleanParam(name: 'invalidate_colcon_cache', defaultValue: false)
    string(name: 'overwrite_release_label', defaultValue: '', description: 'Optional: override package naming release label. If empty, release_label is used.')
  }

  options {
    timestamps()
  }

  stages {
    stage("Configure build parameters") {
      agent any
      steps {
        script {
          def overwriteReleaseLabelRaw = params.overwrite_release_label
          def overwriteReleaseLabel = ''
          if (overwriteReleaseLabelRaw instanceof CharSequence) {
            overwriteReleaseLabel = overwriteReleaseLabelRaw.toString().trim()
          }
          if (overwriteReleaseLabel.equalsIgnoreCase('false') || overwriteReleaseLabel.equalsIgnoreCase('null')) {
            overwriteReleaseLabel = ''
          }
          env.PACKAGE_RELEASE_LABEL = overwriteReleaseLabel ? overwriteReleaseLabel : params.release_label

          sh('env')

          // For trivial builds, a lower retention strategy is applied. Do not propagate it to the tailor-distro pipeline
          if (!params.graph_only) {
            properties([
              buildDiscarder(logRotator(
                daysToKeepStr: params.days_to_keep, numToKeepStr: params.num_to_keep,
                artifactDaysToKeepStr: params.days_to_keep, artifactNumToKeepStr: params.num_to_keep
              ))
            ])
          }

          copyArtifacts(
            projectName: params.rosdistro_job,
            selector: upstream(fallbackToLastSuccessful: true),
          )
          stash(name: 'rosdistro', includes: 'rosdistro/**')
          dir('tailor-distro') {
            checkout(scm)
          }
          stash(name: 'tailor-distro', includes: 'tailor-distro/**')
        }
      }
      post {
        cleanup {
          deleteDir()
        }
      }
    }

    stage("Build and test tailor-distro") {
      agent none
      steps {
        script {
          def jobs = ['amd64', 'arm64'].collectEntries { architecture ->
            [(architecture): { node(builderLabels[architecture]) {
              try {
                sh "test \"\$(uname -m)\" = ${architecture == 'arm64' ? 'aarch64' : 'x86_64'}"
                sh 'docker version'
                unstash(name: 'tailor-distro')
                unstash(name: 'rosdistro')
                def image_label = parentImage(params.release_label, params.docker_registry) + '-' + architecture
                def cache_label = parentCacheImage(params.release_label, architecture, params.docker_registry)
                def parent_image
                withEnv(['DOCKER_BUILDKIT=1']) {
                  try {
                    docker.withRegistry(params.docker_registry, docker_credentials) {
                      docker.image(cache_label).pull()
                    }
                  } catch (all) {
                    echo("Unable to pull ${cache_label} as a build cache")
                  }
                  withCredentials([[$class: 'AmazonWebServicesCredentialsBinding', credentialsId: 'tailor_aws']]) {
                    parent_image = docker.build(image_label,
                      "${params.invalidate_docker_cache ? '--no-cache ' : ''}" +
                      "--platform linux/${architecture} " +
                      "-f tailor-distro/environment/Dockerfile --cache-from ${cache_label} " +
                      "--build-arg AWS_ACCESS_KEY_ID=$AWS_ACCESS_KEY_ID " +
                      "--build-arg AWS_SECRET_ACCESS_KEY=$AWS_SECRET_ACCESS_KEY " +
                      "--build-arg AWS_REGION=${params.aws_region} " +
                      "--build-arg BUILDKIT_INLINE_CACHE=1 " +
                      "--build-arg APT_REFRESH_KEY=${params.apt_refresh_key} .")
                  }
                  docker.withRegistry(params.docker_registry, docker_credentials) {
                    parent_image.push()
                    sh "docker tag ${image_label} ${cache_label}"
                    docker.image(cache_label).push()
                  }
                }
              } finally {
                library("tailor-meta@${params.tailor_meta}")
                cleanDocker()
                deleteDir()
              }
            }}]
          }
          parallel(jobs)
        }
      }
      post {
        failure {
          script {
            FAILED_STAGE = "Build and test tailor-distro"
          }
        }
      }
    }

    stage("Publish tooling image manifest") {
      agent any
      steps {
        script {
          def image_label = parentImage(params.release_label, params.docker_registry)
          docker.withRegistry(params.docker_registry, docker_credentials) {
            sh "docker manifest create ${image_label} ${image_label}-amd64 ${image_label}-arm64"
            sh "docker manifest push --purge ${image_label}"
          }
        }
      }
      post {
        cleanup {
          deleteDir()
        }
        failure {
          script {
            FAILED_STAGE = "Publish tooling image manifest"
          }
        }
      }
    }

    stage("Setup recipes and pull sources") {
      agent any
      steps {
        script {
          def parent_image = docker.image(parentImage(params.release_label, params.docker_registry))
          retry(params.retries as Integer) {
            docker.withRegistry(params.docker_registry, docker_credentials) { parent_image.pull() }
          }

          parent_image.inside() {
            unstash(name: 'rosdistro')
            // Generate recipe configuration files
            def recipe_yaml = sh(
              script: "create_recipes --recipes $recipes_yaml --recipes-dir $recipes_dir " +
                      "--release-track $params.release_track --release-label $params.release_label --debian-version $params.timestamp",
              returnStdout: true).trim()

            // Script returns a mapping of recipe labels and paths
            recipes = readYaml(text: recipe_yaml)

            distributions = readYaml(file: recipes_yaml)['os'].collect {
              os, distribution -> distribution }.flatten()
            architectures = readYaml(file: recipes_yaml)['flavours'].values()
              .collectMany { flavour -> flavour.get('architectures', ['amd64']) }.unique()

            // Stash each recipe configuration individually for parallel build nodes
            recipes.each { recipe_label, recipe_path ->
              stash(name: recipeStash(recipe_label), includes: recipe_path)
            }

            // Pull down distribution sources
            withCredentials([string(credentialsId: 'tailor_github', variable: 'GITHUB_TOKEN')]) {
              sh "pull_distro_repositories --src-dir $src_dir --github-key $GITHUB_TOKEN " +
                "--recipes $recipes_yaml  --rosdistro-index $rosdistro_index --clean"
              stash(name: srcStash(params.release_label), includes: "$src_dir/")
            }
          }
        }
      }
      post {
        always {
          archiveArtifacts(artifacts: "$recipes_dir/*.yaml")
          script {
            if (!params.graph_only) {
              withCredentials([[$class: 'AmazonWebServicesCredentialsBinding', credentialsId: 'tailor_aws']]) {
                s3Upload(
                  bucket: params.apt_repo.replace('s3://', ''),
                  path: "${params.release_label}/changes/${params.timestamp}/",
                  includePathPattern: "**/*_repositories_data.jsonl",
                  workingDir: "${src_dir}",
                )
              }
            }
          }
        }
        cleanup {
          library("tailor-meta@${params.tailor_meta}")
          cleanDocker()
          deleteDir()
        }
        failure {
          script {
            FAILED_STAGE = "Setup recipes and pull sources"
          }
        }
      }
    }

    stage("Create upstream mirrors") {
      when { expression { !params.graph_only } }
      agent none
      steps {
        script {
          def jobs = distributions.collectEntries { distribution ->
            [distribution, { node {
              try {
                def parent_image = docker.image(parentImage(params.release_label, params.docker_registry))
                retry(params.retries as Integer) {
                  docker.withRegistry(params.docker_registry, docker_credentials) {
                    parent_image.pull()
                  }
                }
                parent_image.inside("-v $HOME/tailor/gpg:/gpg") {
                  unstash(name: 'rosdistro')

                  lock(resource: "tailor-apt-${params.release_label}-${distribution}") {
                    sh("mirror_upstream $upstream_yaml --version $params.timestamp --apt-repo $params.apt_repo " +
                       "--release-label $params.release_label --distribution $distribution --keys /gpg/*.key " +
                       "${params.force_mirror ? '--force-mirror' : ''} ${params.deploy ? '--publish' : ''}")
                  }
                }
              } finally {
                  library("tailor-meta@${params.tailor_meta}")
                  cleanDocker()
                  try {
                    deleteDir()
                  } catch (e) {
                    println e
                  }
              }
            }}]
          }
          parallel(jobs)
        }
      }
      post {
        failure {
          script {
            FAILED_STAGE = "Create upstream mirrors"
          }
        }
      }
    }

    stage("Generate package graphs") {
      agent any
      steps {
        script {
          def parent_image = docker.image(parentImage(params.release_label, params.docker_registry))
          retry(params.retries as Integer) {
            docker.withRegistry(params.docker_registry, docker_credentials) { parent_image.pull() }
          }
          parent_image.inside() {
            unstash(name: srcStash(params.release_label))
            unstash(name: 'rosdistro')
            architectures.each { architecture ->
              sh "generate_graphs --recipe $recipes_yaml --release-label $params.release_label --package-release-label ${env.PACKAGE_RELEASE_LABEL} --timestamp $params.timestamp --workspace workspace/ --apt-configs /etc/apt/s3auth.conf --architecture ${architecture}"
              distributions.each { distribution ->
                sh "get_dependency_list --graph ${graphs_dir}/ubuntu-${distribution}-${architecture}-graph.yaml --recipe $recipes_yaml --workspace $workspace_dir"
              }
            }
            stash(name: graphStash(params.release_label), includes: "${graphs_dir}/**, ${debian_dir}/**, ${workspace_dir}/dependencies/**")
          }
        }
      }
      post {
        always {
          archiveArtifacts(artifacts: "$debian_dir/Dockerfile*, $graphs_dir/*", allowEmptyArchive: true)
        }
        cleanup {
          library("tailor-meta@${params.tailor_meta}")
          cleanDocker()
          deleteDir()
        }
        failure {
          script {
            FAILED_STAGE = "Generate package graphs"
          }
        }
      }
    }

    stage("Create packaging environment") {
      when {
        beforeAgent true
        expression { !params.graph_only }
      }
      agent none
      steps {
        script {
          def jobs = distributions.collectEntries { distribution ->
            architectures.collectEntries { architecture ->
            ["${distribution}-${architecture}", { node(builderLabels[architecture]) {
              try {
                sh "test \"\$(uname -m)\" = ${architecture == 'arm64' ? 'aarch64' : 'x86_64'}"
                def unionBuild = [] as Set
                def unionRun   = [] as Set
                unstash(name: graphStash(params.release_label))
                def lines = readFile("${workspace_dir}/dependencies/build-${distribution}-${params.release_label}-${architecture}-dependencies.txt")
                    .split('\n')
                    .collect { it.trim() }
                    .findAll { it }

                lines.each { unionBuild << it }
                def UNION_BUILD_DEPENDS = unionBuild.toList().sort().join(' ')
                def UNION_RUN_DEPENDS   = unionRun.toList().sort().join(' ')

                def bundle_image_label = bundleImage(params.release_label, distribution, architecture, params.docker_registry)
                def bundle_image = docker.image(bundle_image_label)
                try {
                  docker.withRegistry(params.docker_registry, docker_credentials) {bundle_image.pull()}
                } catch (all) {
                  echo("Unable to pull ${bundle_image_label} as a build cache")
                }

                unstash(name: 'rosdistro')
                def recipes_config = readYaml(file: recipes_yaml)
                def common_config = recipes_config['common']

                dir(workspace_dir) {
                    unstash(name: 'tailor-distro')
                }

                retry(params.retries as Integer) {
                  withCredentials([
                    [$class: 'AmazonWebServicesCredentialsBinding', credentialsId: 'tailor_aws'],
                    string(credentialsId: 'tailor_github', variable: 'GITHUB_TOKEN')]) {
                      def organization = common_config.find{ it.key == "organization" }?.value
                      bundle_image = docker.build(bundle_image_label,
                        "${params.invalidate_docker_cache ? '--no-cache ' : ''} " +
                        "-f $debian_dir/Dockerfile-${distribution}-${architecture} --cache-from ${bundle_image_label} " +
                        "--build-arg AWS_ACCESS_KEY_ID=$AWS_ACCESS_KEY_ID " +
                        "--build-arg AWS_SECRET_ACCESS_KEY=$AWS_SECRET_ACCESS_KEY " +
                        "--build-arg UNION_BUILD_DEPENDS='${UNION_BUILD_DEPENDS}' " +
                        "--build-arg UNION_RUN_DEPENDS='${UNION_RUN_DEPENDS}' " +
                        "--build-arg BUILDKIT_INLINE_CACHE=1 " +
                        "--build-arg APT_REFRESH_KEY=${params.apt_refresh_key} $workspace_dir " +
                        "--build-arg ORGANIZATION=${organization} " +
                        "--build-arg GITHUB_TOKEN=$GITHUB_TOKEN")
                  }
                }
                retry(params.retries as Integer) {
                  docker.withRegistry(params.docker_registry, docker_credentials) { bundle_image.push() }
                }
              } finally {
                  archiveArtifacts artifacts: "$debian_dir/Dockerfile*, $graphs_dir/*, $workspace_dir/dependencies/*", allowEmptyArchive: true

                  withCredentials([[$class: 'AmazonWebServicesCredentialsBinding', credentialsId: 'tailor_aws']]) {
                    s3Upload(
                      bucket: params.apt_repo.replace('s3://', ''),
                      path: architecture == 'amd64' ? "${params.release_label}/dependencies" : "${params.release_label}/dependencies/${architecture}",
                      includePathPattern: '*.txt',
                      workingDir: "${workspace_dir}/dependencies",
                    )
                  }
                  library("tailor-meta@${params.tailor_meta}")
                  cleanDocker()
                  try {
                    deleteDir()
                  } catch (e) {
                    println e
                  }
              }
            }}]
            }
          }
          parallel(jobs)
        }
      }
      post {
        failure {
          script {
            FAILED_STAGE = "Create packaging environment"
          }
        }
      }
    }

    stage("Build and package") {
      when { expression { !params.graph_only } }
      agent none
      steps {
        script {
          def jobs = distributions.collectEntries { distribution ->
            architectures.collectEntries { architecture ->
            ["${distribution}-${architecture}", { node(builderLabels[architecture]) {
              def build_workspace = "${pwd(tmp: true)}/${distribution}-${architecture}"
              try {
                sh "test \"\$(uname -m)\" = ${architecture == 'arm64' ? 'aarch64' : 'x86_64'}"
                dir(build_workspace) {
                  deleteDir()
                }
                sh "mkdir -p '${build_workspace}'"
                sh "mkdir -p \"\$HOME/tailor/ccache/${architecture}\""
                def bundle_image = docker.image(bundleImage(params.release_label, distribution, architecture, params.docker_registry))
                retry(params.retries as Integer) {
                  docker.withRegistry(params.docker_registry, docker_credentials) { bundle_image.pull() }
                }
                bundle_image.inside("-v $HOME/tailor/ccache/${architecture}:/ccache -v ${build_workspace}:/tmp/workspace -e CCACHE_DIR=/ccache") {
                // The cache sizes need to be consistent.
                // If the ccache gets larger than the Jenkins size below it will be discarded.
                // bundle_image.inside("-v $HOME/tailor/ccache:/ccache -e CCACHE_DIR=/ccache -e CCACHE_MAXSIZE=4900M") {
                  // // Invoke the Jenkins Job Cacher Plugin via the cache method.
                  // // Set the max cache size to 4GB, as S3 only allows a 5GB max upload at once
                  // cache(maxCacheSize: 4900, caches: [
                  //  arbitraryFileCache(path: '${HOME}/tailor/ccache', cacheName: recipe_label, compressionMethod: 'TARGZ_BEST_SPEED')
                  // ]) {
                  unstash(name: srcStash(params.release_label))
                  unstash(name: graphStash(params.release_label))
                  unstash(name: 'rosdistro')

                  sh("""
                    ccache -z
                    build_packages --graph ${graphs_dir}/ubuntu-${distribution}-${architecture}-graph.yaml --workspace workspace --recipe $recipes_yaml --ros-distro ros1 --build-report build-report-${distribution}-${architecture}-ros1.yaml ${params.invalidate_colcon_cache ? '--rebuild-all' : ''}
                    build_packages --graph ${graphs_dir}/ubuntu-${distribution}-${architecture}-graph.yaml --workspace workspace --recipe $recipes_yaml --ros-distro ros2 --build-report build-report-${distribution}-${architecture}-ros2.yaml ${params.invalidate_colcon_cache ? '--rebuild-all' : ''}
                    build_bundles --graph ${graphs_dir}/ubuntu-${distribution}-${architecture}-graph.yaml --recipe $recipes_yaml --workspace ${workspace_dir} ${params.invalidate_colcon_cache ? '--rebuild-all' : ''}
                    ccache -s -v
                  """)

                  archiveArtifacts(artifacts: "build-report-${distribution}-${architecture}-ros1.yaml, build-report-${distribution}-${architecture}-ros2.yaml", allowEmptyArchive: true)

                  stash(name: packageStash(params.release_label, distribution, architecture), includes: "*.deb")
                }
              } finally {
                // Don't archive debs - too big. Consider s3 upload?
                // archiveArtifacts(artifacts: "log/**", allowEmptyArchive: true)
                library("tailor-meta@${params.tailor_meta}")
                try {
                  if (fileExists(".")) {
                    deleteDir()
                  }
                } catch (e) {
                  println e
                }
                try {
                  dir(build_workspace) {
                    deleteDir()
                  }
                } catch (e) {
                  println e
                }
                cleanDocker()
              }
            }}]
            }
          }
          parallel(jobs)
        }
      }

      post {
        failure {
          script  {
            FAILED_STAGE = "Build and package"
          }
        }
        always {
          script {
            node(builderLabels['amd64']) {
              try {
                def bundle_image = docker.image(bundleImage(params.release_label, 'noble', 'amd64', params.docker_registry))
                retry(params.retries as Integer) {
                  docker.withRegistry(params.docker_registry, docker_credentials) { bundle_image.pull() }
                }
                bundle_image.inside("-v $HOME/tailor/ccache:/ccache -e CCACHE_DIR=/ccache") {
                  unstash(name: 'rosdistro')
                }
              } catch (e) {
                echo("Skipping noble restic cleanup - noble bundle image not available: ${e.message}")
              }
            }
          }
        }
      }
    }

    stage("Ship packages") {
      when { expression { !params.graph_only } }
      agent none
      steps {
        script {
          def jobs = distributions.collectEntries { distribution ->
            [distribution, { node {
              try {
                def parent_image = docker.image(parentImage(params.release_label, params.docker_registry))
                retry(params.retries as Integer) {
                  docker.withRegistry(params.docker_registry, docker_credentials) { parent_image.pull() }
                }

                parent_image.inside("-v $HOME/tailor/gpg:/gpg") {
                  architectures.each { architecture ->
                    unstash(name: packageStash(params.release_label, distribution, architecture))
                  }
                  unstash(name: 'rosdistro')
                  if (params.deploy) {
                    lock(resource: "tailor-apt-${params.release_label}-${distribution}") {
                      sh("publish_packages *.deb --release-label $params.release_label --apt-repo $params.apt_repo " +
                          "--keys /gpg/*.key --distribution $distribution " +
                          "${params.days_to_keep ? '--days-to-keep ' + params.days_to_keep : ''} " +
                          "${params.num_to_keep ? '--num-to-keep ' + params.num_to_keep : ''}")
                    }
                  }
                }
              } finally {
                library("tailor-meta@${params.tailor_meta}")
                cleanDocker()
                try {
                  deleteDir()
                } catch (e) {
                  println e
                }
              }
            }}]
          }
          parallel(jobs)
        }
      }
    }

    stage("Cleanup S3 directories") {
      when {
        beforeAgent true
        expression { !params.graph_only }
      }
      agent any
      steps {
        script {
          try {
            def parent_image = docker.image(parentImage(params.release_label, params.docker_registry))
            retry(params.retries as Integer) {
              docker.withRegistry(params.docker_registry, docker_credentials) { parent_image.pull() }
            }
            parent_image.inside() {
              sh("s3_directory_cleanup " +
                "--release-label ${params.release_label} " +
                "--apt-repo ${params.apt_repo - 's3://'} " +
                "${params.days_to_keep ? '--days-to-keep ' + params.days_to_keep : ''} " +
                "${params.num_to_keep ? '--num-to-keep ' + params.num_to_keep : ''} "
              )
            }
          } finally {
            library("tailor-meta@${params.tailor_meta}")
            cleanDocker()
            try {
              deleteDir()
            } catch (e) {
              println e
            }
          }
        }
      }
    }

    stage("Cleanup S3 deleted versions") {
      when { expression { !params.graph_only } }
      agent none
      steps {
        script {
          if (params.deploy) {
            def jobs = distributions.collectEntries { distribution ->
              [distribution, { node {
                try {
                  def parent_image = docker.image(parentImage(params.release_label, params.docker_registry))
                  retry(params.retries as Integer) {
                    docker.withRegistry(params.docker_registry, docker_credentials) { parent_image.pull() }
                  }
                  parent_image.inside() {
                    lock(resource: "tailor-apt-${params.release_label}-${distribution}") {
                      sh("s3_versions_cleanup " +
                        "--release-label ${params.release_label} " +
                        "--apt-repo ${params.apt_repo - 's3://'} " +
                        "--distribution ${distribution}"
                      )
                    }
                  }
                } finally {
                  library("tailor-meta@${params.tailor_meta}")
                  cleanDocker()
                  try {
                    deleteDir()
                  } catch (e) {
                    println e
                  }
                }
              }}]
            }
            parallel(jobs)
          }
        }
      }
    }
    stage("Invalidate CDN's cache") {
      when {
        beforeAgent true
        expression { !params.graph_only }
      }
      agent any
      steps {
        script {
          unstash(name: 'rosdistro')
          common_config = readYaml(file: recipes_yaml)['common']
          def distribution_id = common_config.find{ it.key == "cloudfront_distribution_id" }?.value

          if(distribution_id) {
            withCredentials([[$class: 'AmazonWebServicesCredentialsBinding', credentialsId: 'tailor_aws']]) {
              cfInvalidate(distribution:distribution_id, paths:["/$params.release_label/ubuntu/dists/*"])
            }
          }
        }
      }
    }
  }
  // Slack bot to notify of any step failure
  post {
    failure {
      script {
        node{
          unstash(name: 'rosdistro')
          common_config = readYaml(file: recipes_yaml)['common']
          def slack_notifications_enabled = common_config.find{ it.key == "slack_notifications_enabled" }?.value
          def slack_notifications_channel = common_config.find{ it.key == "slack_notifications_channel" }?.value
          if (slack_notifications_enabled && (params.rosdistro_job == '/ci/rosdistro/master' || params.rosdistro_job.startsWith('/ci/rosdistro/release')))
          {
            slackSend(
              channel: slack_notifications_channel,
              color: 'danger',
              message: """
*Build failure* for `${params.release_label}` (<${env.RUN_DISPLAY_URL}|Open>)
*Sub-pipeline*: tailor-distro
*Stage*: ${FAILED_STAGE ?: 'unknown'}
"""
            )
          }
        }
      }
    }
  }
}
