#!/bin/sh
# Builds the agent into agent/build/ for every system it runs on. Static
# binaries (CGO_ENABLED=0): copy them anywhere, no libraries needed.
# Needs Go 1.24 (apt install golang-go). Run on the main server.
set -eu
cd "$(dirname "$0")"
version=$(cat VERSION)
mkdir -p build
export CGO_ENABLED=0

# The OpenBSD agent's pledge/unveil support needs golang.org/x/sys. Fetch it
# if go.mod doesn't list it yet (for example after unpacking a new version).
# A fixed version, which Go checks against its public checksum database.
if ! grep -q 'golang.org/x/sys' go.mod; then
	echo "fetching golang.org/x/sys (needed for the OpenBSD agent)"
	go get golang.org/x/sys@v0.28.0
fi
ldflags="-s -w -X dashagent/internal/agent.Version=$version"

for target in linux/amd64 linux/arm64 openbsd/amd64 openbsd/arm64; do
	os=${target%/*} arch=${target#*/}
	echo "building dashagent $version for $os/$arch"
	GOOS=$os GOARCH=$arch go build -trimpath -ldflags="$ldflags" -o "build/dashagent-$os-$arch" ./cmd/dashagent
done
ls -l build
