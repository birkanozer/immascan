# TAG=0.1.0 docker buildx bake           -> release: tags the images and sets the version /api/health reports
# docker buildx bake                      -> build all four, multi-arch (no output kept locally)
# docker buildx bake --load --set '*.platform=linux/amd64'   -> load one arch into the local daemon
variable "TAG" {
  default = "dev"
}

group "default" {
  targets = ["core", "model-runner", "drivers", "ripper"]
}

target "_common" {
  context   = "."
  platforms = ["linux/amd64", "linux/arm64"]
  args      = { IMMASCAN_VERSION = TAG }
}

target "core" {
  inherits   = ["_common"]
  dockerfile = "docker/Dockerfile"
  tags       = ["immascan:${TAG}"]
}

target "model-runner" {
  inherits   = ["_common"]
  dockerfile = "docker/Dockerfile.model-runner"
  tags       = ["immascan-model:${TAG}"]
}

target "drivers" {
  inherits   = ["_common"]
  dockerfile = "docker/Dockerfile.drivers"
  tags       = ["immascan-drivers:${TAG}"]
}

target "ripper" {
  inherits   = ["_common"]
  dockerfile = "docker/Dockerfile.ripper"
  tags       = ["immascan-ripper:${TAG}"]
}
