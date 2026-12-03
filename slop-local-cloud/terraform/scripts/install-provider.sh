#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROVIDER_DIR="$(cd "${SCRIPT_DIR}/../provider" && pwd)"

VERSION="${LOCALCLOUD_PROVIDER_VERSION:-0.1.0}"
GOOS="$(go env GOOS)"
GOARCH="$(go env GOARCH)"

PLUGIN_DIR="${HOME}/.terraform.d/plugins/local.cloud/localcloud/localcloud/${VERSION}/${GOOS}_${GOARCH}"
BINARY_NAME="terraform-provider-localcloud_v${VERSION}"

echo "Building terraform-provider-localcloud v${VERSION} (${GOOS}_${GOARCH})..."
mkdir -p "${PLUGIN_DIR}"

(
  cd "${PROVIDER_DIR}"
  go mod tidy
  go build -ldflags "-X main.version=${VERSION}" -o "${PLUGIN_DIR}/${BINARY_NAME}" .
)

chmod +x "${PLUGIN_DIR}/${BINARY_NAME}"
echo "Installed provider binary to:"
echo "  ${PLUGIN_DIR}/${BINARY_NAME}"
