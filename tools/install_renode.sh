#!/bin/sh
# Install the portable Renode build used for development (v1.15.3) into $PREFIX (default ~/renode).
# svd-gate also finds Renode via $RENODE, PATH, /opt/renode/renode or ~/renode/renode.
set -eu
PREFIX="${PREFIX:-$HOME/renode}"
URL="https://github.com/renode/renode/releases/download/v1.15.3/renode-1.15.3.linux-portable-dotnet.tar.gz"
mkdir -p "$PREFIX"
curl -fL "$URL" | tar -xz -C "$PREFIX" --strip-components=1
echo "Renode installed in $PREFIX; run: export RENODE=$PREFIX/renode"
