#!/usr/bin/env bash
# Build the release files: wheel, installer archive and SHA256SUMS in build/release/.
#   deploy/release.sh              # build only
#   PUBLISH=1 deploy/release.sh    # also create the GitHub release (from the public repository)
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)"
REPO="${REPO:-ZSturman/Home-Services-Public}"
OUT=build/release
rm -rf "$OUT"; mkdir -p "$OUT"
uv build --wheel --out-dir "$OUT" -q
export COPYFILE_DISABLE=1
tar czf "$OUT/home-services-$VERSION-deploy.tar.gz" --no-xattrs --uid 0 --gid 0 --uname root --gname root \
  deploy/install.sh deploy/rollback.sh deploy/requirements.lock deploy/config.example.toml deploy/systemd LICENSE docs/INSTALL.md
rm -f "$OUT/.gitignore"
(cd "$OUT" && shasum -a 256 *.whl *.tar.gz > SHA256SUMS && cat SHA256SUMS)
if [[ "${PUBLISH:-0}" == 1 ]]; then
  gh release create "v$VERSION" "$OUT"/*.whl "$OUT"/*.tar.gz "$OUT/SHA256SUMS" --repo "$REPO" \
    --title "Home Services $VERSION" --notes-file "docs/releases/v$VERSION.md"
fi
